"""add the validation status of the output files

Revision ID: c4d9e2f7a1b3
Revises: d2a7f3c8b604
Create Date: 2026-12-21 16:00:00.000000

"""

import sqlalchemy as sa
import sqlalchemy_utils
from alembic import op

# revision identifiers, used by Alembic.
revision = "c4d9e2f7a1b3"
down_revision = "d2a7f3c8b604"
branch_labels = None
depends_on = None

VALIDATION_STATUSES = [
    ("validated", "Validated"),
    ("rejected", "Rejected"),
    ("neutral", "Neutral"),
]


def upgrade():
    with op.batch_alter_table("output_file", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "validation_status",
                sqlalchemy_utils.types.choice.ChoiceType(VALIDATION_STATUSES),
                nullable=False,
                server_default="neutral",
            )
        )


def downgrade():
    with op.batch_alter_table("output_file", schema=None) as batch_op:
        batch_op.drop_column("validation_status")
