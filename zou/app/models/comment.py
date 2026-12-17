from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import validates
from sqlalchemy_utils import UUIDType

from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.serializer import SerializerMixin


class CommentPreviewLink(db.Model):
    comment = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("comment.id"),
        primary_key=True,
        index=True,
    )
    preview_file = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("preview_file.id"),
        primary_key=True,
        index=True,
    )


mentions_table = db.Table(
    "comment_mentions",
    db.Column(
        "comment",
        UUIDType(binary=False),
        db.ForeignKey("comment.id"),
        primary_key=True,
    ),
    db.Column(
        "person",
        UUIDType(binary=False),
        db.ForeignKey("person.id"),
        primary_key=True,
        index=True,
    ),
)


department_mentions_table = db.Table(
    "comment_department_mentions",
    db.Column(
        "comment",
        UUIDType(binary=False),
        db.ForeignKey("comment.id"),
        primary_key=True,
    ),
    db.Column(
        "department",
        UUIDType(binary=False),
        db.ForeignKey("department.id"),
        primary_key=True,
        index=True,
    ),
)


acknowledgements_table = db.Table(
    "comment_acknoledgments",
    db.Column(
        "comment",
        UUIDType(binary=False),
        db.ForeignKey("comment.id"),
        primary_key=True,
    ),
    db.Column(
        "person",
        UUIDType(binary=False),
        db.ForeignKey("person.id"),
        primary_key=True,
        index=True,
    ),
)


class Comment(db.Model, BaseMixin, SerializerMixin):
    """
    A comment can be on any object, but comments are mainly on tasks. A comment
    on a task links to a task status and can link to preview files. The status
    tells that the comment changes the task status. The preview file tells that
    the comment is about this preview, in the context of the task.
    """

    shotgun_id = db.Column(db.Integer)

    object_id = db.Column(UUIDType(binary=False), nullable=False, index=True)
    object_type = db.Column(db.String(80), nullable=False, index=True)
    text = db.Column(db.Text())
    data = db.Column(JSONB)
    replies = db.Column(JSONB, default=[])
    checklist = db.Column(JSONB, default=[])
    pinned = db.Column(db.Boolean)
    for_client = db.Column(db.Boolean(), default=False)
    is_draft = db.Column(db.Boolean(), default=False)
    links = db.Column(db.ARRAY(db.String()))

    task_status_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("task_status.id"), index=True
    )
    person_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("person.id"),
        nullable=False,
        index=True,
    )
    editor_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("person.id"),
        default=None,
        index=True,
    )
    preview_file_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("preview_file.id"), index=True
    )
    previews = db.relationship(
        "PreviewFile",
        secondary=CommentPreviewLink.__table__,
        backref="comments",
    )
    mentions = db.relationship("Person", secondary=mentions_table)
    department_mentions = db.relationship(
        "Department", secondary=department_mentions_table
    )
    acknowledgements = db.relationship(
        "Person", secondary=acknowledgements_table
    )
    attachment_files = db.relationship("AttachmentFile", backref="comment")

    __table_args__ = (
        db.Index("ix_comment_created_at_id", "created_at", "id"),
    )

    # For these relationships, get the IDs directly from the join tables, and
    # do not load the full active records.
    _join_table_map = {
        "mentions": (mentions_table, "person"),
        "department_mentions": (department_mentions_table, "department"),
        "acknowledgements": (acknowledgements_table, "person"),
    }

    def serialize(
        self,
        obj_type=None,
        relations=False,
        milliseconds=False,
        ignored_attrs=(),
    ):
        obj_dict = super().serialize(
            obj_type=obj_type,
            relations=relations,
            milliseconds=milliseconds,
            ignored_attrs=(
                list(ignored_attrs)
                + list(self._join_table_map.keys())
                + ["attachment_files"]
                if relations
                else ignored_attrs
            ),
        )
        if relations:
            for attr, (table, col) in self._join_table_map.items():
                if attr not in ignored_attrs:
                    rows = (
                        db.session.query(table.c[col])
                        .filter(table.c.comment == self.id)
                        .all()
                    )
                    obj_dict[attr] = [str(row[0]) for row in rows]
            if "attachment_files" not in ignored_attrs:
                from zou.app.models.attachment_file import AttachmentFile

                rows = (
                    db.session.query(AttachmentFile.id)
                    .filter(AttachmentFile.comment_id == self.id)
                    .all()
                )
                obj_dict["attachment_files"] = [str(row[0]) for row in rows]
        return obj_dict

    def __repr__(self):
        return f"<Comment of {self.object_id}>"

    @validates("checklist")
    def validate_checklist(self, key, value):
        """
        Store a missing checklist as an empty list, because every reader
        expects a list. An update, an import or a sync can send a null
        checklist.
        """
        return [] if value is None else value

    def set_preview_files(self, preview_file_ids):
        from zou.app.models.preview_file import PreviewFile

        self.replace_linked_instances(
            "previews", PreviewFile, preview_file_ids
        )

    def set_mentions(self, person_ids):
        from zou.app.models.person import Person

        self.replace_linked_instances("mentions", Person, person_ids)

    def set_department_mentions(self, department_ids):
        from zou.app.models.department import Department

        self.replace_linked_instances(
            "department_mentions", Department, department_ids
        )

    def set_acknowledgements(self, person_ids):
        from zou.app.models.person import Person

        self.replace_linked_instances("acknowledgements", Person, person_ids)

    def set_attachment_files(self, attachment_file_ids):
        from zou.app.models.attachment_file import AttachmentFile

        self.replace_linked_instances(
            "attachment_files", AttachmentFile, attachment_file_ids
        )

    def replace_linked_instances(self, field_name, model, model_ids):
        """
        Replace the instances linked through the relationship
        `field_name` with the instances of `model` that match `model_ids`.
        Skip the ids that match no instance.
        """
        setattr(self, field_name, [])
        for model_id in model_ids:
            instance = model.get(model_id)
            if instance is not None:
                getattr(self, field_name).append(instance)
        self.save()

    @classmethod
    def create_from_import(cls, data):
        is_update = False
        previous_comment = cls.get(data["id"])
        data.pop("type", None)
        preview_file_ids = data.pop("previews", None)
        mention_ids = data.pop("mentions", None)
        department_mention_ids = data.pop("department_mentions", None)
        acknowledgement_ids = data.pop("acknowledgements", None)
        attachment_file_ids = data.pop("attachment_files", None)

        if previous_comment is None:
            previous_comment = cls.create(**data)
            previous_comment.save()
        else:
            is_update = True
            previous_comment.update(data)
            previous_comment.save()

        if preview_file_ids is not None:
            previous_comment.set_preview_files(preview_file_ids)

        if mention_ids is not None:
            previous_comment.set_mentions(mention_ids)

        if department_mention_ids is not None:
            previous_comment.set_department_mentions(department_mention_ids)

        if acknowledgement_ids is not None:
            previous_comment.set_acknowledgements(acknowledgement_ids)

        if attachment_file_ids is not None:
            previous_comment.set_attachment_files(attachment_file_ids)

        return previous_comment, is_update
