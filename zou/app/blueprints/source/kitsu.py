from flask import current_app, request
from flask.views import MethodView
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError, StatementError

from zou.app.exceptions import (
    CommentNotFoundException,
    PlaylistNotFoundException,
    TaskNotFoundException,
    WrongParameterException,
)
from zou.app.models.attachment_file import AttachmentFile
from zou.app.models.build_job import BuildJob
from zou.app.models.comment import Comment
from zou.app.models.entity import Entity, EntityLink
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.models.milestone import Milestone
from zou.app.models.news import News
from zou.app.models.notification import Notification
from zou.app.models.playlist import Playlist
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import Project
from zou.app.models.schedule_item import ScheduleItem
from zou.app.models.subscription import Subscription
from zou.app.models.task import Task
from zou.app.models.time_spent import TimeSpent
from zou.app.services import (
    comments_service,
    entities_service,
    entity_types_service,
    index_service,
    playlists_service,
    schedule_service,
    tasks_service,
)
from zou.app.utils import cache, events, fields, permissions
from zou.app.utils.dbhelpers import build_db_error_message
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


def _project_id_from_task(entry):
    task_id = entry.get("task_id")
    try:
        return str(tasks_service.get_task_raw(task_id).project_id)
    except TaskNotFoundException:
        return None


def _project_id_from_playlist(entry):
    playlist_id = entry.get("playlist_id")
    try:
        return str(playlists_service.get_playlist_raw(playlist_id).project_id)
    except PlaylistNotFoundException:
        return None


def _project_id_from_attachment(entry):
    comment_id = entry.get("comment_id")
    try:
        comment = comments_service.get_comment_raw(comment_id)
        return _project_id_from_task({"task_id": comment.object_id})
    except CommentNotFoundException:
        return None


class BaseImportKitsuResource(MethodView):
    def __init__(self, model):
        MethodView.__init__(self)
        self.model = model

    @jwt_required()
    @swag_from(SPECS["BaseImportKitsuResource_post"])
    def post(self):
        """
        Import kitsu resource
        """
        permissions.check_admin_permissions()
        kitsu_entries = request.json
        if not isinstance(kitsu_entries, list):
            raise WrongParameterException("A list of entities is expected.")

        # Bulk imports (sync-push) send ?silent=true to emit no event for each
        # row. Each emit writes an api_event row and starts a Redis PUBLISH. On
        # the import of a full project, this makes thousands of writes.
        # Connected UIs do not get the live updates, but the target instance
        # stays responsive.
        silent = request.args.get("silent", "").lower() in ("1", "true", "yes")

        imported = []
        try:
            for entry in kitsu_entries:
                imported.append((entry, *self.import_entry(entry)))
        finally:
            # The models write without the services, so nothing removes the
            # memoized rows. Do it before the events, which make the clients
            # read the rows again.
            cache.clear()
            if not silent:
                for entry, _, is_updated in imported:
                    self.emit_event("update" if is_updated else "new", entry)
        instances = [instance for _, instance, _ in imported]
        self.post_processing(instances)
        return fields.serialize_models(instances)

    def import_entry(self, entry):
        """
        Check and store one entry. Return the instance, and True if it was
        updated or False if it was created. If the entry is wrong, raise
        WrongParameterException.
        """
        try:
            self.check_entry(entry)
            return self.model.create_from_import(entry)
        except IntegrityError as exc:
            raise WrongParameterException(build_db_error_message(exc))
        except (KeyError, StatementError) as exc:
            # No ID, an unknown key or a malformed UUID.
            current_app.logger.warning(str(exc), exc_info=1)
            message = (
                f"missing or unknown key {exc}"
                if isinstance(exc, KeyError)
                else build_db_error_message(exc)
            )
            raise WrongParameterException(
                f"Entry {entry.get('id')}: {message}"
            )
        except TypeError as exc:
            # A relation that is not a list of IDs, or another value of a bad
            # type. The log keeps the error, in case Zou is the cause.
            current_app.logger.warning(str(exc), exc_info=1)
            raise WrongParameterException(str(exc))

    def post_processing(self, instances):
        pass

    def check_entry(self, entry):
        pass

    def emit_event(self, event_type, entry):
        pass


