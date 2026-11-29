"""action requests that don't belong to a debug run (a fix proposed from a chat answer)

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-30 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0013'
down_revision: Union[str, Sequence[str], None] = '0012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('action_requests', 'run_id', existing_type=sa.String(length=36), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM action_requests WHERE run_id IS NULL")
    op.alter_column('action_requests', 'run_id', existing_type=sa.String(length=36), nullable=False)
