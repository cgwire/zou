"""
Pull synchronization from another Kitsu instance through gazu.

The service logs in to a remote instance and copies its data to the local
instance, model by model. It can also replay the events of the last minutes
(see fetch_events / cursor_event_id) or listen to the event stream of the
source. It does not push local changes back. The exception is
push_project_data, which sends one local project to a target instance. The file
synchronization is in sync_files_service.
"""

import datetime
import logging
import logging.handlers
import os
import time

import click
import gazu
import requests
import sqlalchemy

from zou.app.models.attachment_file import AttachmentFile
from zou.app.models.build_job import BuildJob
from zou.app.models.closure import Closure
from zou.app.models.comment import Comment
from zou.app.models.custom_action import CustomAction
from zou.app.models.day_off import DayOff
from zou.app.models.department import Department
from zou.app.models.entity import Entity, EntityLink
from zou.app.models.entity_type import EntityType
from zou.app.models.event import ApiEvent
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.models.milestone import Milestone
from zou.app.models.news import News
from zou.app.models.notification import Notification
from zou.app.models.organisation import Organisation
from zou.app.models.person import Person
from zou.app.models.playlist import Playlist
from zou.app.models.preview_background_file import PreviewBackgroundFile
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import Project
from zou.app.models.project_status import ProjectStatus
from zou.app.models.schedule_item import ScheduleItem
from zou.app.models.schedule_segment import ScheduleSegment
from zou.app.models.search_filter import SearchFilter
from zou.app.models.search_filter_group import SearchFilterGroup
from zou.app.models.status_automation import StatusAutomation
from zou.app.models.studio import Studio
from zou.app.models.subscription import Subscription
from zou.app.models.task import Task
from zou.app.models.task_status import TaskStatus
from zou.app.models.task_type import TaskType
from zou.app.models.time_spent import TimeSpent
from zou.app.services import (
    closures_service,
    deletion_service,
    entity_types_service,
    index_service,
    projects_service,
    tasks_service,
)
from zou.app.utils import date_helpers, events

# The root logger, so the log file of the sync daemon also gets the logs
# of sync_files_service. The command line sets its handler and its level.
logger = logging.getLogger()

# Seconds between two tries of the event listener.
LISTENER_RETRY_DELAY = 5


event_name_model_map = {
    "attachment-file": AttachmentFile,
    "asset": Entity,
    "asset-type": EntityType,
    "build-job": BuildJob,
    "closure": Closure,
    "custom-action": CustomAction,
    "comment": Comment,
    "concept": Entity,
    "department": Department,
    "day-off": DayOff,
    "edit": Entity,
    "entity": Entity,
    "entity-link": EntityLink,
    "entity-type": EntityType,
    "episode": Entity,
    "event": ApiEvent,
    "organisation": Organisation,
    "metadata-descriptor": MetadataDescriptor,
    "milestone": Milestone,
    "news": News,
    "notification": Notification,
    "person": Person,
    "playlist": Playlist,
    "preview-background-file": PreviewBackgroundFile,
    "preview-file": PreviewFile,
    "project": Project,
    "project-status": ProjectStatus,
    "sequence": Entity,
    "shot": Entity,
    "schedule-item": ScheduleItem,
    "schedule-segment": ScheduleSegment,
    "subscription": Subscription,
    "search-filter": SearchFilter,
    "search-filter-group": SearchFilterGroup,
    "status-automation": StatusAutomation,
    "studio": Studio,
    "task": Task,
    "task-status": TaskStatus,
    "task-type": TaskType,
    "time-spent": TimeSpent,
}

