"""
The Entity model is polymorphic. Assets, shots, sequences, episodes, scenes,
edits and concepts are all rows in the entity table. The entity_type_id column
tells them apart: there is no table for each type. The parent_id column sets
the parent (for example shot -> sequence -> episode). The source_id column sets
the "main" episode of an asset. EntityLink models the many-to-many casting
relations between entities.

There is no ORM subclass for each type. Thus questions such as "is this a
shot?" are in the services (shots_service, entities_service...), not in this
model. The services compare entity_type_id with the cached type IDs.
"""

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy_utils import ChoiceType, UUIDType

from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.serializer import SerializerMixin

ENTITY_STATUSES = [
    ("standby", "Stand By"),
    ("running", "Running"),
    ("complete", "Complete"),
    ("canceled", "Canceled"),
]


class AssetInstanceLink(db.Model):
    __tablename__ = "asset_instance_link"
    entity_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("entity.id"), primary_key=True
    )
    asset_instance_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("asset_instance.id"),
        primary_key=True,
        index=True,
    )


class EntityLink(db.Model, BaseMixin, SerializerMixin):
    __tablename__ = "entity_link"
    entity_in_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity.id"),
        primary_key=True,
        index=True,
    )
    entity_out_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity.id"),
        primary_key=True,
        index=True,
    )
    data = db.Column(JSONB)
    nb_occurences = db.Column(db.Integer, default=1)
    label = db.Column(db.String(80), default="")

    __table_args__ = (
        db.UniqueConstraint(
            "entity_in_id",
            "entity_out_id",
            name="entity_link_uc",
        ),
    )

    @classmethod
    def create_from_import(cls, data):
        del data["type"]
        if "project_name" in data:
            del data["project_name"]
        entity_link = cls.get_by(
            entity_in_id=data["entity_in_id"],
            entity_out_id=data["entity_out_id"],
        )
        if entity_link is None:
            return cls.create(**data), False
        else:
            entity_link.update(data)
            return entity_link, True


class EntityConceptLink(db.Model, BaseMixin, SerializerMixin):
    __tablename__ = "entity_concept_link"
    entity_in_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity.id"),
        primary_key=True,
    )
    entity_out_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity.id"),
        primary_key=True,
        index=True,
    )


