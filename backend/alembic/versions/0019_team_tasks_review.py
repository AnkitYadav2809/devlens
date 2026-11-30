"""team: task review flow and history, chat attachments, reactions, deleted messages

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-30 21:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0019'
down_revision: Union[str, Sequence[str], None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('tasks', sa.Column('description', sa.Text(), nullable=True))
    op.add_column('tasks', sa.Column('priority', sa.String(length=8), server_default='normal', nullable=False))
    op.add_column('tasks', sa.Column('extension_due', sa.Date(), nullable=True))
    op.add_column('tasks', sa.Column('extension_reason', sa.String(length=500), nullable=True))
    op.add_column('tasks', sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.create_table(
        'task_events',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('task_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=True),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_task_events_task_id', 'task_events', ['task_id'])

    op.add_column('team_messages', sa.Column('reactions', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False))
    op.add_column('team_messages', sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        'team_attachments',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('channel_id', sa.String(length=36), nullable=False),
        sa.Column('message_id', sa.String(length=36), nullable=True),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('filename', sa.String(length=255), nullable=False),
        sa.Column('content_type', sa.String(length=100), nullable=False),
        sa.Column('size', sa.Integer(), nullable=False),
        sa.Column('data', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['channel_id'], ['team_channels.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['message_id'], ['team_messages.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_team_attachments_message_id', 'team_attachments', ['message_id'])


def downgrade() -> None:
    op.drop_index('ix_team_attachments_message_id', table_name='team_attachments')
    op.drop_table('team_attachments')
    op.drop_column('team_messages', 'deleted_at')
    op.drop_column('team_messages', 'reactions')
    op.drop_index('ix_task_events_task_id', table_name='task_events')
    op.drop_table('task_events')
    op.execute("UPDATE tasks SET status = 'open' WHERE status IN ('in_progress', 'in_review')")
    op.execute("UPDATE tasks SET status = 'done' WHERE status = 'cancelled'")
    for column in ('updated_at', 'extension_reason', 'extension_due', 'priority', 'description'):
        op.drop_column('tasks', column)
