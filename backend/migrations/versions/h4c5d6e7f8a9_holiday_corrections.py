"""Ontario public holiday pay corrections (M7.1)

Adds:
- payroll_store_assignment: an employee's effective-dated primary payroll store per employer.
- holiday_entitlement.external_pay_date / external_hours_treatment: what a payroll provider's
  amount covers and when it is paid.

Only adds a table and nullable columns. Rollback:
    flask --app app.py db downgrade g3b4c5d6e7f8
drops the table (and any payroll store assignments) and the two columns.

Revision ID: h4c5d6e7f8a9
Revises: g3b4c5d6e7f8
"""
from alembic import op
import sqlalchemy as sa

revision = "h4c5d6e7f8a9"
down_revision = "g3b4c5d6e7f8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("holiday_entitlement", sa.Column("external_pay_date", sa.Date(), nullable=True))
    op.add_column("holiday_entitlement", sa.Column("external_hours_treatment", sa.Text(), nullable=True))
    op.create_table(
        "payroll_store_assignment",
        sa.Column("assign_id", sa.BigInteger(), primary_key=True),
        sa.Column("comp_id", sa.BigInteger(), sa.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("location.loc_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("set_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("set_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("comp_id", "user_id", "effective_from", name="uq_payroll_store_from"),
        sa.CheckConstraint("effective_to is null or effective_to >= effective_from", name="ck_payroll_store_dates"),
    )
    op.create_index("ix_payroll_store_assignment_comp_id", "payroll_store_assignment", ["comp_id"])
    op.create_index("ix_payroll_store_assignment_user_id", "payroll_store_assignment", ["user_id"])


def downgrade():
    op.drop_index("ix_payroll_store_assignment_user_id", table_name="payroll_store_assignment")
    op.drop_index("ix_payroll_store_assignment_comp_id", table_name="payroll_store_assignment")
    op.drop_table("payroll_store_assignment")
    op.drop_column("holiday_entitlement", "external_hours_treatment")
    op.drop_column("holiday_entitlement", "external_pay_date")