event_name_model_path_map = {
    "attachment-file": "attachment-files",
    "asset": "assets",
    "asset-type": "entity-types",
    "build-job": "build-jobs",
    "closure": "closures",
    "comment": "comments",
    "concept": "concepts",
    "custom-action": "custom-actions",
    "day-off": "day-offs",
    "department": "departments",
    "edit": "edits",
    "entity": "entities",
    "entity-link": "entity-links",
    "entity-type": "entity-types",
    "episode": "episodes",
    "event": "events",
    "metadata-descriptor": "metadata-descriptors",
    "milestone": "milestones",
    "news": "news",
    "notification": "notifications",
    "organisation": "organisations",
    "person": "persons",
    "playlist": "playlists",
    "preview-background-file": "preview-background-files",
    "preview-file": "preview-files",
    "project": "projects",
    "project-status": "project-status",
    "sequence": "sequences",
    "shot": "shots",
    "schedule-item": "schedule-items",
    "schedule-segment": "schedule-segments",
    "search-filter": "search-filters",
    "search-filter-group": "search-filter-groups",
    "subscription": "subscriptions",
    "status-automation": "status-automations",
    "studio": "studios",
    "task": "tasks",
    "task-status": "task-status",
    "task-type": "task-types",
    "time-spent": "time-spents",
}

project_events = [
    "episode",
    "sequence",
    "asset",
    "shot",
    "edit",
    "task",
    "preview-file",
    "time-spent",
    "playlist",
    "build-job",
    "comment",
    "concept",
    "attachment-file",
    "metadata-descriptor",
    "schedule-item",
    "schedule-segment",
    "subscription",
    "notification",
    "entity-link",
    "news",
    "milestone",
]

main_events = [
    "studio",
    "closure",
    "department",
    "task-type",
    "task-status",
    "status-automation",
    "custom-action",
    "organisation",
    "project-status",
    "asset-type",
    "person",
    "preview-background-file",
    "project",
]

# A source released before these data has no route for them
optional_main_events = ["closure"]


special_events = [
    "preview-file:set-main",
    "shot:casting-update",
    "task:unassign",
    "task:assign",
]


def check_sync_account():
    """
    If the sync account is not an admin on the source instance, log a warning.
    The log routes show only the productions of the caller. Thus a non-admin
    account does not see the events without a project, or the productions where
    it is not a member. This function never raises: a sync of one production
    with a manager account is correct. Return True if the account is an admin.
    Return False if not, or if its role is not readable.
    """
    try:
        user = gazu.client.get_current_user()
    except Exception:
        logger.warning(
            "Could not read the role of the sync account on the source "
            "instance."
        )
        return False

    if user.get("role") != "admin":
        logger.warning(
            f"The sync account ({user.get('email')}) is not an admin on the "
            "source instance: the event log is scoped to its productions. "
            "Events carrying no project (organisation and person thumbnails, "
            "settings) and events of productions it does not belong to will "
            "be missing from the sync."
        )
        return False
    return True


def init(source, login, password, multithreaded=False, number_workers=30):
    """
    Set the parameters of the client that gets the data from the source. Log in
    to the source and warn if the account is not an admin there.
    """
    if multithreaded:
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=number_workers,
            pool_maxsize=number_workers * 2,
            max_retries=3,
        )
        gazu.raw.default_client.session.mount(
            source,
            adapter,
        )

    gazu.set_host(source)
    gazu.log_in(login, password)
    check_sync_account()


def get_source_project(project_name):
    """
    Return the production with the given name on the source instance. If the
    source does not know it, raise a ClickException. The CLI prints this
    exception without a traceback.
    """
    project = gazu.project.get_project_by_name(project_name)
    if project is None:
        raise click.ClickException(
            f"Project {project_name} not found on the source instance."
        )
    return project


def init_events_listener(source, event_source, login, password, logs_dir=None):
    """
    Set the parameters of the client that listens to the events of the source
    and log in to it. If logs_dir is given, add a file log. Return the event
    client.
    """
    gazu.set_event_host(event_source)
    gazu.set_host(source)
    gazu.log_in(login, password)
    if logs_dir is not None:
        set_logger(logs_dir)
    check_sync_account()

    return gazu.events.init()


def set_logger(logs_dir):
    """
    Configure the logger to write the results to a file in the given folder.
    """
    file_name = os.path.join(logs_dir, "zou_sync_changes.log")
    file_handler = logging.handlers.TimedRotatingFileHandler(
        file_name, when="D"
    )

    file_handler.setFormatter(
        logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    )
    logger.addHandler(file_handler)


