"""Add client playlist version change setting to projects

Revision ID: d37876a68873
Revises: c4d9e2f7a1b3
Create Date: 2026-12-23 10:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d37876a68873"
down_revision = "c4d9e2f7a1b3"
branch_labels = None
depends_on = None

COLUMN = "is_client_playlist_version_change_allowed"
TABLES = ("project", "project_template")


def upgrade():
    for table in TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    COLUMN,
                    sa.Boolean(),
                    nullable=True,
                    server_default=sa.text("false"),
                )
            )


def downgrade():
    for table in TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column(COLUMN)