class Entity(db.Model, BaseMixin, SerializerMixin):
    """
    The base model for assets, shots, sequences, episodes, scenes, edits and
    concepts. Their meanings are different, but they have the same behaviour
    with tasks and files.
    """

    id = BaseMixin.id
    name = db.Column(db.String(160), nullable=False)
    code = db.Column(db.String(160))  # The sanitized version of the name
    description = db.Column(db.Text())
    shotgun_id = db.Column(db.Integer)
    canceled = db.Column(db.Boolean, default=False)

    nb_frames = db.Column(db.Integer)  # Only for shots
    nb_entities_out = db.Column(db.Integer, default=0)
    is_casting_standby = db.Column(db.Boolean, default=False)

    is_shared = db.Column(db.Boolean, default=False, nullable=False)

    status = db.Column(
        ChoiceType(ENTITY_STATUSES),
        default="running",
        nullable=False,
        index=True,
    )

    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id"),
        nullable=False,
        index=True,
    )
    entity_type_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity_type.id"),
        nullable=False,
        index=True,
    )

    parent_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("entity.id"), index=True
    )  # sequence or episode

    source_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity.id"),
        index=True,
        nullable=True,
    )  # The main episode of an asset, or the source scene of a shot.

    preview_file_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("preview_file.id", name="fk_main_preview"),
        index=True,
    )
    data = db.Column(JSONB)

    ready_for = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("task_type.id", name="fk_ready_for"),
        index=True,
    )

    created_by = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("person.id"),
        nullable=True,
        index=True,
    )

    entities_out = db.relationship(
        "Entity",
        secondary=EntityLink.__table__,
        primaryjoin=(id == EntityLink.entity_in_id),
        secondaryjoin=(id == EntityLink.entity_out_id),
        backref="entities_in",
    )

    entity_concept_links = db.relationship(
        "Entity",
        secondary=EntityConceptLink.__table__,
        primaryjoin=(id == EntityConceptLink.entity_in_id),
        secondaryjoin=(id == EntityConceptLink.entity_out_id),
        lazy="joined",
    )

    instance_casting = db.relationship(
        "AssetInstance", secondary=AssetInstanceLink.__table__, backref="shots"
    )

    __table_args__ = (
        db.UniqueConstraint(
            "name",
            "project_id",
            "entity_type_id",
            "parent_id",
            name="entity_uc",
        ),
        db.Index("ix_entity_created_at_id", "created_at", "id"),
        db.Index(
            "ix_entity_project_type_status",
            "project_id",
            "entity_type_id",
            "status",
        ),
        db.Index(
            "ix_entity_entity_type_parent", "entity_type_id", "parent_id"
        ),
        db.Index(
            "ix_entity_entity_type_project", "entity_type_id", "project_id"
        ),
    )

    def set_entities_out(self, entity_ids):
        self.entities_out = []
        for entity_id in entity_ids:
            entity = Entity.get(entity_id)
            if entity is not None:
                self.entities_out.append(entity)
        self.save()

    @classmethod
    def create_from_import(cls, data):
        is_update = False
        previous_entity = cls.get(data["id"])
        data, entity_ids = cls.sanitize_import_data(data)

        if previous_entity is None:
            previous_entity = cls.create(**data)
            previous_entity.save()
        else:
            is_update = True
            previous_entity.update(data)
            previous_entity.save()

        if entity_ids is not None:
            previous_entity.set_entities_out(entity_ids)

        return previous_entity, is_update

    @classmethod
    def sanitize_import_data(cls, data):
        from zou.app.models.entity_type import EntityType
        from zou.app.models.preview_file import PreviewFile

        entity_ids = None
        model_type = data.get("type", "Shot")

        if "entities_out" in data:
            entity_ids = data["entities_out"]
            del data["entities_out"]

        if "asset_type_id" in data:
            data["entity_type_id"] = data["asset_type_id"]
            del data["asset_type_id"]
            del data["asset_type_name"]

        if "sequence_id" in data:
            data["parent_id"] = data["sequence_id"]
            del data["sequence_id"]

        if (
            "preview_file_id" in data
            and data["preview_file_id"] is not None
            and len(data["preview_file_id"]) > 0
        ):
            preview_file = PreviewFile.get(data["preview_file_id"])
            if preview_file is None:
                del data["preview_file_id"]
        elif "preview_file_id" in data:
            del data["preview_file_id"]

        if "frame_in" in data:
            data["data"]["frame_in"] = data["frame_in"]
            del data["frame_in"]

        if "frame_out" in data:
            data["data"]["frame_out"] = data["frame_out"]
            del data["frame_out"]

        if "fps" in data:
            data["data"]["fps"] = data["fps"]
            del data["fps"]

        for field in [
            "entities_in",
            "episode_id",
            "episode_name",
            "project_name",
            "sequence_name",
            "tasks",
            "type",
        ]:
            if field in data:
                del data[field]

        if model_type in ["Shot", "Sequence", "Episode", "Edit"]:
            entity_type = EntityType.get_by(name=model_type)
            data["entity_type_id"] = entity_type.id

        return data, entity_ids

    def serialize(self, obj_type=None, relations=False, milliseconds=False):
        serialized_instance = super(Entity, self).serialize(
            obj_type=obj_type,
            relations=relations,
            milliseconds=milliseconds,
        )
        if obj_type == "Concept" and not relations:
            serialized_instance["entity_concept_links"] = [
                str(entity_concept_link.id)
                for entity_concept_link in self.entity_concept_links
            ]
        return serialized_instance


class EntityVersion(db.Model, BaseMixin, SerializerMixin):
    name = db.Column(db.String(160), nullable=False)
    data = db.Column(JSONB)
    entity_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("entity.id"), index=True
    )
    person_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("person.id"), index=True
    )
