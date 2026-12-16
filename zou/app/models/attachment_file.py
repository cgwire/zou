from sqlalchemy_utils import UUIDType

from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.serializer import SerializerMixin
from zou.app.utils import fields


class AttachmentFile(db.Model, BaseMixin, SerializerMixin):
    """
    An attachment file is a file attached to a comment, a comment reply or a
    chat message.
    """

    name = db.Column(db.String(250))
    size = db.Column(db.BigInteger(), default=1)
    extension = db.Column(db.String(6))
    mimetype = db.Column(db.String(255))
    comment_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("comment.id"),
        index=True,
        nullable=True,
    )
    reply_id = db.Column(
        UUIDType(binary=False),
        nullable=True,
    )
    chat_message_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("chat_message.id"),
        index=True,
        nullable=True,
    )

    def __repr__(self):
        return f"<AttachmentFile {self.id}>"

    def present(self):
        return fields.serialize_dict(
            {
                "id": self.id,
                "name": self.name,
                "extension": self.extension,
                "size": self.size,
                "reply_id": self.reply_id,
            }
        )

    @classmethod
    def create_from_import(cls, data):
        data.pop("type", None)
        data.pop("comment", None)
        data.pop("chat_message", None)
        previous_data = cls.get(data["id"])
        if previous_data is None:
            return cls.create(**data), False
        else:
            previous_data.update(data)
            return previous_data, True
