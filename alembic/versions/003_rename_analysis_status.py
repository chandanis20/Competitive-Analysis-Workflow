"""Rename analysis status values to match the assignment vocabulary.

The code originally wrote `pending` and `processing`. The assignment names the
states `queued`, `running`, `completed` and `failed`. Only the stored values
change here; the column itself is untouched.

Revision ID: 003
Revises: 002
"""

from alembic import op

revision = "003"
down_revision = "002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE analyses SET status = 'queued' WHERE status = 'pending'")
    op.execute("UPDATE analyses SET status = 'running' WHERE status = 'processing'")


def downgrade() -> None:
    op.execute("UPDATE analyses SET status = 'pending' WHERE status = 'queued'")
    op.execute("UPDATE analyses SET status = 'processing' WHERE status = 'running'")
