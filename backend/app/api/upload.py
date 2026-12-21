import hashlib
import os

from flask import Blueprint, g, jsonify, request
from werkzeug.utils import secure_filename

from config import Config
from app.extensions import db
from app.models import ResourceFile, Topic, Workspace
from app.tasks.celery_tasks import process_workspace

upload_bp = Blueprint("upload", __name__)


def _save_pdfs(workspace_id, pdf_files):
    """Save PDFs into the workspace's storage dir and create ResourceFile
    rows for them. Shared by both a fresh /upload and /workspace/<id>/files.

    A PDF whose bytes (sha256) already exist in the workspace — from an
    earlier upload or earlier in this same batch — is skipped, so
    re-uploading a file never duplicates its chunks (unless the earlier copy
    failed, in which case it is reset and retried). Stored names are
    prefixed with the hash so two different files that share a filename
    can't overwrite each other on disk.

    Returns (added_filenames, skipped_filenames)."""
    workspace_dir = os.path.join(Config.STORAGE_DIR, workspace_id)
    os.makedirs(workspace_dir, exist_ok=True)

    known = {
        f.content_hash: f for f in ResourceFile.query.filter_by(workspace_id=workspace_id) if f.content_hash
    }
    added, skipped = [], []
    for f in pdf_files:
        filename = secure_filename(f.filename)
        data = f.read()
        content_hash = hashlib.sha256(data).hexdigest()
        existing = known.get(content_hash)
        if existing is not None:
            if existing.status == "failed":
                # Re-uploading a file that failed last time = "try it again".
                existing.status = "pending"
                existing.error_message = None
                added.append(filename)
            else:
                skipped.append(filename)
            continue

        storage_path = os.path.join(workspace_dir, f"{content_hash[:12]}_{filename}")
        with open(storage_path, "wb") as out:
            out.write(data)
        new_file = ResourceFile(
            workspace_id=workspace_id,
            filename=filename,
            storage_path=storage_path,
            content_hash=content_hash,
        )
        db.session.add(new_file)
        known[content_hash] = new_file
        added.append(filename)
    return added, skipped


@upload_bp.route("/upload", methods=["POST"])
def upload():
    """Accept one or more PDFs, save them, and kick off async ingestion.
    Returns immediately with a workspace id the frontend can poll for status.
    A user may only own one workspace
    at a time — see app/api/workspace.py's add-files/delete endpoints for
    how to extend or replace an existing one."""
    existing = Workspace.query.filter_by(user_id=g.current_user.id).first()
    if existing is not None:
        return jsonify({
            "error": "You already have a workspace. Add files to it or delete it before starting a new one.",
            "workspace_id": existing.id,
        }), 409

    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files provided"}), 400

    pdf_files = [f for f in files if f.filename.lower().endswith(".pdf")]
    if not pdf_files:
        return jsonify({"error": "Only PDF files are supported"}), 400

    # A workspace groups the uploaded files + the topics/embeddings derived from them.
    workspace = Workspace(status="processing", user_id=g.current_user.id)
    db.session.add(workspace)
    db.session.flush()  # assign workspace.id without committing yet

    _save_pdfs(workspace.id, pdf_files)  # nothing to skip in a brand-new workspace, except in-batch duplicates
    db.session.commit()

    # Heavy lifting (PDF text extraction, embedding, topic generation) happens
    # in a Celery worker; see app/tasks/celery_tasks.py:process_workspace.
    process_workspace.delay(workspace.id)

    return jsonify({"workspace_id": workspace.id, "status": "processing"}), 200


@upload_bp.route("/workspace/<workspace_id>/files", methods=["POST"])
def add_files(workspace_id):
    """Add more PDFs to an existing workspace (same topic) and reprocess
    everything — old + new files together. Already-embedded chunks are
    skipped, so only the new files cost embedding time. (If topics are
    enabled, they re-run and replace the previous ones.)"""
    workspace = db.session.get(Workspace, workspace_id)
    if workspace is None or workspace.user_id != g.current_user.id:
        return jsonify({"error": "Workspace not found"}), 404
    if workspace.status == "processing":
        return jsonify({"error": "Workspace is already processing"}), 409

    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files provided"}), 400

    pdf_files = [f for f in files if f.filename.lower().endswith(".pdf")]
    if not pdf_files:
        return jsonify({"error": "Only PDF files are supported"}), 400

    added, skipped = _save_pdfs(workspace.id, pdf_files)
    if not added:
        # Every file was already in the workspace: nothing to ingest. Report
        # the current status so the client just re-reads it (the SSE stream
        # replays the terminal stage).
        return jsonify({"workspace_id": workspace.id, "status": workspace.status, "added": [], "skipped": skipped}), 200

    # Existing chunks are kept: ingestion is idempotent (chunks already
    # stored for a file are skipped, see app/services/ingestion.py), so only
    # the new files get embedded. Leftover topics, though, would be out of
    # sync with the newly combined content, so those are cleared.
    # Delete Topic objects one at a time (not a bulk .filter_by(...).delete())
    # so the ORM cascade actually fires and cleans up their Flashcard rows too.
    for topic in Topic.query.filter_by(workspace_id=workspace.id).all():
        db.session.delete(topic)

    workspace.status = "processing"
    workspace.stage = "queued"
    workspace.stage_message = None
    workspace.error_message = None
    workspace.topics_stage = "pending"
    workspace.topics_message = None
    workspace.topics_error = None
    db.session.commit()

    process_workspace.delay(workspace.id)

    return jsonify({"workspace_id": workspace.id, "status": "processing", "added": added, "skipped": skipped}), 200
