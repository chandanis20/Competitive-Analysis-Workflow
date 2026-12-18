"""Create email_connections: one customer's own sending account.

Tokens are stored encrypted (Fernet) by the application; this migration only
holds the ciphertext. Nothing here is readable without EMAIL_ENCRYPTION_KEY.

Revision ID: 004
Revises: 003
Create Date: 2026-12-17
"""
from alembic import op
import sqlalchemy as sa

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "email_connections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "customer_id",
            sa.Uuid(),
            sa.ForeignKey("customers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False, server_default="gmail_oauth"),
        sa.Column("sender_email", sa.String(320), nullable=False),
        sa.Column("access_token_enc", sa.Text(), nullable=False),
        sa.Column("refresh_token_enc", sa.Text(), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scopes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_email_connections_customer_id", "email_connections", ["customer_id"])
    # One row per (customer, sending address): re-consent updates rather than piles up.
    op.create_index(
        "ux_email_connections_customer_sender",
        "email_connections",
        ["customer_id", "sender_email"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ux_email_connections_customer_sender", table_name="email_connections")
    op.drop_index("ix_email_connections_customer_id", table_name="email_connections")
    op.drop_table("email_connections")
