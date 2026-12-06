"""chunk_vectors: dense vectors stored in the main database (VECTOR_STORE=sql)

Revision ID: 0006
Revises: 0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chunk_vectors",
        sa.Column("collection", sa.String(length=120), primary_key=True),
        sa.Column("chunk_id", sa.Integer(), primary_key=True),
        sa.Column("dim", sa.Integer(), nullable=False),
        sa.Column("vector", sa.LargeBinary(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    with op.batch_alter_table("chunk_vectors") as batch_op:
        batch_op.create_index("ix_chunk_vectors_updated_at", ["updated_at"])


def downgrade() -> None:
    with op.batch_alter_table("chunk_vectors") as batch_op:
        batch_op.drop_index("ix_chunk_vectors_updated_at")
    op.drop_table("chunk_vectors")
