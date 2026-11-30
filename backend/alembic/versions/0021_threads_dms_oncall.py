"""team: threads, direct messages, incident rooms; projects: on call; users: daily digest

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-01 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0021'
down_revision: Union[str, Sequence[str], None] = '0020'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('team_messages', sa.Column('thread_id', sa.String(length=36), nullable=True))
    op.create_index('ix_team_messages_thread_id', 'team_messages', ['thread_id'])
    op.add_column('team_channels', sa.Column('kind', sa.String(length=8), server_default='channel', nullable=False))
    op.add_column('team_channels', sa.Column('dm_key', sa.String(length=80), nullable=True))
    op.add_column('team_channels', sa.Column('incident_id', sa.String(length=36), nullable=True))
    op.create_unique_constraint('uq_team_channels_dm', 'team_channels', ['project_id', 'dm_key'])
    op.add_column('projects', sa.Column('oncall_user_id', sa.String(length=36), nullable=True))
    op.add_column('users', sa.Column('daily_digest', sa.Boolean(), server_default='true', nullable=False))


def downgrade() -> None:
    op.drop_column('users', 'daily_digest')
    op.drop_column('projects', 'oncall_user_id')
    op.drop_constraint('uq_team_channels_dm', 'team_channels', type_='unique')
    for column in ('incident_id', 'dm_key', 'kind'):
        op.drop_column('team_channels', column)
    op.drop_index('ix_team_messages_thread_id', table_name='team_messages')
    op.drop_column('team_messages', 'thread_id')
