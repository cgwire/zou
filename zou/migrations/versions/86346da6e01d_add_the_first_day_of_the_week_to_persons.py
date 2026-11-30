"""add the first day of the week to persons

The weekday a person's calendars start on, from 0 (Sunday) to 6
(Saturday). An empty value lets Kitsu pick it from the country of the
person, else from their language.

Revision ID: 86346da6e01d
Revises: c4a7e19d2b63
Create Date: 2026-11-30 18:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "86346da6e01d"
down_revision = "c4a7e19d2b63"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("person", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("first_day_of_week", sa.Integer(), nullable=True)
        )


def downgrade():
    with op.batch_alter_table("person", schema=None) as batch_op:
        batch_op.drop_column("first_day_of_week")
