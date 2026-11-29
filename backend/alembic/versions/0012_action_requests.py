"""action requests: agent actions waiting for a person's approval

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-29 22:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0012'
down_revision: Union[str, Sequence[str], None] = '0011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'action_requests',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('requested_by', sa.String(length=36), nullable=False),
        sa.Column('decided_by', sa.String(length=36), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['run_id'], ['debug_runs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_action_requests_project_id'), 'action_requests', ['project_id'], unique=False)
    op.create_index(op.f('ix_action_requests_run_id'), 'action_requests', ['run_id'], unique=False)
    op.create_index('ix_action_requests_pending', 'action_requests', ['status', 'expires_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_action_requests_pending', table_name='action_requests')
    op.drop_index(op.f('ix_action_requests_run_id'), table_name='action_requests')
    op.drop_index(op.f('ix_action_requests_project_id'), table_name='action_requests')
    op.drop_table('action_requests')
