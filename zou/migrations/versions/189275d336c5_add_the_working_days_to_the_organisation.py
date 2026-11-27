"""add the working days to the organisation

A studio sets the days of the week it works. The existing studios keep
the week from Monday to Friday.

Revision ID: 189275d336c5
Revises: 86346da6e01d
Create Date: 2026-11-27 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "189275d336c5"
down_revision = "86346da6e01d"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("organisation", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "working_days",
                sa.ARRAY(sa.Float()),
                nullable=False,
                server_default="{1,1,1,1,1,0,0}",
            )
        )


def downgrade():
    with op.batch_alter_table("organisation", schema=None) as batch_op:
        batch_op.drop_column("working_days")
