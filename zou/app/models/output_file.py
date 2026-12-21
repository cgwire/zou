from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship
from sqlalchemy_utils import ChoiceType, UUIDType

from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.preview_file import VALIDATION_STATUSES
from zou.app.models.serializer import SerializerMixin

QUALITIES = [
    ("low", "Low"),
    ("mid", "Mid"),
    ("high", "High"),
]


class OutputFile(db.Model, BaseMixin, SerializerMixin):
    """
    An output file is a file made from the scene of a CG artist. It is the
    result of a publication. It links to a working file, an entity and a task
    type.
    """

    shotgun_id = db.Column(db.Integer())

    name = db.Column(db.String(250), nullable=False)
    canceled = db.Column(db.Boolean(), default=False, nullable=False)
    size = db.Column(db.BigInteger())
    checksum = db.Column(db.String(32))
    description = db.Column(db.Text())
    comment = db.Column(db.Text())
    extension = db.Column(db.String(10))
    revision = db.Column(db.Integer(), nullable=False)
    representation = db.Column(db.String(20), index=True)
    nb_elements = db.Column(db.Integer(), default=1)
    source = db.Column(db.String(40))
    path = db.Column(db.String(400))
    data = db.Column(JSONB)
    # The date of the last upload of the content. If the file store has no
    # content for this file, the value is None.
    uploaded_at = db.Column(db.DateTime())
    quality = db.Column(ChoiceType(QUALITIES), nullable=True)
    validation_status = db.Column(
        ChoiceType(VALIDATION_STATUSES), default="neutral", nullable=False
    )

    file_status_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("file_status.id"),
        nullable=False,
        index=True,
    )
    entity_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("entity.id"), index=True
    )
    asset_instance_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("asset_instance.id"), index=True
    )
    output_type_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("output_type.id"), index=True
    )
    task_type_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("task_type.id"), index=True
    )
    person_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("person.id"), index=True
    )
    source_file_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("working_file.id"), index=True
    )
    source_file = relationship("WorkingFile", back_populates="outputs")
    temporal_entity_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity.id"),
        default=None,
        nullable=True,
        index=True,
    )

    __table_args__ = (
        db.UniqueConstraint(
            "name",
            "entity_id",
            "asset_instance_id",
            "output_type_id",
            "task_type_id",
            "temporal_entity_id",
            "representation",
            "revision",
            name="output_file_uc",
        ),
    )

    def __repr__(self):
        return f"<OutputFile {self.id}>"
