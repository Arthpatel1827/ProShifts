"""Exemption classifications need a recorded duties check (pilot QA audit)

O. Reg. 285/01 s. 4(1)(b) and s. 8(b) exempt a person only when their work is supervisory or
managerial in character and other tasks are irregular or exceptional; s. 4(3)(b) and s. 8(l)
exempt an information technology professional as defined in s. 1. A job title is not enough, so an
exempt classification now counts only once a manager has confirmed the duties and recorded why.
Existing exempt rows keep their classification but start unconfirmed: they are treated as
standard (full ESA hours, rest and overtime rules) and flagged for review until confirmed.

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
"""
from alembic import op
import sqlalchemy as sa

revision = "f2a3b4c5d6e7"
down_revision = "e1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("employment", sa.Column("classification_basis", sa.Text(), nullable=True))
    op.add_column("employment", sa.Column("classification_confirmed_by", sa.BigInteger(),
                                          sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True))
    op.add_column("employment", sa.Column("classification_confirmed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("employment", "classification_confirmed_at")
    op.drop_column("employment", "classification_confirmed_by")
    op.drop_column("employment", "classification_basis")
