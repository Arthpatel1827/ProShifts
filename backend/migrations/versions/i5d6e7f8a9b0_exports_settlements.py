"""Payroll export versions and holiday settlements (independent review, Jan 1 2027: P01, P08)

Adds:
- payroll_export: each payroll CSV as issued, numbered per pay period, with the holiday
  obligations it carries. A changed re-export names the version it replaces.
- holiday_settlement: confirmation that an exported holiday payment was actually paid
  (provider reference or a documented note); reversals are recorded, never deleted.
- ix_holiday_entitlement_pay_store_date: the outstanding-obligations query by pay store and date.

Only adds tables and an index. Rollback:
    flask --app app.py db downgrade h4c5d6e7f8a9
drops both tables (any exports and settlements recorded since) and the index.

Revision ID: i5d6e7f8a9b0
Revises: h4c5d6e7f8a9
"""
from alembic import op
import sqlalchemy as sa

revision = "i5d6e7f8a9b0"
down_revision = "h4c5d6e7f8a9"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "payroll_export",
        sa.Column("export_id", sa.BigInteger(), primary_key=True),
        sa.Column("period_id", sa.BigInteger(), sa.ForeignKey("pay_period.period_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("replaces_id", sa.BigInteger(), sa.ForeignKey("payroll_export.export_id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("body_sha256", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("obligations", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("period_id", "version", name="uq_payroll_export_version"),
    )
    op.create_index("ix_payroll_export_period_id", "payroll_export", ["period_id"])
    op.create_table(
        "holiday_settlement",
        sa.Column("settle_id", sa.BigInteger(), primary_key=True),
        sa.Column("ent_id", sa.BigInteger(), sa.ForeignKey("holiday_entitlement.ent_id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("part", sa.Text(), nullable=False),
        sa.Column("export_id", sa.BigInteger(), sa.ForeignKey("payroll_export.export_id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("period_id", sa.BigInteger(), sa.ForeignKey("pay_period.period_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("amount", sa.Numeric(10, 2), nullable=True),
        sa.Column("reference", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("settled_on", sa.Date(), nullable=False),
        sa.Column("recorded_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.Column("reversed_at", sa.DateTime(), nullable=True),
        sa.Column("reversed_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("reversed_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("part IN ('holiday','substitute')", name="ck_holiday_settlement_part"),
        sa.CheckConstraint("reference IS NOT NULL OR note IS NOT NULL", name="ck_holiday_settlement_evidence"),
    )
    op.create_index("ix_holiday_settlement_ent_id", "holiday_settlement", ["ent_id"])
    op.create_index("ix_holiday_entitlement_pay_store_date", "holiday_entitlement", ["pay_location_id", "holiday_date"])


def downgrade():
    op.drop_index("ix_holiday_entitlement_pay_store_date", table_name="holiday_entitlement")
    op.drop_index("ix_holiday_settlement_ent_id", table_name="holiday_settlement")
    op.drop_table("holiday_settlement")
    op.drop_index("ix_payroll_export_period_id", table_name="payroll_export")
    op.drop_table("payroll_export")
