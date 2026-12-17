"""index the hot lists and foreign keys

PostgreSQL does not index a foreign key. Without an index, each deletion of
a referenced row reads the whole referencing table. The other indexes serve
the lists and the counts that sorted or read all the rows of their filter.

The two dropped indexes hold the first column of a wider index.

Revision ID: d2a7f3c8b604
Revises: c9d4f1a7e2b8
Create Date: 2026-12-17 14:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d2a7f3c8b604"
down_revision = "c9d4f1a7e2b8"
branch_labels = None
depends_on = None

FOREIGN_KEYS = [
    ("asset_instance_link", "asset_instance_id"),
    ("chat_participant", "person_id"),
    ("comment_acknoledgments", "person"),
    ("comment_department_mentions", "department"),
    ("comment_mentions", "person"),
    ("entity", "preview_file_id"),
    ("entity", "ready_for"),
    ("entity_concept_link", "entity_out_id"),
    ("production_schedule_version_task_link_person_link", "person_id"),
]

# Index name, table, columns, condition
LISTS = [
    ("ix_login_log_created_at", "login_log", ["created_at"], None),
    (
        "ix_notification_person_id_created_at",
        "notification",
        ["person_id", "created_at"],
        None,
    ),
    ("ix_notification_unread", "notification", ["person_id"], "NOT read"),
    (
        "ix_preview_file_not_ready",
        "preview_file",
        ["created_at"],
        "status IN ('broken', 'missing', 'processing')",
    ),
    (
        "ix_task_project_id_updated_at",
        "task",
        ["project_id", "updated_at"],
        None,
    ),
    ("ix_time_spent_date", "time_spent", ["date"], None),
]

COVERED = [
    ("api_event", "project_id"),
    ("notification", "person_id"),
]


def create_index(name, table, columns, condition=None):
    op.create_index(
        name,
        table,
        columns,
        unique=False,
        postgresql_concurrently=True,
        postgresql_where=sa.text(condition) if condition else None,
        if_not_exists=True,
    )


def drop_index(name, table):
    op.drop_index(
        name,
        table_name=table,
        postgresql_concurrently=True,
        if_exists=True,
    )


def upgrade():
    # Some of these tables are large: the indexes are built concurrently so
    # that writes go on during the migration.
    # Caveat: if a concurrent build is interrupted, Postgres keeps an
    # INVALID index that if_not_exists will skip on retry; drop it
    # manually (check pg_index.indisvalid) before re-running.
    with op.get_context().autocommit_block():
        for table, column in FOREIGN_KEYS:
            create_index(op.f(f"ix_{table}_{column}"), table, [column])
        for name, table, columns, condition in LISTS:
            create_index(name, table, columns, condition)
        for table, column in COVERED:
            drop_index(op.f(f"ix_{table}_{column}"), table)


def downgrade():
    with op.get_context().autocommit_block():
        for table, column in COVERED:
            create_index(op.f(f"ix_{table}_{column}"), table, [column])
        for name, table, _, _ in reversed(LISTS):
            drop_index(name, table)
        for table, column in reversed(FOREIGN_KEYS):
            drop_index(op.f(f"ix_{table}_{column}"), table)
