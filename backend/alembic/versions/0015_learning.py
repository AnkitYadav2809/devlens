"""learning: question embeddings on debug runs, automatic test questions

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-30 14:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

from app.core.config import settings

revision: str = '0015'
down_revision: Union[str, Sequence[str], None] = '0014'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Filled in lazily, to spot the same problem being debugged again.
    op.add_column('debug_runs', sa.Column('question_embedding', Vector(settings.EMBEDDING_DIM), nullable=True))
    # manual, or where an automatic test question came from (a well-rated or resolved run).
    op.add_column('eval_questions', sa.Column('origin', sa.String(length=32), server_default='manual', nullable=False))
    op.add_column('eval_questions', sa.Column('source_id', sa.String(length=36), nullable=True))
    op.create_index('uq_eval_questions_source', 'eval_questions', ['project_id', 'source_id'], unique=True,
                    postgresql_where=sa.text('source_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_eval_questions_source', table_name='eval_questions')
    op.drop_column('eval_questions', 'source_id')
    op.drop_column('eval_questions', 'origin')
    op.drop_column('debug_runs', 'question_embedding')
