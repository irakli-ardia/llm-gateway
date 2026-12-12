"""budget hold age and explicit release audit

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("budget_holds", sa.Column("created_at", sa.DateTime(timezone=True)))
    op.add_column("budget_holds", sa.Column("released_at", sa.DateTime(timezone=True)))
    op.add_column("budget_holds", sa.Column("release_reason", sa.Text()))


def downgrade() -> None:
    with op.batch_alter_table("budget_holds") as batch:
        batch.drop_column("release_reason")
        batch.drop_column("released_at")
        batch.drop_column("created_at")