def run_listeners(event_client):
    """
    Run the event listener. The listener runs the callbacks added before for
    each event that it receives. If an error occurs, log it, wait a moment and
    start the listener again.
    """
    while True:
        try:
            gazu.events.run_client(event_client)
            return
        except Exception:
            logger.error("An error occured.", exc_info=1)
            time.sleep(LISTENER_RETRY_DELAY)


def run_main_data_sync(project=None):
    """
    Get and import all the cross-project data from the source instance. If a
    project name is given, import only that project from the projects list.
    The optional data that the source does not have are skipped.
    """
    for event in main_events:
        path = event_name_model_path_map[event]
        model = event_name_model_map[event]
        try:
            sync_entries(path, model, project=project)
        except gazu.exception.RouteNotFoundException:
            if event not in optional_main_events:
                raise
            logger.warning(f"The source has no {path}: skipped.")


def run_project_data_sync(project=None):
    """
    Get and import the data of the open projects (or of the project with the
    given name) from the source instance. Then get and import the entity
    thumbnails.
    """
    if project:
        projects = [get_source_project(project)]
    else:
        projects = gazu.project.all_open_projects()
    for project in projects:
        logger.info(f"Syncing {project['name']}...")
        for event in project_events:
            logger.info(f"Syncing {event}s...")
            path = event_name_model_path_map[event]
            model = event_name_model_map[event]
            sync_project_entries(project, path, model)
        sync_entity_thumbnails(project, "assets")
        sync_entity_thumbnails(project, "shots")
        sync_entity_thumbnails(project, "edits")
        sync_entity_thumbnails(project, "concepts")
        logger.info(f"Sync of {project['name']} complete.")


def run_other_sync(project=None, with_events=False):
    """
    Get and import the search filters and the search filter groups from the
    source instance. If no project is given, also import the day-offs. If
    with_events is set, also import the events.
    """
    sync_entries("search-filter-groups", SearchFilterGroup, project=project)
    sync_entries("search-filters", SearchFilter, project=project)
    # On the source, day-offs are not scoped by project. Get them only for
    # a sync of the full instance. If not, a sync of one project imports
    # the day-offs of all the other projects.
    if project is None:
        sync_entries("day-offs", DayOff, project=project)
    if with_events:
        sync_entries("events", ApiEvent, project=project)