class ImportKitsuCommentsResource(BaseImportKitsuResource):
    def __init__(self):
        BaseImportKitsuResource.__init__(self, Comment)

    @jwt_required()
    @swag_from(SPECS["ImportKitsuCommentsResource_post"])
    def post(self):
        """
        Import kitsu comments
        """
        return super().post()

    def emit_event(self, event_type, entry):
        task = tasks_service.get_task(str(entry["object_id"]))
        # As stored: an imported update may leave the flags out.
        comment = comments_service.get_comment_raw(entry["id"]).serialize()
        events.emit(
            f"comment:{event_type}",
            {
                "comment_id": entry["id"],
                "task_id": task["id"],
                "person_id": comment["person_id"],
                "for_client": comment["for_client"],
                "is_draft": comment["is_draft"],
            },
            project_id=task["project_id"],
        )


class ImportKitsuEntitiesResource(BaseImportKitsuResource):
    def __init__(self):
        BaseImportKitsuResource.__init__(self, Entity)

    def post_processing(self, instances):
        index_service.index_entities([entity.id for entity in instances])

    @jwt_required()
    @swag_from(SPECS["ImportKitsuEntitiesResource_post"])
    def post(self):
        """
        Import kitsu entities
        """
        return super().post()

    def emit_event(self, event_type, entry):
        project_id = entry["project_id"]
        name = entity_types_service.get_base_entity_type_name(entry)
        events.emit(
            f"{name.lower()}:{event_type}",
            {f"{name}_id": entry["id"]},
            project_id=project_id,
        )


class ImportKitsuProjectsResource(BaseImportKitsuResource):
    def __init__(self):
        BaseImportKitsuResource.__init__(self, Project)

    @jwt_required()
    @swag_from(SPECS["ImportKitsuProjectsResource_post"])
    def post(self):
        """
        Import kitsu projects
        """
        return super().post()

    def emit_event(self, event_type, entry):
        events.emit(f"project:{event_type}", project_id=entry["id"])


class ImportKitsuTasksResource(BaseImportKitsuResource):
    def __init__(self):
        BaseImportKitsuResource.__init__(self, Task)

    @jwt_required()
    @swag_from(SPECS["ImportKitsuTasksResource_post"])
    def post(self):
        """
        Import kitsu tasks
        """
        return super().post()

    def emit_event(self, event_type, entry):
        events.emit(f"task:{event_type}", project_id=entry["project_id"])


class ImportKitsuEntityLinksResource(BaseImportKitsuResource):
    def __init__(self):
        BaseImportKitsuResource.__init__(self, EntityLink)

    @jwt_required()
    @swag_from(SPECS["ImportKitsuEntityLinksResource_post"])
    def post(self):
        """
        Import kitsu entity links
        """
        return super().post()

    def emit_event(self, event_type, entry):
        entity = entities_service.get_entity(entry["entity_in_id"])
        project_id = entity["project_id"]
        events.emit(f"entity-link:{event_type}", project_id=project_id)


class _ProjectScopedImportResource(BaseImportKitsuResource):
    """
    Import resource for the entries that have a ``project_id`` directly.

    It is admin-only: it inherits BaseImportKitsuResource.post.

    """

    event_name = ""
    id_field = ""

    @jwt_required()
    @swag_from(SPECS["BaseImportKitsuResource_post"])
    def post(self):
        return super().post()

    def emit_event(self, event_type, entry):
        events.emit(
            f"{self.event_name}:{event_type}",
            {self.id_field: entry["id"]},
            project_id=entry["project_id"],
        )


