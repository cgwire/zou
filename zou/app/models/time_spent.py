from sqlalchemy_utils import UUIDType

from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.serializer import SerializerMixin


class TimeSpent(db.Model, BaseMixin, SerializerMixin):
    """
    This model describes the time that a person spent on a task.
    """

    duration = db.Column(db.Float, nullable=False)
    date = db.Column(db.Date, nullable=False, index=True)

    task_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("task.id"), index=True
    )
    person_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("person.id"), index=True
    )

    __table_args__ = (
        db.UniqueConstraint(
            "person_id", "task_id", "date", name="time_spent_uc"
        ),
        db.CheckConstraint("duration > 0", name="check_duration_positive"),
        db.Index("ix_time_spent_created_at_id", "created_at", "id"),
    )
