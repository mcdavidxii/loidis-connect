"""Carers' maximum working days a week (null = the service default, 5).

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE carer_settings ADD COLUMN max_days_week integer CHECK (max_days_week BETWEEN 1 AND 7)")


def downgrade() -> None:
    op.execute("ALTER TABLE carer_settings DROP COLUMN max_days_week")
