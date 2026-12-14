"""add project and template task_type_task_status links

A project or a template can restrict the task statuses available for a task
type. Existing projects have no rows, so all their task statuses stay
available.

Revision ID: b7e2c4a9d1f3
Revises: 57259b3e4dfb
Create Date: 2026-12-11 10:00:00.000000

"""

import sqlalchemy as sa
import sqlalchemy_utils
from alembic import op

# revision identifiers, used by Alembic.
revision = "b7e2c4a9d1f3"
down_revision = "57259b3e4dfb"
branch_labels = None
depends_on = None

TABLES = {
    "project_task_type_task_status_link": ("project_id", "project"),
    "project_template_task_type_task_status_link": (
        "project_template_id",
        "project_template",
    ),
}


def upgrade():
    uuid_type = sqlalchemy_utils.types.uuid.UUIDType(binary=False)
    for table, (owner_column, owner_table) in TABLES.items():
        columns = [owner_column, "task_type_id", "task_status_id"]
        op.create_table(
            table,
            sa.Column(owner_column, uuid_type, nullable=False),
            sa.Column("task_type_id", uuid_type, nullable=False),
            sa.Column("task_status_id", uuid_type, nullable=False),
            sa.ForeignKeyConstraint(
                [owner_column], [f"{owner_table}.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["task_type_id"], ["task_type.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["task_status_id"], ["task_status.id"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint(*columns),
        )
        with op.batch_alter_table(table, schema=None) as batch_op:
            for column in columns:
                batch_op.create_index(
                    batch_op.f(f"ix_{table}_{column}"), [column], unique=False
                )


def downgrade():
    for table in TABLES:
        op.drop_table(table)
