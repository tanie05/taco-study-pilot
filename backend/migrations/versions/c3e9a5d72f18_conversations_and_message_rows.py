"""conversations + one row per chat message

Splits each (question, answer) chat_messages row into a user row and an
assistant row, grouped under a conversation (one per workspace that already
has chat history). The existing row is kept as the assistant row so message
ids that clients already hold stay valid.

Revision ID: c3e9a5d72f18
Revises: b2d8f3a41c57
Create Date: 2026-12-27 12:00:00.000000

"""
import uuid

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c3e9a5d72f18'
down_revision = 'b2d8f3a41c57'
branch_labels = None
depends_on = None

TITLE_MAX = 60


def _title(question):
    question = " ".join((question or "").split())
    return question if len(question) <= TITLE_MAX else question[: TITLE_MAX - 1].rstrip() + "…"


def upgrade():
    op.create_table(
        'conversations',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('title', sa.String(length=120), nullable=True),
        sa.Column('summary', sa.Text(), nullable=True),
        sa.Column('summary_through', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_conversations_workspace_id', 'conversations', ['workspace_id'])

    # New columns start nullable so existing rows can be backfilled.
    op.add_column('chat_messages', sa.Column('conversation_id', sa.String(length=36), nullable=True))
    op.add_column('chat_messages', sa.Column('parent_id', sa.String(length=36), nullable=True))
    op.add_column('chat_messages', sa.Column('role', sa.String(length=20), nullable=True))
    op.add_column('chat_messages', sa.Column('content', sa.Text(), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT id, workspace_id, question, answer, created_at FROM chat_messages ORDER BY created_at"
    )).mappings().all()

    conversation_ids = {}  # workspace_id -> conversation id (rows are oldest first)
    for row in rows:
        conv_id = conversation_ids.get(row['workspace_id'])
        if conv_id is None:
            conv_id = conversation_ids[row['workspace_id']] = str(uuid.uuid4())
            conn.execute(sa.text(
                "INSERT INTO conversations (id, workspace_id, title, created_at, updated_at) "
                "VALUES (:id, :workspace_id, :title, COALESCE(:created_at, now()), COALESCE(:created_at, now()))"
            ), {"id": conv_id, "workspace_id": row['workspace_id'],
                "title": _title(row['question']), "created_at": row['created_at']})

        user_id = str(uuid.uuid4())
        # The question is stored 1ms before its answer so ordering by
        # created_at keeps each turn as user -> assistant. workspace_id and
        # question are still NOT NULL at this point (dropped below), so the
        # new row carries them too.
        conn.execute(sa.text(
            "INSERT INTO chat_messages (id, workspace_id, question, conversation_id, role, content, status, created_at) "
            "VALUES (:id, :workspace_id, :question, :conv, 'user', :question, 'ready', "
            "COALESCE(:created_at, now()) - interval '1 millisecond')"
        ), {"id": user_id, "workspace_id": row['workspace_id'], "conv": conv_id,
            "question": row['question'], "created_at": row['created_at']})
        conn.execute(sa.text(
            "UPDATE chat_messages SET conversation_id = :conv, parent_id = :parent, "
            "role = 'assistant', content = :answer, created_at = COALESCE(created_at, now()) WHERE id = :id"
        ), {"conv": conv_id, "parent": user_id, "answer": row['answer'], "id": row['id']})

    op.alter_column('chat_messages', 'conversation_id', nullable=False)
    op.alter_column('chat_messages', 'role', nullable=False)
    op.create_foreign_key(
        'fk_chat_messages_conversation_id', 'chat_messages', 'conversations',
        ['conversation_id'], ['id'], ondelete='CASCADE',
    )
    op.create_foreign_key(
        'fk_chat_messages_parent_id', 'chat_messages', 'chat_messages',
        ['parent_id'], ['id'], ondelete='CASCADE',
    )

    op.drop_index('ix_chat_messages_workspace_id', table_name='chat_messages')
    op.drop_column('chat_messages', 'workspace_id')
    op.drop_column('chat_messages', 'question')
    op.drop_column('chat_messages', 'answer')
    op.create_index(
        'ix_chat_messages_conversation_created', 'chat_messages', ['conversation_id', 'created_at']
    )


def downgrade():
    # Folds each user/assistant pair back into one (question, answer) row.
    # Summaries, titles and conversation boundaries are lost.
    op.drop_index('ix_chat_messages_conversation_created', table_name='chat_messages')
    op.add_column('chat_messages', sa.Column('workspace_id', sa.String(length=36), nullable=True))
    op.add_column('chat_messages', sa.Column('question', sa.Text(), nullable=True))
    op.add_column('chat_messages', sa.Column('answer', sa.Text(), nullable=True))

    op.execute(
        """
        UPDATE chat_messages a
        SET workspace_id = c.workspace_id,
            answer = a.content,
            question = COALESCE(
                (SELECT u.content FROM chat_messages u WHERE u.id = a.parent_id),
                (SELECT u.content FROM chat_messages u
                   WHERE u.conversation_id = a.conversation_id AND u.role = 'user'
                     AND u.created_at <= a.created_at
                   ORDER BY u.created_at DESC LIMIT 1),
                ''
            )
        FROM conversations c
        WHERE c.id = a.conversation_id AND a.role = 'assistant'
        """
    )
    # parent_id is ON DELETE CASCADE: detach the answers first or deleting
    # the question rows would delete them too.
    op.execute("UPDATE chat_messages SET parent_id = NULL")
    op.execute("DELETE FROM chat_messages WHERE role = 'user'")

    op.alter_column('chat_messages', 'workspace_id', nullable=False)
    op.alter_column('chat_messages', 'question', nullable=False)
    op.create_foreign_key(
        'chat_messages_workspace_id_fkey', 'chat_messages', 'workspaces',
        ['workspace_id'], ['id'], ondelete='CASCADE',
    )
    op.create_index('ix_chat_messages_workspace_id', 'chat_messages', ['workspace_id'])

    op.drop_constraint('fk_chat_messages_parent_id', 'chat_messages', type_='foreignkey')
    op.drop_constraint('fk_chat_messages_conversation_id', 'chat_messages', type_='foreignkey')
    op.drop_column('chat_messages', 'content')
    op.drop_column('chat_messages', 'role')
    op.drop_column('chat_messages', 'parent_id')
    op.drop_column('chat_messages', 'conversation_id')
    op.drop_index('ix_conversations_workspace_id', table_name='conversations')
    op.drop_table('conversations')
