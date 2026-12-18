"""Add analyses.analysis_priorities: the customer's optional focus list.

Stored as JSON text rather than a Postgres ARRAY so the model stays portable
and matches how `sources` and `report_json` are already kept. Nullable, so
existing rows need no backfill: the service reads NULL as an empty list.

Revision ID: 005
Revises: 004
Create Date: 2026-12-18
"""
from alembic import op
import sqlalchemy as sa

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("analyses", sa.Column("analysis_priorities", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("analyses", "analysis_priorities")
