"""create cot_data

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cot_data",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("long_contracts", sa.BigInteger, nullable=False),
        sa.Column("short_contracts", sa.BigInteger, nullable=False),
        sa.Column("net_position", sa.BigInteger, nullable=False),
        sa.Column("net_change", sa.BigInteger, nullable=False),
        sa.Column("cot_score", sa.Float, nullable=False),
        sa.Column("sentiment", sa.String(20), nullable=False),
        sa.Column("report_date", sa.Date, nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("currency", "report_date", name="uq_cot_currency_report_date"),
    )
    op.create_index("ix_cot_currency_report_date", "cot_data", ["currency", "report_date"])


def downgrade() -> None:
    op.drop_index("ix_cot_currency_report_date", table_name="cot_data")
    op.drop_table("cot_data")
