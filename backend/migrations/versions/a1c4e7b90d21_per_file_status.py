"""per-file ingestion status

Revision ID: a1c4e7b90d21
Revises: 732a05f59d18
Create Date: 2026-12-22 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a1c4e7b90d21'
down_revision = '732a05f59d18'
branch_labels = None
depends_on = None


def upgrade():
    # Existing rows (files already ingested before this migration) are
    # marked "ready" only if they have chunks; the rest start as "pending"
    # and are picked up the next time their workspace is processed.
    op.add_column('resource_files', sa.Column('status', sa.String(length=20), server_default='pending', nullable=False))
    op.add_column('resource_files', sa.Column('error_message', sa.Text(), nullable=True))
    op.execute("UPDATE resource_files SET status = 'ready' WHERE id IN (SELECT DISTINCT file_id FROM chunks)")


def downgrade():
    op.drop_column('resource_files', 'error_message')
    op.drop_column('resource_files', 'status')
