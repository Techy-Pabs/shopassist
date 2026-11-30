"""add guest origin to messages and conversations

Revision ID: 32b660620262
Revises: 090bb5d6384b
Create Date: 2026-11-25 15:55:34.599722

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '32b660620262'
down_revision: Union[str, Sequence[str], None] = '090bb5d6384b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('messages', sa.Column('asked_as_guest', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('conversations', sa.Column('started_as_guest', sa.Boolean(), server_default=sa.false(), nullable=False))
    # Before this, every conversation still belonged to the user who started
    # it (nothing could move one yet), so a guest's conversations, and the
    # questions in them, are exactly the guest ones
    op.execute("""
        UPDATE conversations c SET started_as_guest = true
        FROM users u
        WHERE u.id = c.user_id AND u.is_guest
    """)
    op.execute("""
        UPDATE messages m SET asked_as_guest = true
        FROM conversations c
        WHERE c.id = m.conversation_id AND c.started_as_guest AND m.role = 'user'
    """)
    # After the backfill, so the existing rows are already valid
    op.create_check_constraint(
        op.f('ck_messages_asked_as_guest_only_for_questions'), 'messages', "NOT asked_as_guest OR role = 'user'",
    )
    op.create_index(
        'ix_messages_guest_questions_created_at', 'messages', ['created_at'],
        postgresql_where=sa.text('asked_as_guest'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_messages_guest_questions_created_at', table_name='messages', postgresql_where=sa.text('asked_as_guest'))
    op.drop_constraint(op.f('ck_messages_asked_as_guest_only_for_questions'), 'messages', type_='check')
    op.drop_column('conversations', 'started_as_guest')
    op.drop_column('messages', 'asked_as_guest')
