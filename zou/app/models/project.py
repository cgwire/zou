import logging

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy_utils import ChoiceType, UUIDType

from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.person import DEFAULT_BOARD_ROLES, ROLE_TYPES
from zou.app.models.preview_background_file import PreviewBackgroundFile
from zou.app.models.production_schedule_version import (
    ProductionScheduleVersion,
)
from zou.app.models.serializer import SerializerMixin

logger = logging.getLogger(__name__)

PROJECT_STYLES = [
    ("2d", "2D Animation"),
    ("2dpaper", "2D Animation (Paper)"),
    ("3d", "3D Animation"),
    ("2d3d", "2D/3D Animation"),
    ("ar", "Augmented Reality"),
    ("vfx", "VFX"),
    ("stop-motion", "Stop Motion"),
    ("motion-design", "Motion Design"),
    ("archviz", "Archviz"),
    ("commercial", "Commercial"),
    ("catalog", "Catalog"),
    ("immersive", "Immersive Experience"),
    ("nft", "NFT Collection"),
    ("video-game", "Video Game"),
    ("vr", "Virtual Reality"),
]


class ProjectPersonLink(db.Model):
    __tablename__ = "project_person_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id"),
        primary_key=True,
        index=True,
    )
    person_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("person.id"),
        primary_key=True,
        index=True,
    )
    shotgun_id = db.Column(db.Integer)
    # If NULL, the person inherits their global Person.role.
    role = db.Column(ChoiceType(ROLE_TYPES), nullable=True)


class ProjectTaskTypeLink(db.Model, BaseMixin, SerializerMixin):
    __tablename__ = "project_task_type_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id"),
        primary_key=True,
        index=True,
    )
    task_type_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("task_type.id"),
        primary_key=True,
        index=True,
    )
    priority = db.Column(db.Integer, default=None)
    # The bitrates to encode movies, in Mbit/s. If null, use the value of the
    # project.
    hd_bitrate_compression = db.Column(db.Integer, nullable=True)
    ld_bitrate_compression = db.Column(db.Integer, nullable=True)
    is_client_visible = db.Column(db.Boolean(), default=True)

    __table_args__ = (
        db.UniqueConstraint(
            "project_id", "task_type_id", name="project_tasktype_uc"
        ),
    )


class ProjectTaskTypeSoftwareLink(db.Model, BaseMixin, SerializerMixin):
    """
    Software that the artists of a project use for a task type.
    """

    __tablename__ = "project_task_type_software_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    task_type_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("task_type.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    software_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("software.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )

    __table_args__ = (
        db.UniqueConstraint(
            "project_id",
            "task_type_id",
            "software_id",
            name="project_task_type_software_uc",
        ),
    )


class ProjectTaskStatusLink(db.Model, BaseMixin, SerializerMixin):
    __tablename__ = "project_task_status_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id"),
        primary_key=True,
        index=True,
    )
    task_status_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("task_status.id"),
        primary_key=True,
        index=True,
    )
    priority = db.Column(db.Integer, default=None)
    roles_for_board = db.Column(
        db.ARRAY(ChoiceType(ROLE_TYPES)),
        default=DEFAULT_BOARD_ROLES,
    )
    # If null, use the studio value, TaskStatus.is_client_allowed.
    is_client_allowed = db.Column(db.Boolean(), nullable=True, default=None)

    __table_args__ = (
        db.UniqueConstraint(
            "project_id", "task_status_id", name="project_taskstatus_uc"
        ),
    )


class ProjectAssetTypeLink(db.Model):
    __tablename__ = "project_asset_type_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id"),
        primary_key=True,
        index=True,
    )
    asset_type_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity_type.id"),
        primary_key=True,
        index=True,
    )


class ProjectAssetTypeTaskTypeLink(db.Model):
    """
    The workflow of an asset type, specific to a project. If no rows exist for
    the pair of a project and an asset type, the studio workflow applies.
    """

    __tablename__ = "project_asset_type_task_type_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    asset_type_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("entity_type.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    task_type_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("task_type.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class ProjectTaskTypeTaskStatusLink(db.Model):
    """
    The task statuses available for a task type, specific to a project. If no
    rows exist for the pair of a project and a task type, all the task
    statuses of the project are available.
    """

    __tablename__ = "project_task_type_task_status_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    task_type_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("task_type.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    task_status_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("task_status.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class ProjectStatusAutomationLink(db.Model):
    __tablename__ = "project_status_automation_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id"),
        primary_key=True,
        index=True,
    )
    status_automation_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("status_automation.id"),
        primary_key=True,
        index=True,
    )


