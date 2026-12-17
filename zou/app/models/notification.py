from sqlalchemy.inspection import inspect
from sqlalchemy_utils import ChoiceType, UUIDType

from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.serializer import SerializerMixin
from zou.app.utils.fields import serialize_value

TYPES = [
    ("comment", "Comment"),
    ("mention", "Mention"),
    ("assignation", "Assignation"),
    ("reply", "Reply"),
    ("reply-mention", "Reply Mention"),
    ("playlist-ready", "Playlist Ready"),
]


class Notification(db.Model, BaseMixin, SerializerMixin):
    """
    Zou stores a notification for a person when a comment, a mention, a reply,
    a task assignment or a ready playlist concerns them.
    """

    read = db.Column(db.Boolean, nullable=False, default=False)
    change = db.Column(db.Boolean, nullable=False, default=False)
    type = db.Column(ChoiceType(TYPES), nullable=False)
    person_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("person.id"),
        nullable=False,
    )
    author_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("person.id"),
        nullable=False,
        index=True,
    )
    comment_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("comment.id"),
        nullable=True,
        index=True,
    )
    task_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("task.id"),
        nullable=True,
        index=True,
    )
    playlist_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("playlist.id"),
        nullable=True,
        index=True,
    )
    reply_id = db.Column(UUIDType(binary=False), nullable=True, index=True)

    __table_args__ = (
        db.UniqueConstraint(
            "person_id",
            "author_id",
            "comment_id",
            "reply_id",
            "playlist_id",
            "type",
            name="notification_uc",
        ),
        db.Index("ix_notification_created_at_id", "created_at", "id"),
        db.Index(
            "ix_notification_person_id_created_at", "person_id", "created_at"
        ),
        db.Index(
            "ix_notification_unread",
            "person_id",
            postgresql_where=db.text("NOT read"),
        ),
    )

    def serialize(self, obj_type=None, relations=False, milliseconds=False):
        attrs = inspect(self).attrs.keys()
        obj_dict = {
            attr: serialize_value(
                getattr(self, attr), milliseconds=milliseconds
            )
            for attr in attrs
        }
        obj_dict["notification_type"] = obj_dict["type"]
        obj_dict["type"] = obj_type or type(self).__name__
        return obj_dict

    @classmethod
    def prepare_import_data(cls, data):
        # The API sends the type column as notification_type, and the model
        # name as type.
        notification_type = ""
        if "notification_type" in data:
            notification_type = data.get("notification_type", "")
            del data["notification_type"]
        data["type"] = notification_type
        return data