class _TaskScopedImportResource(BaseImportKitsuResource):
    """
    Import resource for the entries that get their project through ``task_id``.

    It is admin-only: it inherits BaseImportKitsuResource.post.

    """

    event_name = ""
    id_field = ""

    @jwt_required()
    @swag_from(SPECS["BaseImportKitsuResource_post"])
    def post(self):
        return super().post()

    def emit_event(self, event_type, entry):
        events.emit(
            f"{self.event_name}:{event_type}",
            {self.id_field: entry["id"]},
            project_id=_project_id_from_task(entry),
        )


class ImportKitsuPreviewFilesResource(_TaskScopedImportResource):
    event_name = "preview-file"
    id_field = "preview_file_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, PreviewFile)

    @jwt_required()
    @swag_from(SPECS["BaseImportKitsuResource_post"])
    def post(self):
        # Flag each imported entry as binary-not-available. Thus the downstream
        # services (thumbnail regen, frame extraction) do not touch the local
        # filesystem. The push transfers only metadata.
        entries = request.json
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                data = entry.get("data") or {}
                data["imported_only"] = True
                entry["data"] = data
        return super().post()


class ImportKitsuTimeSpentsResource(_TaskScopedImportResource):
    event_name = "time-spent"
    id_field = "time_spent_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, TimeSpent)


class ImportKitsuSubscriptionsResource(_TaskScopedImportResource):
    event_name = "subscription"
    id_field = "subscription_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, Subscription)


class ImportKitsuNotificationsResource(_TaskScopedImportResource):
    event_name = "notification"
    id_field = "notification_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, Notification)


class ImportKitsuNewsResource(_TaskScopedImportResource):
    event_name = "news"
    id_field = "news_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, News)


class ImportKitsuPlaylistsResource(_ProjectScopedImportResource):
    event_name = "playlist"
    id_field = "playlist_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, Playlist)

    def emit_event(self, event_type, entry):
        # As stored: an imported update may leave the client flag out.
        playlists_service.emit_playlist_event(
            f"{self.event_name}:{event_type}",
            playlists_service.get_playlist(entry["id"]),
        )


class ImportKitsuMetadataDescriptorsResource(_ProjectScopedImportResource):
    event_name = "metadata-descriptor"
    id_field = "metadata_descriptor_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, MetadataDescriptor)


class ImportKitsuScheduleItemsResource(_ProjectScopedImportResource):
    event_name = "schedule-item"
    id_field = "schedule_item_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, ScheduleItem)


class ImportKitsuMilestonesResource(_ProjectScopedImportResource):
    event_name = "milestone"
    id_field = "milestone_id"

    def __init__(self):
        BaseImportKitsuResource.__init__(self, Milestone)

    def check_entry(self, entry):
        schedule_service.check_milestone_fields(entry)


class ImportKitsuBuildJobsResource(BaseImportKitsuResource):
    """
    It is admin-only by inheritance.
    """

    def __init__(self):
        BaseImportKitsuResource.__init__(self, BuildJob)

    @jwt_required()
    @swag_from(SPECS["BaseImportKitsuResource_post"])
    def post(self):
        return super().post()

    def emit_event(self, event_type, entry):
        events.emit(
            f"build-job:{event_type}",
            {"build_job_id": entry["id"]},
            project_id=_project_id_from_playlist(entry),
        )


class ImportKitsuAttachmentFilesResource(BaseImportKitsuResource):
    """
    It is admin-only by inheritance.
    """

    def __init__(self):
        BaseImportKitsuResource.__init__(self, AttachmentFile)

    @jwt_required()
    @swag_from(SPECS["BaseImportKitsuResource_post"])
    def post(self):
        return super().post()

    def emit_event(self, event_type, entry):
        events.emit(
            f"attachment-file:{event_type}",
            {"attachment_file_id": entry["id"]},
            project_id=_project_id_from_attachment(entry),
        )
