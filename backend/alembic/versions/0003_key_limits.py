"""optional per-key rate limit and spending cap, with the holds that enforce it

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("gateway_keys", sa.Column("rate_limit_per_minute", sa.Integer(), nullable=True))
    op.add_column("gateway_keys", sa.Column("budget", sa.Text(), nullable=True))
    op.create_table(
        "budget_holds",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key_id", sa.Integer(), sa.ForeignKey("gateway_keys.id"), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("deployment_id", sa.Text(), nullable=False),
        sa.Column("amount", sa.Text(), nullable=False),
    )
    op.create_index("ix_budget_holds_key_id", "budget_holds", ["key_id"])
    op.create_index("ix_budget_holds_request_id", "budget_holds", ["request_id"])


def downgrade() -> None:
    op.drop_table("budget_holds")
    with op.batch_alter_table("gateway_keys") as batch:
        batch.drop_column("budget")
        batch.drop_column("rate_limit_per_minute")
