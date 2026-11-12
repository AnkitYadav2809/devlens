"""users, pending imports, debug run status index

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-30

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    # Members created under the dev auth stub have no user row and cannot be kept.
    op.execute("DELETE FROM project_members")
    op.alter_column("project_members", "user_id", type_=sa.String(36), existing_nullable=False)
    op.create_foreign_key(
        "project_members_user_id_fkey", "project_members", "users", ["user_id"], ["id"], ondelete="CASCADE"
    )

    op.create_table(
        "pending_imports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("sanitized_content", sa.Text(), nullable=False),
        sa.Column("findings", postgresql.JSONB(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_pending_imports_project_id", "pending_imports", ["project_id"])
    op.create_index("ix_pending_imports_expires_at", "pending_imports", ["expires_at"])

    op.create_index("ix_debug_runs_status", "debug_runs", ["status"])


def downgrade() -> None:
    op.drop_index("ix_debug_runs_status", "debug_runs")
    op.drop_table("pending_imports")
    op.drop_constraint("project_members_user_id_fkey", "project_members", type_="foreignkey")
    op.alter_column("project_members", "user_id", type_=sa.String(64), existing_nullable=False)
    op.drop_table("users")
