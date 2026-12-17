from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy_utils import ChoiceType, UUIDType

from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.serializer import SerializerMixin
from zou.app.utils import fields

STATUSES = [
    ("processing", "Processing"),
    ("ready", "Ready"),
    ("broken", "Broken"),
    ("missing", "Missing"),
]

VALIDATION_STATUSES = [
    ("validated", "Validated"),
    ("rejected", "Rejected"),
    ("neutral", "Neutral"),
]


class PreviewFile(db.Model, BaseMixin, SerializerMixin):
    """
    This model describes a file for review. It is not a publication and not a
    working file.
    """

    name = db.Column(db.String(250))
    original_name = db.Column(db.String(250))
    revision = db.Column(db.Integer(), default=1)
    position = db.Column(db.Integer(), default=1)
    extension = db.Column(db.String(6))
    description = db.Column(db.Text())
    path = db.Column(db.String(400))
    source = db.Column(db.String(40))
    file_size = db.Column(db.BigInteger(), default=0)
    status = db.Column(
        ChoiceType(STATUSES), default="processing", nullable=False
    )
    validation_status = db.Column(
        ChoiceType(VALIDATION_STATUSES), default="neutral", nullable=False
    )
    annotations = db.Column(JSONB)
    width = db.Column(db.Integer(), default=0)
    height = db.Column(db.Integer(), default=0)
    duration = db.Column(db.Float, default=0)
    data = db.Column(JSONB)

    # The token cost to make this preview file, if an AI pipeline made it.
    # Nullable: only set when it applies.
    token_in = db.Column(db.Integer(), nullable=True)
    token_out = db.Column(db.Integer(), nullable=True)

    task_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("task.id"), index=True
    )
    person_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("person.id"), index=True
    )
    source_file_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("output_file.id"), index=True
    )

    __table_args__ = (
        db.UniqueConstraint("name", "task_id", "revision", name="preview_uc"),
        db.Index("ix_preview_file_created_at_id", "created_at", "id"),
        db.Index(
            "ix_preview_file_not_ready",
            "created_at",
            postgresql_where=db.text(
                "status IN ('broken', 'missing', 'processing')"
            ),
        ),
    )

    shotgun_id = db.Column(db.Integer, unique=True)

    url = db.Column(db.String(600))  # deprecated
    uploaded_movie_url = db.Column(db.String(600))  # deprecated
    uploaded_movie_name = db.Column(db.String(150))  # deprecated

    def __repr__(self):
        return f"<PreviewFile {self.id}>"

    @classmethod
    def prepare_import_data(cls, data):
        data = super().prepare_import_data(data)
        data.pop("comments", None)
        # Older Zou instances still send the dropped is_movie column.
        data.pop("is_movie", None)
        if "status" not in data or data["status"] is None:
            data["status"] = "ready"
        return data

    def present(self):
        return fields.serialize_dict(
            {
                "id": self.id,
                "name": self.name,
                "original_name": self.original_name,
                "extension": self.extension,
                "revision": self.revision,
                "position": self.position,
                "file_size": self.file_size,
                "status": self.status,
                "validation_status": self.validation_status,
                "task_id": self.task_id,
                "person_id": self.person_id,
                "created_at": self.created_at,
                "token_in": self.token_in,
                "token_out": self.token_out,
            }
        )

    def present_minimal(self):
        return fields.serialize_dict(
            {
                "id": self.id,
                "name": self.name,
                "extension": self.extension,
                "revision": self.revision,
                "position": self.position,
                "status": self.status,
            }
        )