class ProjectPreviewBackgroundFileLink(db.Model):
    __tablename__ = "project_preview_background_file_link"
    project_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("project.id"),
        primary_key=True,
        index=True,
    )
    preview_background_file_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("preview_background_file.id"),
        primary_key=True,
        index=True,
    )


class Project(db.Model, BaseMixin, SerializerMixin):
    """
    This model describes a production that the studio works on.
    """

    name = db.Column(db.String(80), nullable=False, unique=True, index=True)
    code = db.Column(db.String(80))
    description = db.Column(db.Text())
    shotgun_id = db.Column(db.Integer)
    file_tree = db.Column(JSONB)
    data = db.Column(JSONB)
    has_avatar = db.Column(db.Boolean(), default=False)
    fps = db.Column(db.String(10), default="25")
    ratio = db.Column(db.String(10), default="16:9")
    resolution = db.Column(db.String(12), default="1920x1080")
    production_type = db.Column(db.String(20), default="short")
    production_style = db.Column(
        ChoiceType(PROJECT_STYLES), default="2d3d", nullable=False
    )
    start_date = db.Column(db.Date())
    end_date = db.Column(db.Date())
    man_days = db.Column(db.Integer)
    nb_episodes = db.Column(db.Integer, default=0)
    episode_span = db.Column(db.Integer, default=0)
    max_retakes = db.Column(db.Integer, default=0)
    is_clients_isolated = db.Column(db.Boolean(), default=False)
    is_client_stats_visible = db.Column(db.Boolean(), default=True)
    is_client_task_list_visible = db.Column(db.Boolean(), default=True)
    is_client_task_panel_visible = db.Column(db.Boolean(), default=True)
    is_client_playlist_version_change_allowed = db.Column(
        db.Boolean(), default=False
    )
    is_preview_download_allowed = db.Column(db.Boolean(), default=False)
    is_set_preview_automated = db.Column(db.Boolean(), default=False)
    homepage = db.Column(db.String(80), default="assets")
    is_publish_default_for_artists = db.Column(db.Boolean(), default=False)
    is_bot_collaboration_enabled = db.Column(db.Boolean(), default=False)
    is_single_preview_per_revision = db.Column(db.Boolean(), default=False)
    is_frame_in_numbering = db.Column(db.Boolean(), default=False)
    revision_padding = db.Column(db.Integer, default=0, nullable=False)
    # The bitrates to encode movies, in Mbit/s. If null, use the value of the
    # config.
    hd_bitrate_compression = db.Column(db.Integer, nullable=True)
    ld_bitrate_compression = db.Column(db.Integer, nullable=True)

    project_status_id = db.Column(
        UUIDType(binary=False), db.ForeignKey("project_status.id"), index=True
    )

    default_preview_background_file_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey("preview_background_file.id"),
        default=None,
        index=True,
    )

    from_schedule_version_id = db.Column(
        UUIDType(binary=False),
        db.ForeignKey(
            "production_schedule_version.id",
            name="project_from_schedule_version_id_fkey",
            use_alter=True,
            ondelete="SET NULL",
        ),
        index=True,
        nullable=True,
    )

    team = db.relationship("Person", secondary=ProjectPersonLink.__table__)
    asset_types = db.relationship(
        "EntityType", secondary=ProjectAssetTypeLink.__table__
    )
    task_statuses = db.relationship(
        "TaskStatus", secondary=ProjectTaskStatusLink.__table__
    )
    task_types = db.relationship(
        "TaskType", secondary=ProjectTaskTypeLink.__table__
    )
    status_automations = db.relationship(
        "StatusAutomation",
        secondary=ProjectStatusAutomationLink.__table__,
        order_by="StatusAutomation.created_at, StatusAutomation.id",
    )
    preview_background_files = db.relationship(
        "PreviewBackgroundFile",
        secondary=ProjectPreviewBackgroundFileLink.__table__,
    )

    def set_team(self, person_ids):
        for person_id in person_ids:
            link = ProjectPersonLink.query.filter_by(
                project_id=self.id, person_id=person_id
            ).first()
            if link is None:
                link = ProjectPersonLink(
                    project_id=self.id, person_id=person_id
                )
                db.session.add(link)
        db.session.commit()

    def set_task_types(self, task_type_ids):
        return self.set_links(
            task_type_ids, ProjectTaskTypeLink, "project_id", "task_type_id"
        )

    def set_task_statuses(self, task_status_ids):
        return self.set_links(
            task_status_ids,
            ProjectTaskStatusLink,
            "project_id",
            "task_status_id",
        )

    def set_asset_types(self, asset_type_ids):
        return self.set_links(
            asset_type_ids, ProjectAssetTypeLink, "project_id", "asset_type_id"
        )

    def set_status_automations(self, status_automation_ids):
        return self.set_links(
            status_automation_ids,
            ProjectStatusAutomationLink,
            "project_id",
            "status_automation_id",
        )

    def set_preview_background_files(self, preview_background_files_ids):
        return self.set_links(
            preview_background_files_ids,
            ProjectPreviewBackgroundFileLink,
            "project_id",
            "preview_background_file_id",
        )

    def set_asset_type_workflows(self, workflows):
        """
        Replace the asset type workflows of the project with the given ones:
        a dict of task type IDs by asset type ID.
        """
        ProjectAssetTypeTaskTypeLink.query.filter_by(
            project_id=self.id
        ).delete()
        db.session.add_all(
            ProjectAssetTypeTaskTypeLink(
                project_id=self.id,
                asset_type_id=asset_type_id,
                task_type_id=task_type_id,
            )
            for asset_type_id, task_type_ids in workflows.items()
            for task_type_id in task_type_ids
        )
        self.commit()

    def set_task_type_task_statuses(self, task_type_links):
        """
        Replace the task statuses available for each task type of the project
        with the given ones: the task type links of the project route.
        """
        ProjectTaskTypeTaskStatusLink.query.filter_by(
            project_id=self.id
        ).delete()
        db.session.add_all(
            ProjectTaskTypeTaskStatusLink(
                project_id=self.id,
                task_type_id=task_type_id,
                task_status_id=task_status_id,
            )
            for task_type_id, link in task_type_links.items()
            for task_status_id in link.get("task_status_ids", [])
        )
        self.commit()

    @classmethod
    def create_from_import(cls, data):
        is_update = False
        previous_project = cls.get(data["id"])
        workflows = data.pop("asset_type_workflows", None)
        task_type_links = data.pop("task_type_links", None)
        # The project route adds fields that are not columns, such as the
        # descriptors: the constructor refuses them.
        data = {
            field: value
            for field, value in data.items()
            if field != "type" and hasattr(cls, field)
        }
        person_ids = data.pop("team", None)
        task_type_ids = data.pop("task_types", None)
        task_status_ids = data.pop("task_statuses", None)
        asset_type_ids = data.pop("asset_types", None)
        status_automation_ids = data.pop("status_automations", None)
        preview_background_files_ids = data.pop(
            "preview_background_files", None
        )
        # The sync never sends the schedule versions, and sync-push does not
        # send the backgrounds: without its row, the foreign key refuses the
        # whole project.
        for field, model in (
            ("default_preview_background_file_id", PreviewBackgroundFile),
            ("from_schedule_version_id", ProductionScheduleVersion),
        ):
            if data.get(field) is not None and model.get(data[field]) is None:
                logger.warning(
                    f"Project {data['id']}: {field} {data[field]} is unknown "
                    "here, skipped."
                )
                del data[field]
        if preview_background_files_ids is not None:
            preview_background_files_ids = [
                file_id
                for file_id in preview_background_files_ids
                if PreviewBackgroundFile.get(file_id) is not None
            ]

        if previous_project is None:
            previous_project = cls.create(**data)
            previous_project.save()
        else:
            is_update = True
            previous_project.update(data)
            previous_project.save()

        if person_ids is not None:
            previous_project.set_team(person_ids)

        if task_type_ids is not None:
            previous_project.set_task_types(task_type_ids)

        if task_status_ids is not None:
            previous_project.set_task_statuses(task_status_ids)

        if asset_type_ids is not None:
            previous_project.set_asset_types(asset_type_ids)

        if status_automation_ids is not None:
            previous_project.set_status_automations(status_automation_ids)

        if preview_background_files_ids is not None:
            previous_project.set_preview_background_files(
                preview_background_files_ids
            )

        if workflows is not None:
            previous_project.set_asset_type_workflows(workflows)

        if task_type_links is not None:
            previous_project.set_task_type_task_statuses(task_type_links)

        return previous_project, is_update
