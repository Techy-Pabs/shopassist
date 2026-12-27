"""add the search_failed outcome to messages

Revision ID: 7c1e5a9d3b42
Revises: 32b660620262
Create Date: 2026-12-16 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '7c1e5a9d3b42'
down_revision: Union[str, Sequence[str], None] = '32b660620262'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CONSTRAINT = 'ck_messages_outcome_valid'


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint(op.f(CONSTRAINT), 'messages', type_='check')
    op.create_check_constraint(
        op.f(CONSTRAINT), 'messages', "outcome IS NULL OR outcome IN ('answered', 'no_info', 'search_failed')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f(CONSTRAINT), 'messages', type_='check')
    # The old constraint doesn't allow it: no outcome, like replies saved before outcomes
    op.execute("UPDATE messages SET outcome = NULL WHERE outcome = 'search_failed'")
    op.create_check_constraint(
        op.f(CONSTRAINT), 'messages', "outcome IS NULL OR outcome IN ('answered', 'no_info')",
    )
