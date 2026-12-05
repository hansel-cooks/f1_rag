"""ask_traces: one row per /ask request (retrieval ids, model, latency, index version)

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ask_traces",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column("question_sha256", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=30), nullable=False),
        sa.Column("retrieved_chunk_ids", sa.JSON(), nullable=False),
        sa.Column("cited_chunk_ids", sa.JSON(), nullable=False),
        sa.Column("index_version", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=30), nullable=True),
        sa.Column("model", sa.String(length=100), nullable=True),
        sa.Column("llm_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("citation_errors", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
    )
    with op.batch_alter_table("ask_traces") as batch_op:
        batch_op.create_index("ix_ask_traces_created_at", ["created_at"])


def downgrade() -> None:
    with op.batch_alter_table("ask_traces") as batch_op:
        batch_op.drop_index("ix_ask_traces_created_at")
    op.drop_table("ask_traces")
