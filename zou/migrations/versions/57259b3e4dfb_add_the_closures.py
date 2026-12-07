"""add the closures

An admin declares the days off of everyone, such as the public holidays
and a summer closure. These days are not working days for anyone. The
table starts empty.

Revision ID: 57259b3e4dfb
Revises: 189275d336c5
Create Date: 2026-12-07 14:00:00.000000

"""

import sqlalchemy as sa
import sqlalchemy_utils
from alembic import op

# revision identifiers, used by Alembic.
revision = "57259b3e4dfb"
down_revision = "189275d336c5"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "closure",
        sa.Column(
            "id",
            sqlalchemy_utils.types.uuid.UUIDType(binary=False),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.CheckConstraint("date <= end_date", name="closure_date_check"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_closure_date"),
        "closure",
        ["date"],
        unique=False,
    )


def downgrade():
    op.drop_index(op.f("ix_closure_date"), table_name="closure")
    op.drop_table("closure")
