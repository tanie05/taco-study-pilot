import { useCallback, useEffect, useState } from "react";
import Sidebar from "./components/Sidebar";
import ChatPage from "./pages/ChatPage";
import FlashcardsPage from "./pages/FlashcardsPage";
import AddFilesModal from "./components/AddFilesModal";
import ConfirmDialog from "./components/ConfirmDialog";
import AuthPage from "./pages/AuthPage";
import {
  addFiles,
  deleteWorkspace,
  getMe,
  getMyWorkspace,
  logout,
  setUnauthorizedHandler,
} from "./services/api";
import { TOPICS_ENABLED } from "./features";
import "./App.css";

// Auth gate: nothing in the app is reachable until the user is logged in.
// `user` is undefined while we check the session, null when logged out.
export default function App() {
  const [user, setUser] = useState(undefined);

  useEffect(() => {
    getMe()
      .then(setUser)
      .catch(() => setUser(null));
    // Any later 401 (expired session, logged out in another tab) drops
    // back to the login screen.
    setUnauthorizedHandler(() => setUser(null));
    return () => setUnauthorizedHandler(null);
  }, []);

  async function handleLogout() {
    try {
      await logout();
    } finally {
      setUser(null);
    }
  }

  if (user === undefined) {
    return (
      <div className="auth-page">
        <div className="spinner" />
      </div>
    );
  }
  if (user === null) {
    return <AuthPage onAuthenticated={setUser} />;
  }
  // key={user.id} remounts StudyApp per account so one user's workspace
  // state can never leak into the next login.
  return <StudyApp key={user.id} user={user} onLogout={handleLogout} />;
}

function StudyApp({ user, onLogout }) {
  const [workspaceId, setWorkspaceId] = useState(null);
  const [stage, setStage] = useState("checking"); // checking | upload | loading | ready | failed
  const [errorMessage, setErrorMessage] = useState(null);
  const [fileCount, setFileCount] = useState(0);
  const [currentPage, setCurrentPage] = useState("chat"); // chat | flashcards
  const [showAddFiles, setShowAddFiles] = useState(false);
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // The login session (see backend/app/services/auth.py) lets the backend
  // recognize the user's existing workspace, so on load we check for one
  // instead of always starting at the upload screen.
  useEffect(() => {
    getMyWorkspace()
      .then((workspace) => {
        setWorkspaceId(workspace.id);
        setFileCount(workspace.file_count);
        if (workspace.status === "processing") {
          setStage("loading");
        } else if (workspace.status === "ready") {
          setStage("ready");
        } else if (workspace.status === "failed") {
          setErrorMessage(workspace.error_message);
          setStage("failed");
        } else {
          setStage("upload");
        }
      })
      .catch(() => setStage("upload"));
  }, []);

  function handleUploaded(id, count) {
    setWorkspaceId(id);
    setFileCount(count);
    setStage("loading");
    setCurrentPage("chat");
  }

  async function handleAddFiles(files) {
    await addFiles(workspaceId, files);
    setShowAddFiles(false);
    setStage("loading");
    setCurrentPage("chat");
  }

  async function handleDelete() {
    setDeleting(true);
    try {
      await deleteWorkspace(workspaceId);
      setWorkspaceId(null);
      setFileCount(0);
      setStage("upload");
      setCurrentPage("chat");
    } catch {
      setDeleting(false);
      setShowDeleteConfirm(false);
    }
  }

  // Stable references: ChatPage's SSE-subscription effect depends on these
  // callbacks, so without useCallback a fresh closure on every App render
  // (e.g. from opening the Add Files / Delete Workspace dialogs) would
  // re-run that effect and needlessly tear down and reopen the EventSource
  // connection while ingestion is still in progress.
  const handleReady = useCallback(() => setStage("ready"), []);
  const handleFailed = useCallback((msg) => {
    setErrorMessage(msg);
    setStage("failed");
  }, []);
  const handleRetry = useCallback(() => setStage("upload"), []);

  const hasWorkspace = stage === "loading" || stage === "ready" || stage === "failed";
  const workspace = hasWorkspace
    ? { fileCount, status: stage === "loading" ? "processing" : stage }
    : null;
  const flashcardsEnabled = TOPICS_ENABLED && stage === "ready";

  return (
    <div className="app-shell">
      <Sidebar
        currentPage={currentPage}
        onNavigate={setCurrentPage}
        workspace={workspace}
        userEmail={user.email}
        onLogout={onLogout}
        flashcardsEnabled={flashcardsEnabled}
        showFlashcardsNav={TOPICS_ENABLED}
        onAddFiles={() => setShowAddFiles(true)}
        onDeleteWorkspace={() => setShowDeleteConfirm(true)}
      />

      <main className="app-main">
        {/* Both pages stay mounted once reachable so switching between them
            (via the sidebar nav) doesn't tear down and lose in-progress
            state — e.g. ChatWindow's message history. Visibility is toggled
            with CSS instead of conditional rendering. */}
        <div className="app-main-page" hidden={currentPage === "flashcards" && flashcardsEnabled}>
          <ChatPage
            stage={stage}
            workspaceId={workspaceId}
            errorMessage={errorMessage}
            onUploaded={handleUploaded}
            onReady={handleReady}
            onFailed={handleFailed}
            onRetry={handleRetry}
          />
        </div>

        {flashcardsEnabled && (
          <div className="app-main-page" hidden={currentPage !== "flashcards"}>
            <FlashcardsPage workspaceId={workspaceId} />
          </div>
        )}
      </main>

      {showAddFiles && (
        <AddFilesModal onSubmit={handleAddFiles} onClose={() => setShowAddFiles(false)} />
      )}

      {showDeleteConfirm && (
        <ConfirmDialog
          title="Delete workspace?"
          message={
            TOPICS_ENABLED
              ? "This permanently deletes all files, topics, and flashcards in this workspace."
              : "This permanently deletes all files and indexed content in this workspace."
          }
          confirmLabel="Delete"
          confirming={deleting}
          onCancel={() => setShowDeleteConfirm(false)}
          onConfirm={handleDelete}
        />
      )}
    </div>
  );
}
