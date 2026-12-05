"""chunk text and retrieval metadata

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("chunks") as batch_op:
        batch_op.add_column(sa.Column("kind", sa.String(length=30), nullable=False,
                                      server_default="article"))
        batch_op.add_column(sa.Column("part", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("text", sa.Text(), nullable=False, server_default=""))
        batch_op.add_column(sa.Column("embed_text", sa.Text(), nullable=False, server_default=""))
        batch_op.add_column(sa.Column("token_estimate", sa.Integer(), nullable=False,
                                      server_default="0"))
        batch_op.add_column(sa.Column("season", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("is_synthetic", sa.Boolean(), nullable=False,
                                      server_default=sa.false()))
        batch_op.add_column(sa.Column("decision_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key("fk_chunks_decision_id_decisions", "decisions",
                                    ["decision_id"], ["id"], ondelete="CASCADE")
        batch_op.create_index("ix_chunks_kind", ["kind"])
        batch_op.create_index("ix_chunks_index_version", ["index_version"])


def downgrade() -> None:
    with op.batch_alter_table("chunks") as batch_op:
        batch_op.drop_index("ix_chunks_index_version")
        batch_op.drop_index("ix_chunks_kind")
        batch_op.drop_constraint("fk_chunks_decision_id_decisions", type_="foreignkey")
        for col in ("decision_id", "is_synthetic", "season", "token_estimate", "embed_text",
                    "text", "part", "kind"):
            batch_op.drop_column(col)
