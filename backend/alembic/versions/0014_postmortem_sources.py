"""postmortems written from a debug analysis or a fix pull request

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-30 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0014'
down_revision: Union[str, Sequence[str], None] = '0013'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('postmortems', sa.Column('debug_run_id', sa.String(length=36), nullable=True))
    op.add_column('postmortems', sa.Column('fix_id', sa.String(length=36), nullable=True))
    op.create_foreign_key('fk_postmortems_debug_run', 'postmortems', 'debug_runs', ['debug_run_id'], ['id'], ondelete='SET NULL')
    op.create_foreign_key('fk_postmortems_fix', 'postmortems', 'action_requests', ['fix_id'], ['id'], ondelete='SET NULL')
    # One postmortem per analysis and per fix.
    op.create_index('uq_postmortems_debug_run', 'postmortems', ['debug_run_id'], unique=True,
                    postgresql_where=sa.text('debug_run_id IS NOT NULL'))
    op.create_index('uq_postmortems_fix', 'postmortems', ['fix_id'], unique=True,
                    postgresql_where=sa.text('fix_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_postmortems_fix', table_name='postmortems')
    op.drop_index('uq_postmortems_debug_run', table_name='postmortems')
    op.drop_constraint('fk_postmortems_fix', 'postmortems', type_='foreignkey')
    op.drop_constraint('fk_postmortems_debug_run', 'postmortems', type_='foreignkey')
    op.drop_column('postmortems', 'fix_id')
    op.drop_column('postmortems', 'debug_run_id')
