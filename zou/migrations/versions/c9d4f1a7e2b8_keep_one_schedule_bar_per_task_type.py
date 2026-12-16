"""keep one schedule bar per task type

The unique constraint of the schedule items ignores the rows without an
object, because two null values are distinct. Two parallel requests could
thus create two bars for the same task type of a production. Of such bars,
keep the one that was changed last.

Revision ID: c9d4f1a7e2b8
Revises: b7e2c4a9d1f3
Create Date: 2026-12-16 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c9d4f1a7e2b8"
down_revision = "b7e2c4a9d1f3"
branch_labels = None
depends_on = None


def upgrade():
    # A bar created between the cleanup and the index would make the index
    # fail. Reads go on.
    op.execute("LOCK TABLE schedule_item IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DELETE FROM schedule_item
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY project_id, task_type_id
                    ORDER BY COALESCE(updated_at, created_at) DESC NULLS LAST,
                        id
                ) AS position
                FROM schedule_item
                WHERE object_id IS NULL
                    AND project_id IS NOT NULL
                    AND task_type_id IS NOT NULL
            ) AS bars
            WHERE position > 1
        )
        """)
    op.create_index(
        "schedule_item_task_type_uc",
        "schedule_item",
        ["project_id", "task_type_id"],
        unique=True,
        postgresql_where=sa.text("object_id IS NULL"),
    )


def downgrade():
    op.drop_index("schedule_item_task_type_uc", table_name="schedule_item")
