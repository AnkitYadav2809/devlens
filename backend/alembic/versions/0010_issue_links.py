"""issue links

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-13 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0010'
down_revision: Union[str, Sequence[str], None] = '0009'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'issue_links',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('connector_id', sa.String(length=36), nullable=True),
        sa.Column('source_kind', sa.String(length=32), nullable=False),
        sa.Column('source_id', sa.String(length=36), nullable=False),
        sa.Column('item', sa.Integer(), nullable=False),
        sa.Column('provider', sa.String(length=16), nullable=False),
        sa.Column('key', sa.String(length=64), nullable=False),
        sa.Column('url', sa.Text(), nullable=False),
        sa.Column('title', sa.String(length=300), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['connector_id'], ['connectors.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_issue_links_project_id'), 'issue_links', ['project_id'], unique=False)
    op.create_index('ix_issue_links_source', 'issue_links', ['source_kind', 'source_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_issue_links_source', table_name='issue_links')
    op.drop_index(op.f('ix_issue_links_project_id'), table_name='issue_links')
    op.drop_table('issue_links')
