"""Ontario public holiday pay (M7)

Adds:
- holiday_entitlement: one row per employer, employee and public holiday (facts, decision,
  substitute day, payroll-provider result, frozen result per paying period).
- holiday_earnings_record: verified regular wages / vacation pay ProShifts doesn't hold, with an
  external reference; voided, never deleted.
- employment.vacation_pay_method / vacation_pay_percent (NULL = unknown -> review).
- labor_policy.holiday_history_start (NULL = not set -> earlier lookback days go to review).

Only adds tables and nullable columns: no existing data changes. Rollback:
    flask --app app.py db downgrade f2a3b4c5d6e7
drops the two tables (and any holiday decisions recorded in them) and the three columns.

Revision ID: g3b4c5d6e7f8
Revises: f2a3b4c5d6e7
"""
from alembic import op
import sqlalchemy as sa

revision = "g3b4c5d6e7f8"
down_revision = "f2a3b4c5d6e7"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("employment", sa.Column("vacation_pay_method", sa.Text(), nullable=True))
    op.add_column("employment", sa.Column("vacation_pay_percent", sa.Numeric(5, 2), nullable=True))
    op.add_column("labor_policy", sa.Column("holiday_history_start", sa.Date(), nullable=True))

    op.create_table(
        "holiday_entitlement",
        sa.Column("ent_id", sa.BigInteger(), primary_key=True),
        sa.Column("comp_id", sa.BigInteger(), sa.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("pay_location_id", sa.BigInteger(), sa.ForeignKey("location.loc_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("holiday_name", sa.Text(), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("decided_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("history", sa.JSON(), nullable=False),
        sa.Column("substitute_date", sa.Date(), nullable=True),
        sa.Column("statement_given_on", sa.Date(), nullable=True),
        sa.Column("extension_agreement_date", sa.Date(), nullable=True),
        sa.Column("external_amount", sa.Numeric(10, 2), nullable=True),
        sa.Column("external_reference", sa.Text(), nullable=True),
        sa.Column("external_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("external_at", sa.DateTime(), nullable=True),
        sa.Column("holiday_period_id", sa.BigInteger(), sa.ForeignKey("pay_period.period_id", ondelete="SET NULL"), nullable=True),
        sa.Column("substitute_period_id", sa.BigInteger(), sa.ForeignKey("pay_period.period_id", ondelete="SET NULL"), nullable=True),
        sa.Column("frozen", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("comp_id", "user_id", "holiday_date", name="uq_holiday_entitlement"),
    )
    op.create_index("ix_holiday_entitlement_comp_id", "holiday_entitlement", ["comp_id"])
    op.create_index("ix_holiday_entitlement_user_id", "holiday_entitlement", ["user_id"])
    op.create_index("ix_holiday_entitlement_pay_location_id", "holiday_entitlement", ["pay_location_id"])

    op.create_table(
        "holiday_earnings_record",
        sa.Column("record_id", sa.BigInteger(), primary_key=True),
        sa.Column("comp_id", sa.BigInteger(), sa.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("regular_wages", sa.Numeric(12, 2), nullable=True),
        sa.Column("vacation_pay", sa.Numeric(12, 2), nullable=False),
        sa.Column("external_reference", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.Column("voided_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("voided_at", sa.DateTime(), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("kind in ('earnings', 'vacation_pay')", name="ck_holiday_earnings_kind"),
        sa.CheckConstraint("end_date >= start_date", name="ck_holiday_earnings_dates"),
        sa.CheckConstraint("vacation_pay >= 0 and (regular_wages is null or regular_wages >= 0)",
                           name="ck_holiday_earnings_nonneg"),
    )
    op.create_index("ix_holiday_earnings_record_comp_id", "holiday_earnings_record", ["comp_id"])
    op.create_index("ix_holiday_earnings_record_user_id", "holiday_earnings_record", ["user_id"])


def downgrade():
    op.drop_index("ix_holiday_earnings_record_user_id", table_name="holiday_earnings_record")
    op.drop_index("ix_holiday_earnings_record_comp_id", table_name="holiday_earnings_record")
    op.drop_table("holiday_earnings_record")
    op.drop_index("ix_holiday_entitlement_pay_location_id", table_name="holiday_entitlement")
    op.drop_index("ix_holiday_entitlement_user_id", table_name="holiday_entitlement")
    op.drop_index("ix_holiday_entitlement_comp_id", table_name="holiday_entitlement")
    op.drop_table("holiday_entitlement")
    op.drop_column("labor_policy", "holiday_history_start")
    op.drop_column("employment", "vacation_pay_percent")
    op.drop_column("employment", "vacation_pay_method")
