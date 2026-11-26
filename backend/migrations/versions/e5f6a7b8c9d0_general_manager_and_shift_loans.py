"""General Manager role at every store; one-shift loans between stores

- Adds the built-in "General Manager" role (above Manager, with Owner powers) to every
  location that doesn't have one. Nobody is given it.
- shift_assignment.loaned_from_location_id: set when an owner or general manager puts someone
  from another store of the company on one shift. NULL for everyone else.

Revision ID: e5f6a7b8c9d0
Revises: e4d5e6f7a8b9
"""
from alembic import op
import sqlalchemy as sa

revision = "e5f6a7b8c9d0"
down_revision = "e4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        INSERT INTO role (name, location_id, is_system)
        SELECT 'General Manager', l.loc_id, TRUE
        FROM location l
        WHERE NOT EXISTS (
            SELECT 1 FROM role r WHERE r.location_id = l.loc_id AND lower(r.name) = 'general manager'
        )
    """)
    op.add_column("shift_assignment", sa.Column(
        "loaned_from_location_id", sa.BigInteger(),
        sa.ForeignKey("location.loc_id", ondelete="SET NULL"), nullable=True))


def downgrade():
    op.drop_column("shift_assignment", "loaned_from_location_id")
    # Only the unused built-in GM roles; one somebody holds is left alone.
    op.execute("""
        DELETE FROM role r
        WHERE r.is_system AND lower(r.name) = 'general manager'
          AND NOT EXISTS (SELECT 1 FROM employment e WHERE e.role_id = r.role_id)
    """)
