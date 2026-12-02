"""Attendance rules: store attendance settings, punch sources, payable times, attendance exceptions

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
"""
from alembic import op
import sqlalchemy as sa

revision = "d0e1f2a3b4c5"
down_revision = "c9d0e1f2a3b4"
branch_labels = None
depends_on = None

POLICY_COLS = [("early_clock_in_minutes", "15"), ("late_clock_in_minutes", "15"), ("early_clock_out_minutes", "15"),
               ("late_clock_out_minutes", "15"), ("late_grace_minutes", "5"), ("missed_clock_in_minutes", "15"),
               ("rounding_minutes", "0"), ("break_reminder_minutes", "30")]


def upgrade():
    for name, default in POLICY_COLS:
        op.add_column("labor_policy", sa.Column(name, sa.Integer(), nullable=False, server_default=default))
    op.add_column("labor_policy", sa.Column("auto_punch_out_minutes", sa.Integer(), nullable=True))
    op.add_column("time_entry", sa.Column("clock_in_source", sa.Text(), nullable=True))
    op.add_column("time_entry", sa.Column("clock_out_source", sa.Text(), nullable=True))
    op.add_column("time_entry", sa.Column("auto_punched_out", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("time_entry", sa.Column("payable_clock_in", sa.DateTime(timezone=True), nullable=True))
    op.add_column("time_entry", sa.Column("payable_clock_out", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "attendance_exception",
        sa.Column("exception_id", sa.BigInteger(), primary_key=True),
        sa.Column("comp_id", sa.BigInteger(), sa.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False),
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("shift_id", sa.BigInteger(), sa.ForeignKey("shift.shift_id", ondelete="SET NULL"), nullable=True),
        sa.Column("entry_id", sa.BigInteger(), sa.ForeignKey("time_entry.entry_id", ondelete="SET NULL"), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False, server_default="warning"),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="open"),
        sa.Column("resolved_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("history", sa.JSON(), nullable=True),
        sa.Column("dedupe_key", sa.Text(), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('open','acknowledged','resolved','dismissed')", name="ck_attendance_exception_status"),
    )
    for col in ("comp_id", "location_id", "user_id"):
        op.create_index(f"ix_attendance_exception_{col}", "attendance_exception", [col])


def downgrade():
    op.drop_table("attendance_exception")
    for col in ("payable_clock_out", "payable_clock_in", "auto_punched_out", "clock_out_source", "clock_in_source"):
        op.drop_column("time_entry", col)
    op.drop_column("labor_policy", "auto_punch_out_minutes")
    for name, _ in reversed(POLICY_COLS):
        op.drop_column("labor_policy", name)
