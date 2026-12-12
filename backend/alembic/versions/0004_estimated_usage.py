"""estimated usage columns, kept apart from provider-reported usage

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("deployment_attempts", sa.Column("estimated_input_tokens", sa.Integer()))
    op.add_column("deployment_attempts", sa.Column("estimated_output_tokens", sa.Integer()))
    op.add_column("deployment_attempts", sa.Column("estimated_cost", sa.Text()))


def downgrade() -> None:
    with op.batch_alter_table("deployment_attempts") as batch:
        batch.drop_column("estimated_cost")
        batch.drop_column("estimated_output_tokens")
        batch.drop_column("estimated_input_tokens")
