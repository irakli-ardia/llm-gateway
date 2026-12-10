"""chat_requests and deployment_attempts

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_requests",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("key_id", sa.Integer(), sa.ForeignKey("gateway_keys.id"), nullable=True),
        sa.Column("alias", sa.Text(), nullable=True),
        sa.Column("stream", sa.Boolean(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("deployment_id", sa.Text(), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("usage_complete", sa.Boolean(), nullable=True),
    )
    op.create_index("ix_chat_requests_started_at", "chat_requests", ["started_at"])
    op.create_index("ix_chat_requests_key_id", "chat_requests", ["key_id"])
    op.create_index("ix_chat_requests_alias", "chat_requests", ["alias"])
    op.create_table(
        "deployment_attempts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("request_id", sa.Text(), sa.ForeignKey("chat_requests.id"), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("deployment_id", sa.Text(), nullable=False),
        sa.Column("upstream_model", sa.Text(), nullable=False),
        sa.Column("input_price_per_1m", sa.Text(), nullable=False),
        sa.Column("output_price_per_1m", sa.Text(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("upstream_status", sa.Integer(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("injected", sa.Boolean(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost", sa.Text(), nullable=True),
        sa.Column("usage_complete", sa.Boolean(), nullable=False),
        sa.UniqueConstraint(
            "request_id", "attempt_no", name="uq_deployment_attempts_request_attempt"
        ),
    )


def downgrade() -> None:
    op.drop_table("deployment_attempts")
    op.drop_table("chat_requests")
