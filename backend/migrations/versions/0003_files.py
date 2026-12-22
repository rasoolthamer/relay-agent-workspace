"""Persist validated file versions without rewriting existing text artifacts."""

from alembic import op
import sqlalchemy as sa

revision = "0003_files"
down_revision = "0002_observations"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "artifact_files",
        sa.Column("id", sa.String(36), sa.ForeignKey("artifacts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner", sa.String(36), nullable=False),
        sa.Column("format", sa.String(12), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("payload", sa.LargeBinary, nullable=False),
    )
    op.create_index("ix_approvals_state_created", "approvals", ["state", "created"])


def downgrade():
    op.drop_index("ix_approvals_state_created", table_name="approvals")
    op.drop_table("artifact_files")