def push_project_data(
    target,
    login,
    password,
    project_name,
    batch_size=200,
    throttle=0.0,
    silent=True,
):
    """
    Push the data of one project to a target zou instance through the
    /import/kitsu/* routes. The reference data (persons, departments, task
    types and statuses, asset types, studios) must already exist on the target
    with the same UUIDs. If not, the batches fail on a foreign-key violation.
    If a batch fails, the function logs it and continues the push. Return the
    number of failed rows. If the project does not exist locally, raise a
    ClickException. The CLI prints this exception without a traceback.

    ``throttle`` is a pause (in seconds) between each batch POST. Use it to
    decrease the load on the target instance. If the default rate causes
    timeouts or fills the request workers, set it to 0.5 or 1.0.

    If ``silent`` is True (default), add ``?silent=true`` to each POST. Then
    the target does not call ``events.emit`` for each row: it writes no
    api_event row and sends no Redis broadcast for each imported entry. A bulk
    migration does not need a live event storm in the connected UIs.
    """
    gazu.set_host(target)
    gazu.log_in(login, password)

    project = Project.get_by(name=project_name)
    if project is None:
        raise click.ClickException(
            f"Project {project_name} not found locally."
        )
    project_id = str(project.id)
    logger.info(f"Pushing {project.name} ({project_id}) to {target}...")

    failed = _push_project(project, silent=silent)

    failed += _push_query(
        "/import/kitsu/metadata-descriptors",
        MetadataDescriptor.query.filter_by(project_id=project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
        relations=True,
    )
    failed += _push_query(
        "/import/kitsu/milestones",
        Milestone.query.filter_by(project_id=project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )

    # Hierarchy order, so that each parent_id FK resolves on arrival.
    for label, entity_type_filter in (
        ("Episode", _build_type_filter("Episode")),
        ("Sequence", _build_type_filter("Sequence")),
        # An asset has the type of its kind (Character, Prop...).
        ("Asset", entity_types_service.build_asset_type_filter()),
        ("Shot", _build_type_filter("Shot")),
        ("Scene", _build_type_filter("Scene")),
        ("Edit", _build_type_filter("Edit")),
        ("ConceptFolder", _build_type_filter("ConceptFolder")),
        ("Concept", _build_type_filter("Concept")),
    ):
        failed += _push_query(
            "/import/kitsu/entities",
            Entity.query.filter(
                Entity.project_id == project_id, entity_type_filter
            ),
            batch_size=batch_size,
            throttle=throttle,
            silent=silent,
            # The entities that a concept is linked to.
            relations=label == "Concept",
            label=f"/import/kitsu/entities ({label})",
        )

    failed += _push_query(
        "/import/kitsu/schedule-items",
        ScheduleItem.query.filter_by(project_id=project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )
    failed += _push_query(
        "/import/kitsu/entity-links",
        EntityLink.query.join(
            Entity, EntityLink.entity_in_id == Entity.id
        ).filter(Entity.project_id == project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )

    failed += _push_query(
        "/import/kitsu/tasks",
        Task.query.filter_by(project_id=project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
        relations=True,
    )
    failed += _push_query(
        "/import/kitsu/subscriptions",
        Subscription.query.join(Task).filter(Task.project_id == project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )
    failed += _push_query(
        "/import/kitsu/time-spents",
        TimeSpent.query.join(Task).filter(Task.project_id == project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )

    failed += _push_query(
        "/import/kitsu/preview-files",
        PreviewFile.query.join(Task).filter(Task.project_id == project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
        # source_file_id points to OutputFile.id, and sync-push does not
        # send OutputFile (see the "NOT SYNCED" rows of verify). Remove
        # the field, so that the FK does not make the batch fail on the
        # target.
        strip_fields=["source_file_id"],
    )
    # A comment points to its previews.
    failed += _push_query(
        "/import/kitsu/comments",
        Comment.query.join(Task, Comment.object_id == Task.id).filter(
            Task.project_id == project_id
        ),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
        relations=True,
    )

    failed += _push_query(
        "/import/kitsu/attachment-files",
        AttachmentFile.query.join(Comment)
        .join(Task, Comment.object_id == Task.id)
        .filter(Task.project_id == project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )
    failed += _push_query(
        "/import/kitsu/news",
        News.query.join(Task).filter(Task.project_id == project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )

    failed += _push_query(
        "/import/kitsu/playlists",
        Playlist.query.filter_by(project_id=project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
        relations=True,
    )
    # A notification points to a comment or to a playlist.
    failed += _push_query(
        "/import/kitsu/notifications",
        Notification.query.join(Task).filter(Task.project_id == project_id),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )
    failed += _push_query(
        "/import/kitsu/build-jobs",
        BuildJob.query.join(Playlist).filter(
            Playlist.project_id == project_id
        ),
        batch_size=batch_size,
        throttle=throttle,
        silent=silent,
    )

    logger.info(f"Push of {project.name} complete.")
    return failed


def _build_type_filter(name):
    """
    Return a query filter that keeps the entities whose type has this name.
    """
    return Entity.entity_type_id.in_(
        sqlalchemy.select(EntityType.id).where(EntityType.name == name)
    )


def _push_query(
    path,
    query,
    batch_size=200,
    relations=False,
    label=None,
    strip_fields=None,
    throttle=0.0,
    silent=True,
):
    """
    Get the rows of a query page by page (offset+limit) and POST one batch at a
    time. If a batch fails, log it and count it, but do not raise. Return the
    number of failed rows. The function does not load the full table into
    memory before the first POST. This is important on large tables (comments,
    preview-files), mostly when ``relations=True`` adds joined lookups for
    each row.

    The function uses offset+limit, not ``yield_per``, because some models have
    eager loaders on their collections (joinedload/subqueryload), and
    ``yield_per`` refuses to work with them.
    """
    display = label or path
    post_path = f"{path}?silent=true" if silent else path
    total_expected = query.count()
    if total_expected == 0:
        logger.info(f"  {display}: nothing to push")
        return 0

    logger.info(f"  {display}: pushing {total_expected} rows...")

    # Offset pages without ORDER BY can overlap: rows sent twice or never.
    query = query.order_by(query.column_descriptions[0]["entity"].id)
    offset = 0
    total = 0
    failed = 0

    while True:
        instances = query.offset(offset).limit(batch_size).all()
        if not instances:
            break
        items = []
        for instance in instances:
            item = instance.serialize(relations=relations)
            if strip_fields:
                for field in strip_fields:
                    item.pop(field, None)
            items.append(item)
        try:
            gazu.client.post(post_path, items)
        except Exception:
            logger.error(
                f"  {display}: batch at offset {offset} failed", exc_info=1
            )
            failed += len(items)
        total += len(items)
        percent = 100.0 * total / total_expected
        suffix = f" [{failed} failed]" if failed else ""
        logger.info(
            f"  {display}: {total}/{total_expected} ({percent:.1f}%){suffix}"
        )
        offset += batch_size
        if throttle > 0 and total < total_expected:
            time.sleep(throttle)

    if failed:
        logger.warning(
            f"  {display}: pushed {total - failed}/{total} rows "
            f"({failed} failed)"
        )
    else:
        logger.info(f"  {display}: pushed {total} rows")
    return failed


def _push_project(project, silent=True):
    """
    POST the project itself to the target instance. Return the number of
    failed rows.
    """
    path = "/import/kitsu/projects"
    post_path = f"{path}?silent=true" if silent else path
    data = project.serialize(relations=True)
    extra_data = projects_service.get_project_with_extra_data(project)
    workflows = {
        "asset_type_workflows": extra_data["asset_type_workflows"],
        "task_type_links": {
            task_type_id: link
            for task_type_id, link in extra_data["task_type_links"].items()
            if link["task_status_ids"]
        },
    }
    # A target older than these fields refuses them: send only the ones that
    # hold something.
    data.update({field: value for field, value in workflows.items() if value})
    try:
        gazu.client.post(post_path, [data])
    except Exception:
        logger.error(f"  {path}: failed", exc_info=1)
        return 1
    logger.info(f"  {path}: pushed")
    return 0


def add_time_window(path, minutes):
    """
    Add before/after query parameters that cover the last given minutes.
    """
    now = date_helpers.get_utc_now_datetime()
    min_before = now - datetime.timedelta(minutes=minutes)
    after = min_before.strftime("%Y-%m-%dT%H:%M:%S")
    path += f'&before={now.strftime("%Y-%m-%dT%H:%M:%S")}'
    path += f"&after={after}"
    return path


def fetch_events(path, limit, paginate):
    """
    Get the events from the source instance, newest first. If paginate is set,
    follow the cursor until the events cover the full time window. Thus a burst
    bigger than the page size does not drop events silently.
    """
    events = []
    cursor = None
    while True:
        page_path = path
        if cursor is not None:
            page_path += f"&cursor_event_id={cursor}"
        page = gazu.client.fetch_all(page_path)
        events += page
        if not paginate or len(page) < limit:
            break
        cursor = page[-1]["id"]
    return events


def run_last_events_sync(minutes=0, limit=300):
    """
    Get the last events from the source instance and import their related data
    and actions.
    """
    path = f"events/last?limit={limit}"
    if minutes > 0:
        path = add_time_window(path, minutes)
    events = fetch_events(path, limit, paginate=minutes > 0)
    events.reverse()
    for event in events:
        event_name = event["name"].split(":")[0]
        if event_name in event_name_model_map:
            try:
                sync_event(event)
            except Exception:
                logger.exception(
                    f"Failed to sync event {event['id']} ({event['name']})"
                )


def clear_memoized_list(model):
    """
    Drop the memoized list of the model, if it has one, so that the next
    reads get the imported rows.
    """
    if model is Closure:
        closures_service.clear_closure_cache()


def index_imported_entities(model, entries):
    """
    Add the imported assets and shots to the search index. The other models
    are not in this index.
    """
    if model is Entity:
        index_service.index_entities([entry["id"] for entry in entries])


def sync_event(event):
    """
    Use the information of an event to get the related data and apply it.
    """
    event_name = event["name"]
    [event_name, action] = event_name.split(":")

    model = event_name_model_map[event_name]
    path = event_name_model_path_map[event_name]

    if event_name == "metadata-descriptor":  # Backward compatibility
        if "metadata_descriptor_id" not in event["data"]:
            event_name = "descriptor"
    instance_id = event["data"][f"{event_name.replace('-', '_')}_id"]

    if action in ["update", "new"]:
        instance = gazu.client.fetch_one(path, instance_id)
        model.create_from_import(instance)
        index_imported_entities(model, [instance])
    elif action in ["delete"]:
        model.delete_from_import(instance_id)
    clear_memoized_list(model)


def sync_entries(model_name, model, project=None):
    """
    Get the cross-project data from the source instance, page by page, and
    import it locally. If a project name is given, import only the projects and
    the search filters of that project.
    """
    instances = []

    page = 1
    init = True
    results = {"nb_pages": 2}
    params = {
        "relations": "true",
    }
    if model_name == "persons":
        params["with_pass_hash"] = "true"
    if project is not None and model_name in [
        "projects",
        "search-filters",
        "search-filter-groups",
    ]:
        # Add the ID to the parameters, do not replace them: the team and
        # the task types of a production are serialized only if the
        # request asks for the relations.
        project = get_source_project(project)
        if model_name == "projects":
            params["id"] = project["id"]
        else:
            params["project_id"] = project["id"]
    while init or results["nb_pages"] >= page:
        params["page"] = page
        results = gazu.client.fetch_all(model_name, params=params)
        if model_name == "task-status" and results["data"]:
            results["data"] = [
                r for r in results["data"] if not r["for_concept"]
            ]
        instances += results["data"]
        page += 1
        init = False
        model.create_from_import_list(results["data"])
    clear_memoized_list(model)

    logger.info(f"{len(instances)} {model_name} synced.")


def sync_project_entries(project, model_name, model):
    """
    Get the entries of one model for the given project from the source instance
    and import them locally.
    """
    instances = []
    page = 1
    init = True
    results = {"nb_pages": 2}
    result_length = 1
    if model_name not in [
        "tasks",
        "comments",
        "news",
        "notifications",
        "playlists",
        "preview-files",
    ]:  # There is not much data, so get all of it in one request.
        path = f"projects/{project['id']}/{model_name}"
        results = gazu.client.fetch_all(path)
        instances += results
        model.create_from_import_list(instances)
        index_imported_entities(model, instances)

    elif model_name == "news":
        while init or result_length > 0:
            path = f'projects/{project["id"]}/{model_name}?page={page}'
            results = gazu.client.fetch_all(path)["data"]
            instances += results
            model.create_from_import_list(results)
            result_length = len(results)
            page += 1
            init = False

    else:  # There is a lot of data, so use paginated requests.
        while init or results["nb_pages"] >= page:
            path = f'projects/{project["id"]}/{model_name}?page={page}'
            if model_name == "playlists":
                path = f'projects/{project["id"]}/playlists/all?page={page}'
            results = gazu.client.fetch_all(path)
            instances += results["data"]
            model.create_from_import_list(results["data"])
            page += 1
            init = False
    logger.info(f"    {len(instances)} {model_name} synced.")


def sync_entity_thumbnails(project, model_name):
    """
    Import the project entities again to set their thumbnail IDs (links to
    preview files). Call this function after the import of all the preview
    files and entities.
    """
    results = gazu.client.fetch_all(f"projects/{project['id']}/{model_name}")
    total = 0
    for result in results:
        if result.get("preview_file_id") is not None:
            entity = Entity.get(result["id"])
            if entity is None:
                continue
            try:
                entity.update(
                    {
                        "preview_file_id": result["preview_file_id"],
                        "updated_at": result["updated_at"],
                    }
                )
                total += 1
            except sqlalchemy.exc.IntegrityError:
                logger.error("An error occured", exc_info=1)
    logger.info(f"    {total} {model_name} thumbnails synced.")


def add_main_sync_listeners(event_client):
    """
    Add the listeners that manage the CRUD events of the general data.
    """
    for event in main_events:
        path = event_name_model_path_map[event]
        model = event_name_model_map[event]
        add_sync_listeners(event_client, path, event, model)


def add_project_sync_listeners(event_client):
    """
    Add the listeners that manage the CRUD events of the project data.
    """
    for event in project_events:
        path = event_name_model_path_map[event]
        model = event_name_model_map[event]
        add_sync_listeners(event_client, path, event, model)


def add_special_sync_listeners(event_client):
    """
    Add the listeners that forward all the non-CRUD events to the local event
    broadcaster.
    """
    for event in special_events:
        gazu.events.add_listener(event_client, event, forward_event(event))


def add_sync_listeners(event_client, model_name, event_name, model):
    """
    Add the create, update and delete event listeners for the given model name
    to the given event client.
    """
    gazu.events.add_listener(
        event_client,
        f"{event_name}:new",
        create_entry(model_name, event_name, model, "new"),
    )
    gazu.events.add_listener(
        event_client,
        f"{event_name}:update",
        create_entry(model_name, event_name, model, "update"),
    )
    gazu.events.add_listener(
        event_client,
        f"{event_name}:delete",
        delete_entry(model_name, event_name, model),
    )


def create_entry(model_name, event_name, model, event_type):
    """
    Make a function that creates a model for each related creation event. For
    an update event, the function updates the model related to the event. It
    gets the data through the HTTP client, then forwards the event to the local
    broadcaster. It ignores the events flagged as sync. Use it to make
    callbacks for the event listener.
    """

    def create(data):
        if data.get("sync", False):
            return
        model_id_field_name = event_name.replace("-", "_") + "_id"
        model_id = data[model_id_field_name]
        try:
            instance = gazu.client.fetch_one(model_name, model_id)
            model.create_from_import(instance)
            index_imported_entities(model, [instance])
            clear_memoized_list(model)
            forward_base_event(event_name, event_type, data)
            if event_type == "new":
                logger.info(f"Creation: {event_name} {model_id}")
            else:
                logger.info(f"Update: {event_name} {model_id}")
        except gazu.exception.RouteNotFoundException as e:
            logger.error(f"Route not found: {e}")
            logger.error(f"Fail {event_name} created/updated {model_id}")

    return create


def delete_entry(model_name, event_name, model):
    """
    Make a function that deletes a model for each related deletion event, then
    forwards the event to the local broadcaster. For a comment, the function
    uses the deletion service and resets the data of its task. It ignores the
    events flagged as sync. Use it to make callbacks for the event listener.
    """

    def delete(data):
        if data.get("sync", False):
            return
        model_id = data[event_name.replace("-", "_") + "_id"]
        if event_name == "comment":
            comment = deletion_service.remove_comment(model_id)
            tasks_service.reset_task_data(comment["object_id"])
        else:
            model.delete_all_by(id=model_id)
            if event_name == "asset":
                index_service.remove_asset_index(model_id)
            elif event_name == "shot":
                index_service.remove_shot_index(model_id)
            clear_memoized_list(model)
        forward_base_event(event_name, "delete", data)
        logger.info(f"Deletion: {model_name} {model_id}")

    return delete


def forward_local_event(event_name, data):
    """
    Forward an event of the source instance to the local broadcaster. The
    events that this instance emitted come back with a flag, and this function
    drops them. If not, the two instances answer each other in a loop.
    """
    if data.get("sync", False):
        return
    data["sync"] = True
    logger.info(f"Forward event: {event_name}")
    project_id = data.get("project_id", None)
    events.emit(event_name, data, persist=False, project_id=project_id)


def forward_event(event_name):
    """
    Make a function that takes data as argument and forwards it to the local
    event broadcaster as the given event name. Use it to make callbacks for the
    event listener. If the name is already known, call forward_local_event
    directly: this function only binds the name and forwards nothing by itself.
    """
    return lambda data: forward_local_event(event_name, data)


def forward_base_event(event_name, event_type, data):
    """
    Forward the given event to the event queue of the current instance. Flag
    the data as sync (this changes the dict of the caller) and store the event
    in the database.
    """
    full_event_name = f"{event_name}:{event_type}"
    data["sync"] = True
    logger.info(f"Forward event: {full_event_name}")
    project_id = data.get("project_id", None)
    events.emit(full_event_name, data, project_id=project_id)
