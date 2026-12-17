"""
Business logic for tasks:
- creation
- assignation
- status changes
- previews
- the reset of derived data.
The "todos" and "open tasks" views are in todos_service.

get_task() returns a dict and is memoized. Each mutation must invalidate
its entry (clear_task_cache). Else, clients continue to read old data.
"""

import collections
import dataclasses
from typing import Optional

from sqlalchemy import and_, any_, case, cast, or_
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased, selectinload
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.sql import func

from zou.app import db
from zou.app.exceptions import (
    EntityNotFoundException,
    EpisodeNotFoundException,
    PersonNotFoundException,
    PreviewFileNotFoundException,
    RevisionAlreadyExistsException,
    TaskNotFoundException,
    WrongParameterException,
)
from zou.app.models.comment import (
    Comment,
)
from zou.app.models.entity import Entity
from zou.app.models.entity_type import EntityType
from zou.app.models.person import Person
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import (
    Project,
    ProjectPersonLink,
    ProjectTaskTypeLink,
)
from zou.app.models.task import Task, TaskPersonLink
from zou.app.models.task_status import TaskStatus
from zou.app.models.task_type import TaskType
from zou.app.models.time_spent import TimeSpent
from zou.app.services import (
    assets_service,
    base_service,
    concepts_service,
    departments_service,
    edits_service,
    entities_service,
    entity_types_service,
    files_service,
    persons_service,
    projects_service,
    shots_service,
    subscriptions_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils import (
    cache,
    date_helpers,
    events,
    fields,
)


def clear_task_cache(task_id=None):
    """
    Remove all the memoized dicts of the given task, or of all the tasks.
    """
    if task_id is None:
        cache.cache.delete_memoized(_get_task_cached)
        return
    cache.cache.delete_memoized(_get_task_cached, str(task_id), False)
    cache.cache.delete_memoized(_get_task_cached, str(task_id), True)


def get_department_from_task(task_id):
    """
    Return the department of the given task as a dict.
    """
    task = get_task_raw(task_id)
    return departments_service.get_department_from_task_type(task.task_type_id)


def filter_tasks_by_projects(
    query, projects_filter, vendor_project_ids, client_project_ids
):
    """
    Return the given task query limited by the given project filter. On the
    given vendor projects, keep only the tasks assigned to the current user.
    On the given client projects, remove the tasks of the concepts and the
    tasks whose type is hidden from the clients.
    """
    query = query.join(Project).filter(projects_filter)
    if client_project_ids:
        # An alias, because the episode filter also joins Entity.
        Concept = aliased(Entity)
        concept_ids = db.session.query(Concept.id).filter(
            Concept.entity_type_id.in_(
                entity_types_service.get_concept_item_type_ids()
            )
        )
        query = query.filter(
            or_(
                Task.project_id.not_in(client_project_ids),
                and_(
                    Task.entity_id.not_in(concept_ids),
                    entities_service.build_client_visible_task_filter(),
                ),
            )
        )
    if vendor_project_ids:
        query = query.filter(
            or_(
                Task.project_id.not_in(vendor_project_ids),
                persons_service.build_assignee_filter(),
            )
        )
    return query


def filter_tasks_by_episode(query, episode_id):
    """
    Return the given task query limited to the tasks of the entities whose
    sequence belongs to the given episode.
    """
    Sequence = aliased(Entity)
    return (
        query.join(Entity, Task.entity_id == Entity.id)
        .join(Sequence, Entity.parent_id == Sequence.id)
        .filter(Sequence.parent_id == episode_id)
    )


def get_task_raw(task_id):
    """
    Return the task that has the given ID as an active record.
    """
    return base_service.get_instance(Task, task_id, TaskNotFoundException)


@cache.memoize_function(120)
def _get_task_cached(task_id, relations):
    return get_task_raw(task_id).serialize(relations=relations)


def get_task(task_id, relations=False):
    """
    Return the task that has the given ID as a dict.

    Change the ID to a string before it goes to the cache. Else, a UUID and
    its string form make two entries, and clear_task_cache invalidates only
    the string entry.
    """
    return _get_task_cached(str(task_id), bool(relations))


def get_task_by_shotgun_id(shotgun_id):
    """
    Return the task that has the given shotgun ID as a dict.
    """
    task = Task.get_by(shotgun_id=shotgun_id)
    if task is None:
        raise TaskNotFoundException
    return task.serialize()


def get_tasks_for_shot(shot_id, relations=False):
    """
    Return all tasks of the given shot.
    """
    shot = shots_service.get_shot(shot_id)
    return get_task_dicts_for_entity(shot["id"], relations=relations)


def get_tasks_for_scene(scene_id):
    """
    Return all tasks of the given scene.
    """
    scene = shots_service.get_scene(scene_id)
    return get_task_dicts_for_entity(scene["id"])


def get_tasks_for_sequence(sequence_id, relations=False):
    """
    Return all tasks of the given sequence.
    """
    sequence = shots_service.get_sequence(sequence_id)
    return get_task_dicts_for_entity(sequence["id"], relations=relations)


def get_tasks_for_asset(asset_id, relations=False):
    """
    Return all tasks of the given asset.
    """
    asset = assets_service.get_asset_raw(asset_id)
    return get_task_dicts_for_entity(asset.id, relations=relations)


def get_tasks_for_episode(episode_id, relations=False):
    """
    Return all tasks of the given episode.
    """
    episode = shots_service.get_episode_raw(episode_id)
    return get_task_dicts_for_entity(episode.id, relations=relations)


def get_tasks_for_edit(edit_id, relations=False):
    """
    Return all tasks of the given edit.
    """
    edit = edits_service.get_edit(edit_id)
    return get_task_dicts_for_entity(edit["id"], relations=relations)


def get_tasks_for_concept(concept_id, relations=False):
    """
    Return all tasks of the given concept.
    """
    concept = concepts_service.get_concept(concept_id)
    return get_task_dicts_for_entity(concept["id"], relations=relations)


def get_shot_tasks_for_sequence(sequence_id, relations=False):
    """
    Return all shot tasks of the given sequence.
    """
    query = _get_entity_task_query().filter(
        Entity.parent_id == sequence_id,
        Entity.entity_type_id == entity_types_service.get_shot_type()["id"],
    )
    return _convert_rows_to_detailed_tasks(query.all(), relations)


def get_shot_tasks_for_episode(episode_id, relations=False):
    """
    Return all shot tasks of the given episode.
    """
    Sequence = aliased(Entity, name="sequence")
    query = (
        _get_entity_task_query()
        .join(Sequence, Entity.parent_id == Sequence.id)
        .filter(
            Sequence.parent_id == episode_id,
            Entity.entity_type_id
            == entity_types_service.get_shot_type()["id"],
        )
    )
    return _convert_rows_to_detailed_tasks(query.all(), relations)


def get_edit_tasks_for_episode(episode_id, relations=False):
    """
    Return all edit tasks of the given episode.
    """
    query = (
        _get_entity_task_query()
        # An edit is a direct child of its episode, but a shot goes through
        # a sequence. Thus here, only the entity type separates them.
        .filter(
            Entity.entity_type_id == entity_types_service.get_edit_type()["id"]
        ).filter(Entity.parent_id == episode_id)
    )
    return _convert_rows_to_detailed_tasks(query.all(), relations)


def get_asset_tasks_for_episode(episode_id, relations=False):
    """
    Return all asset tasks of the given episode.
    """
    query = (
        _get_entity_task_query()
        .filter(entity_types_service.build_asset_type_filter())
        .filter(Entity.source_id == episode_id)
    )
    return _convert_rows_to_detailed_tasks(query.all(), relations)


def get_task_dicts_for_entity(entity_id, relations=True):
    """
    Return all tasks of the given entity. Add other data, for example the
    project name and the task type name.
    """
    query = _get_entity_task_query()
    query = query.filter(Task.entity_id == entity_id)
    return _convert_rows_to_detailed_tasks(query.all(), relations)


def _get_entity_task_query():
    """
    Return the base query that joins a task to all the data that the
    detailed task view needs: project, task type, task status, entity and
    assignees. Do not sort in SQL. If PostgreSQL sorts thousands of wide
    task rows (JSONB data included), it materializes the full join. The
    caller sorts the serialized dicts instead.
    """
    return (
        Task.query.join(Project, Task.project_id == Project.id)
        .join(TaskType, Task.task_type_id == TaskType.id)
        .join(TaskStatus, TaskStatus.id == Task.task_status_id)
        .join(Entity, Task.entity_id == Entity.id)
        .join(EntityType, Entity.entity_type_id == EntityType.id)
        .add_columns(Project.name)
        .add_columns(TaskType.name)
        .add_columns(TaskStatus.name)
        .add_columns(EntityType.name)
        .add_columns(Entity.name)
    )


def _convert_rows_to_detailed_tasks(rows, relations=False):
    """
    Change the rows of _get_entity_task_query into the task dicts that the
    API returns, sorted by name. If relations is set, add the assignee
    IDs.
    """
    task_dicts = [
        {
            **task_object.serialize(relations=False),
            "project_name": project_name,
            "task_type_name": task_type_name,
            "task_status_name": task_status_name,
            "entity_type_name": entity_type_name,
            "entity_name": entity_name,
        }
        for task_object, project_name, task_type_name, task_status_name, entity_type_name, entity_name in rows
    ]
    task_dicts.sort(
        key=lambda task: (
            task["name"].casefold(),
            task["project_name"].casefold(),
            task["task_type_name"].casefold(),
            task["entity_type_name"].casefold(),
            task["entity_name"].casefold(),
        )
    )
    if relations and task_dicts:
        attach_assignee_ids(task_dicts)
    if not task_dicts:
        return task_dicts
    return entities_service.blank_tasks_for_current_user(
        task_dicts, task_dicts[0]["project_id"]
    )


def attach_assignee_ids(task_dicts):
    """
    Get all assignees of the given tasks in one query and add the list of
    person IDs to each dict. This prevents the N+1 problem: one more lazy
    load of the assignees relationship for each Task row.
    """
    task_ids = [task["id"] for task in task_dicts]
    links = (
        db.session.query(TaskPersonLink.task_id, TaskPersonLink.person_id)
        # One array parameter: an IN list binds one parameter for each
        # task, and this takes seconds on a full episode.
        .filter(
            TaskPersonLink.task_id == any_(cast(task_ids, ARRAY(UUID)))
        ).all()
    )
    assignees_by_task = collections.defaultdict(list)
    for task_id, person_id in links:
        assignees_by_task[str(task_id)].append(str(person_id))
    for task in task_dicts:
        task["assignees"] = assignees_by_task.get(task["id"], [])


def get_todo_task_columns(sequence, episode):
    """
    Return the labeled columns that build_todo_task reads. The query is a
    Task query joined on its project, task type, task status, entity and
    entity type, and on the given sequence and episode aliases.
    """
    return [
        Project.name.label("project_name"),
        Project.has_avatar.label("project_has_avatar"),
        Entity.id.label("entity_id"),
        Entity.name.label("entity_name"),
        Entity.description.label("entity_description"),
        Entity.data.label("entity_data"),
        Entity.preview_file_id.label("entity_preview_file_id"),
        EntityType.name.label("entity_type_name"),
        Entity.canceled.label("entity_canceled"),
        Entity.parent_id.label("entity_parent_id"),
        Entity.source_id.label("entity_source_id"),
        sequence.name.label("sequence_name"),
        episode.id.label("episode_id"),
        episode.name.label("episode_name"),
        TaskType.name.label("task_type_name"),
        TaskType.for_entity.label("task_type_for_entity"),
        TaskStatus.name.label("task_status_name"),
        TaskType.color.label("task_type_color"),
        TaskStatus.color.label("task_status_color"),
        TaskStatus.short_name.label("task_status_short_name"),
    ]


def build_todo_task(row):
    """
    Build the base task dict of a row of a query on the columns of
    get_todo_task_columns. Find the episode of the entity.
    """
    task = row.Task
    entity_preview_file_id = row.entity_preview_file_id or ""
    entity_source_id = row.entity_source_id or ""
    episode_id = row.episode_id
    episode_name = row.episode_name
    if episode_id is None:
        episode_id = entity_source_id
        if episode_id != "":
            try:
                episode = shots_service.get_episode(episode_id)
                episode_name = episode["name"]
            except EpisodeNotFoundException:
                episode_name = "MP"

    # Serialize the Task instance that the row already has. Do not get it
    # again through get_task (one query for each row on a cache miss).
    # The callers add the assignees in batch.
    task_dict = task.serialize()
    if row.entity_type_name == "Sequence" and row.entity_parent_id is not None:
        episode_id = row.entity_parent_id
        episode = shots_service.get_episode(episode_id)
        episode_name = episode["name"]

    task_dict.update(
        {
            "project_name": row.project_name,
            "project_id": str(task.project_id),
            "project_has_avatar": row.project_has_avatar,
            "entity_id": str(row.entity_id),
            "entity_name": row.entity_name,
            "entity_description": row.entity_description,
            "entity_data": row.entity_data,
            "entity_preview_file_id": str(entity_preview_file_id),
            "entity_source_id": str(entity_source_id),
            "entity_type_name": row.entity_type_name,
            "entity_canceled": row.entity_canceled,
            "sequence_name": row.sequence_name,
            "episode_id": str(episode_id),
            "episode_name": episode_name,
            "task_type_for_entity": row.task_type_for_entity,
        }
    )
    return task_dict


def add_last_comments_to_tasks(tasks):
    """
    Add the data of the last comment to each task.
    """
    task_ids = [task["id"] for task in tasks]
    task_comment_map = get_last_comment_map(task_ids)
    for task in tasks:
        task["last_comment"] = task_comment_map.get(task["id"], {})


def get_task_types_for_sequence(sequence_id):
    """
    Return all task types that have a task linked to the given sequence.
    """
    Sequence = aliased(Entity, name="sequence")
    task_types = (
        TaskType.query.join(Task)
        .join(Entity)
        .join(Sequence, Sequence.id == Entity.parent_id)
        .filter(Sequence.id == sequence_id)
        .group_by(TaskType.id)
        .all()
    )
    return fields.serialize_models(task_types)


def get_task_types_for_episode(episode_id):
    """
    Return all task types that have a task linked to the given episode.
    """
    Sequence = aliased(Entity, name="sequence")
    Episode = aliased(Entity, name="episode")
    task_types = (
        TaskType.query.join(Task)
        .join(Entity)
        .join(Sequence, Sequence.id == Entity.parent_id)
        .join(Episode, Episode.id == Sequence.parent_id)
        .filter(Episode.id == episode_id)
        .group_by(TaskType.id)
        .all()
    )
    return fields.serialize_models(task_types)


def get_task_types_for_entity(entity_id):
    """
    Return all task types that have a task linked to the given entity.
    """
    task_types = (
        TaskType.query.join(Task)
        .join(Entity)
        .filter(Entity.id == entity_id)
        .distinct()
        .all()
    )
    return fields.serialize_models(task_types)


def get_task_types_for_project(project_id):
    """
    Return all task types that have a task in the given project.
    """
    task_types = (
        TaskType.query.join(Task)
        .filter(Task.project_id == project_id)
        .distinct(TaskType.id)
        .all()
    )
    return fields.serialize_models(task_types)


def get_next_preview_revision(task_id):
    """
    Return the next revision number for the preview files of the given
    task.
    """
    last_revision = (
        db.session.query(func.max(PreviewFile.revision))
        .filter(PreviewFile.task_id == task_id)
        .scalar()
    )
    return (last_revision or 0) + 1


def get_next_position(task_id, revision):
    """
    Return the next position for the preview files of the given task and
    revision.
    """
    return (
        PreviewFile.query.filter_by(task_id=task_id, revision=revision).count()
        + 1
    )


def get_comment_by_preview_file_id(preview_file_id):
    """
    Return the comment linked to the given preview file as a dict, or
    None.
    """
    preview_file = files_service.get_preview_file_raw(preview_file_id)
    comment = Comment.query.filter(
        Comment.previews.contains(preview_file)
    ).first()
    if comment is not None:
        return comment.serialize()
    else:
        return None


def get_tasks_for_entity_and_task_type(entity_id, task_type_id):
    """
    Return all tasks of the given entity for the given task type.
    """
    tasks = (
        Task.query.filter_by(entity_id=entity_id, task_type_id=task_type_id)
        .order_by(Task.name)
        .all()
    )
    if not tasks:
        return []
    return entities_service.blank_tasks_for_current_user(
        Task.serialize_list(tasks), tasks[0].project_id
    )


def get_tasks_for_project_and_task_type(project_id, task_type_id):
    """
    Return all tasks of the given project for the given task type.
    """
    tasks = (
        Task.query.filter_by(project_id=project_id, task_type_id=task_type_id)
        .order_by(Task.name)
        .all()
    )
    return Task.serialize_list(tasks)


def get_open_projects_tasks_query(project_ids):
    """
    Return a query on the tasks of the given open projects, joined with the
    names of their project, task type, task status, episode, sequence, entity
    type, entity and assigner. The assignees are loaded with the tasks.
    """
    Sequence = aliased(Entity, name="sequence")
    Episode = aliased(Entity, name="episode")
    open_status = projects_service.get_open_status()
    # A sequence and an edit have the episode as their parent, and an asset
    # has it as its source.
    episode_id = case(
        (Sequence.id != None, Sequence.parent_id),
        (
            Entity.entity_type_id.in_(
                entity_types_service.get_temporal_type_ids()
            ),
            Entity.parent_id,
        ),
        else_=Entity.source_id,
    )

    query = Task.query.order_by(Project.name, TaskType.name, Task.name)
    query = query.join(Project, Task.project_id == Project.id)
    query = query.join(TaskType, Task.task_type_id == TaskType.id)
    query = query.join(TaskStatus, Task.task_status_id == TaskStatus.id)
    query = query.join(Entity, Task.entity_id == Entity.id)
    query = query.join(EntityType)
    query = (
        query.outerjoin(Person, Task.assigner_id == Person.id)
        .outerjoin(
            Sequence,
            and_(
                Sequence.id == Entity.parent_id,
                Sequence.entity_type_id
                == entity_types_service.get_sequence_type()["id"],
            ),
        )
        .outerjoin(
            Episode,
            and_(
                Episode.id == episode_id,
                Episode.entity_type_id
                == entity_types_service.get_episode_type()["id"],
            ),
        )
    )
    query = query.add_columns(
        Project.name,
        TaskType.name,
        TaskStatus.name,
        Episode.name,
        Sequence.name,
        EntityType.name,
        Entity.name,
        Person.first_name,
        Person.last_name,
    )
    query = query.options(selectinload(Task.assignees))
    query = query.filter(Project.project_status_id == open_status["id"])
    query = query.filter(Project.id.in_(project_ids))
    return query.order_by(
        Project.name,
        TaskType.name,
        Episode.name,
        Sequence.name,
        EntityType.name,
        Entity.name,
    )


def get_last_comment_map(task_ids, for_client=False):
    """
    Return the last comment of each given task, in one query. Ignore the
    comments that clients wrote. With for_client, read only the comments
    that the studio published to the clients.
    """
    query = (
        db.session.query(
            Comment.object_id,
            Comment.text,
            Comment.created_at,
            Comment.person_id,
        )
        .filter(Comment.object_id.in_(task_ids))
        .join(Person, Comment.person_id == Person.id)
        .join(Task, Comment.object_id == Task.id)
        .outerjoin(
            ProjectPersonLink,
            and_(
                ProjectPersonLink.person_id == Person.id,
                ProjectPersonLink.project_id == Task.project_id,
            ),
        )
        .filter(func.coalesce(ProjectPersonLink.role, Person.role) != "client")
        .filter(Comment.is_draft.isnot(True))
        .distinct(Comment.object_id)
        .order_by(Comment.object_id, Comment.created_at.desc())
    )
    if for_client:
        query = query.filter(Comment.for_client)
    return {
        str(comment.object_id): {
            "text": comment.text,
            "date": fields.serialize_value(comment.created_at),
            "person_id": fields.serialize_value(comment.person_id),
        }
        for comment in query.all()
    }


def _build_task_no_commit(task_type, task_status, entity, current_user_id):
    """
    Insert a new task, but do not commit it. Use the zou defaults for
    name, durations, dates and assignees.
    """
    return Task.create_no_commit(
        name="main",
        duration=0,
        estimation=0,
        completion_rate=0,
        start_date=None,
        end_date=None,
        due_date=None,
        real_start_date=None,
        project_id=entity["project_id"],
        task_type_id=task_type["id"],
        task_status_id=task_status["id"],
        entity_id=entity["id"],
        assigner_id=current_user_id,
        assignees=[],
    )


def create_tasks(task_type, entities):
    """
    Create a new task of the given task type for each entity. Skip the
    entities that already have a task of this type. Return the created
    tasks.
    """
    if not entities:
        return []

    current_user_id = None
    try:
        current_user_id = persons_service.get_current_user()["id"]
    except RuntimeError:
        pass

    entity_ids = [entity["id"] for entity in entities]
    existing_tasks = Task.query.filter(
        Task.entity_id.in_(entity_ids), Task.task_type_id == task_type["id"]
    ).all()
    existing_entity_ids = {str(task.entity_id) for task in existing_tasks}

    task_status = task_types_service.get_default_task_status(
        for_concept=entities[0]["entity_type_id"]
        == entity_types_service.get_concept_type()["id"]
    )

    return _create_task_batch(
        [
            (task_type, entity)
            for entity in entities
            if str(entity["id"]) not in existing_entity_ids
        ],
        task_status,
        current_user_id,
    )


def _create_task_batch(couples, task_status, current_user_id):
    """
    Create a task for each of the given (task type, entity) couples in one
    commit, and return the new tasks. If another request creates some of these
    tasks at the same time, create only the others.
    """
    tasks = [
        _build_task_no_commit(task_type, task_status, entity, current_user_id)
        for task_type, entity in couples
    ]
    try:
        Task.commit()
    except IntegrityError:
        created_tasks = [
            create_task(task_type, entity) for task_type, entity in couples
        ]
        return [task for task in created_tasks if task is not None]
    return [
        _finalize_task_creation(task_type, task_status, task)
        for (task_type, _), task in zip(couples, tasks)
    ]


def create_tasks_for_entity(entity, task_types=None):
    """
    Create tasks of many types for one entity in one batch. If task_types
    is empty or None, use all the task types that are valid for the
    entity. A valid task type:
    - is enabled in the project
    - for an asset, is in the workflow of its asset type (the project
      workflow if it is set, else the studio workflow)
    - has a for_entity value that matches the entity kind.
    If task_types is a list, validate each task type against these same
    conditions. An asset type with no workflow accepts all task types.
    Skip the existing tasks for the same (entity, task_type,
    name="main").
    """
    project_id = entity["project_id"]
    is_asset = entity_types_service.is_asset_dict(entity)
    if is_asset:
        entity_kind = "Asset"
    else:
        entity_type = entity_types_service.get_entity_type(
            entity["entity_type_id"]
        )
        entity_kind = entity_type["name"]

    enabled_in_project = {
        str(link.task_type_id)
        for link in ProjectTaskTypeLink.query.filter(
            ProjectTaskTypeLink.project_id == project_id
        ).all()
    }
    # None means no limit: the entity is not an asset, or the asset type
    # has no workflow ("Includes all asset task types" in Kitsu).
    enabled_in_workflow = None
    if is_asset:
        enabled_in_workflow = (
            set(
                projects_service.get_asset_type_workflow(
                    project_id, entity["entity_type_id"]
                )
            )
            or None
        )

    if not task_types:
        candidate_ids = enabled_in_project
        if enabled_in_workflow is not None:
            candidate_ids = candidate_ids & enabled_in_workflow
        if not candidate_ids:
            return []
        task_types = [
            task_type.serialize()
            for task_type in TaskType.query.filter(
                TaskType.id.in_(candidate_ids)
            ).all()
            if not task_type.for_entity or task_type.for_entity == entity_kind
        ]
        if not task_types:
            return []
    else:
        for task_type in task_types:
            type_id = task_type["id"]
            expected = task_type.get("for_entity")
            if expected and expected != entity_kind:
                raise WrongParameterException(
                    f"Task type {type_id} is for {expected} entities, "
                    f"got {entity_kind}."
                )
            if str(type_id) not in enabled_in_project:
                raise WrongParameterException(
                    f"Task type {type_id} is not enabled in project "
                    f"{project_id}."
                )
            if (
                enabled_in_workflow is not None
                and str(type_id) not in enabled_in_workflow
            ):
                raise WrongParameterException(
                    f"Task type {type_id} is not in the workflow of "
                    f"asset type {entity['entity_type_id']}."
                )

    type_ids = [task_type["id"] for task_type in task_types]
    existing_type_ids = {
        str(task.task_type_id)
        for task in Task.query.filter(
            Task.entity_id == entity["id"],
            Task.task_type_id.in_(type_ids),
            Task.name == "main",
        ).all()
    }

    task_status = task_types_service.get_default_task_status(
        for_concept=entity["entity_type_id"]
        == entity_types_service.get_concept_type()["id"]
    )
    current_user_id = None
    try:
        current_user_id = persons_service.get_current_user()["id"]
    except RuntimeError:
        pass

    return _create_task_batch(
        [
            (task_type, entity)
            for task_type in task_types
            if str(task_type["id"]) not in existing_type_ids
        ],
        task_status,
        current_user_id,
    )


def create_task(task_type, entity):
    """
    Create a new task for the given task type and entity. If the task
    already exists, return None.
    """
    task_status = task_types_service.get_default_task_status(
        for_concept=entity["entity_type_id"]
        == entity_types_service.get_concept_type()["id"]
    )
    try:
        try:
            current_user_id = persons_service.get_current_user()["id"]
        except RuntimeError:
            current_user_id = None
        task = Task.create(
            name="main",
            duration=0,
            estimation=0,
            completion_rate=0,
            start_date=None,
            end_date=None,
            due_date=None,
            real_start_date=None,
            project_id=entity["project_id"],
            task_type_id=task_type["id"],
            task_status_id=task_status["id"],
            entity_id=entity["id"],
            assigner_id=current_user_id,
            assignees=[],
        )
        task_dict = _finalize_task_creation(task_type, task_status, task)
        return task_dict
    except IntegrityError:
        pass  # The task already exists, so do not create it.
    return None


def create_task_raw_from_data(data, assignee_ids=None):
    """
    Create a task from the given column values and return it as an active
    record. If assignee IDs are given, assign the persons that have these
    IDs to the task.
    """
    if assignee_ids is not None:
        persons = Person.query.filter(Person.id.in_(assignee_ids)).all()
    task = Task(**data)
    if assignee_ids is not None:
        task.assignees = persons
    task.save()
    return task


def _finalize_task_creation(task_type, task_status, task):
    """
    Do the steps after the insert of a task. Build its dict with the
    fields of the task type and task status, and emit the task:new
    event.
    """
    task_dict = task.serialize()
    task_dict["assignees"] = []
    task_dict.update(
        {
            "task_status_id": task_status["id"],
            "task_status_name": task_status["name"],
            "task_status_short_name": task_status["short_name"],
            "task_status_color": task_status["color"],
            "task_type_id": task_type["id"],
            "task_type_name": task_type.get("name", ""),
            "task_type_color": task_type.get("color", ""),
            "task_type_priority": task_type.get("priority", ""),
        }
    )
    events.emit(
        "task:new", {"task_id": task.id}, project_id=task_dict["project_id"]
    )
    return task_dict


def get_status_change_fields(task, task_status_id, changed_at=None):
    """
    Return the fields of the given task (a dict) that change when it goes
    to the given status at the given date (now by default): the end date,
    the done date, the real start date and the retake count. If the task has
    this status already, return an empty dict.

    If a task goes back from done or feedback, the matching dates are
    cleared. Else, the stats continue to count the task as finished.
    """
    if str(task_status_id) == str(task["task_status_id"]):
        return {}
    task_status = task_types_service.get_task_status(str(task_status_id))
    changed_at = changed_at or date_helpers.get_utc_now_datetime()
    changes = {"done_date": changed_at if task_status["is_done"] else None}
    if task_status["is_feedback_request"]:
        changes["end_date"] = changed_at
    elif not task_status["is_done"]:
        changes["end_date"] = None
    if task_status["is_retake"]:
        changes["retake_count"] = (task["retake_count"] or 0) + 1
    if task_status["is_wip"] and task["real_start_date"] is None:
        changes["real_start_date"] = changed_at
    return changes


def update_task(task_id, data, changed_at=None):
    """
    Update the task with the given data. If the status changes, set the
    fields that follow it (see get_status_change_fields).
    """
    task = get_task_raw(task_id)
    if "task_status_id" in data:
        data = {
            **data,
            **get_status_change_fields(
                task.serialize(), data["task_status_id"], changed_at
            ),
        }
    task.update(data)
    clear_task_cache(task_id)
    events.emit(
        "task:update", {"task_id": task_id}, project_id=str(task.project_id)
    )
    return task.serialize()


def clear_assignation(task_id, person_id=None):
    """
    Clear the task assignation and emit a *task:unassign* event.
    """
    task = get_task_raw(task_id)
    project_id = str(task.project_id)

    if person_id is None:
        removed_assignments = [person.serialize() for person in task.assignees]
        new_assignees = []
    else:
        removed_assignments = [{"id": person_id}]
        new_assignees = [
            person for person in task.assignees if str(person.id) != person_id
        ]

    try:
        task.update({"assignees": new_assignees})
    except StaleDataError:
        # A concurrent unassign already removed the link, so the task is
        # already in the necessary state. task.update() rolled back its own
        # failed transaction, so there is nothing to delete. Consider the
        # assignation as cleared.
        pass

    clear_task_cache(task_id)
    task_dict = task.serialize()
    for assignee in removed_assignments:
        events.emit(
            "task:unassign",
            {"person_id": assignee["id"], "task_id": task_id},
            project_id=project_id,
        )
    events.emit("task:update", {"task_id": task_id}, project_id=project_id)
    return task_dict


def check_no_preview_assignee(assignees):
    """
    Refuse an assignment that includes a preview account. Assignees can be
    IDs or dicts with an id, as the task update payload accepts them.
    """
    person_ids = [
        str(assignee.get("id") if isinstance(assignee, dict) else assignee)
        for assignee in assignees or []
    ]
    person_ids = [
        person_id for person_id in person_ids if fields.is_valid_id(person_id)
    ]
    if (
        person_ids
        and Person.query.filter(
            Person.id.in_(person_ids), Person.preview_project_id.isnot(None)
        ).count()
        > 0
    ):
        raise WrongParameterException("A preview account can't be assigned")


def assign_task(task_id, person_id, assigner_id=None):
    """
    Assign the given person to the given task. Emit a *task:assign* event.
    """
    task = get_task_raw(task_id)
    project_id = str(task.project_id)
    person = persons_service.get_person_raw(person_id)
    check_no_preview_assignee([person_id])
    if person not in task.assignees:
        task.assignees.append(person)
    if assigner_id is not None:
        task.assigner_id = assigner_id
    task.save()
    task_dict = task.serialize(relations=True)
    clear_task_cache(task_id)
    events.emit(
        "task:assign",
        {"task_id": task.id, "person_id": person.id},
        project_id=project_id,
    )
    events.emit("task:update", {"task_id": task_id}, project_id=project_id)
    return task_dict


def check_revision_is_unique_for_task(
    task_id, revision, exclude_preview_id=None
):
    """
    Make sure that the revision number is unique for the given task. If a
    preview file with the same revision already exists for this task (at
    position 1), raise RevisionAlreadyExistsException.
    """
    query = PreviewFile.query.filter_by(
        task_id=task_id,
        revision=revision,
        position=1,
    )
    if exclude_preview_id is not None:
        query = query.filter(PreviewFile.id != exclude_preview_id)
    existing = query.first()
    if existing is not None:
        raise RevisionAlreadyExistsException(
            f"Revision {revision} already exists for this task. "
            "Choose a different revision number, or omit it to let the "
            "revision auto-increment."
        )


def update_preview_file_info(preview_file):
    """
    If the preview is at position 1, set it as the last preview of its
    task. If the project automates it, also set it as the main preview of
    the entity. Return the updated entity, or None.
    """
    entity = None
    task = get_task_raw(preview_file["task_id"])
    if preview_file["position"] == 1:
        task.update({"last_preview_file_id": preview_file["id"]})
        clear_task_cache(str(task.id))
        project = projects_service.get_project(str(task.project_id))

        if project["is_set_preview_automated"]:
            entity = update_entity_preview(
                task.entity_id,
                preview_file["id"],
            )
    return entity


def get_project_tasks_fingerprint(project_id, episode_filter=False):
    """
    Return a low-cost change signal for the tasks of the given project:
    the latest update date and the row count. Each create, update, delete
    or assignation changes at least one of them (an assignation saves the
    task).

    With episode_filter, the signal also covers the entities and the row
    of the project. The episode filter reads the parents of the entities.
    For a member who is neither an admin nor a vendor, it also keeps only
    the open projects.
    """
    max_updated_at, task_count = (
        Task.query.with_entities(func.max(Task.updated_at), func.count())
        .filter(Task.project_id == project_id)
        .one()
    )
    fingerprint = f"{max_updated_at}:{task_count}"
    if episode_filter:
        entity_updated_at, entity_count = (
            Entity.query.with_entities(
                func.max(Entity.updated_at), func.count(Entity.id)
            )
            .filter(Entity.project_id == project_id)
            .one()
        )
        project_updated_at = (
            Project.query.with_entities(Project.updated_at)
            .filter(Project.id == project_id)
            .scalar()
        )
        fingerprint += (
            f"|{entity_updated_at}:{entity_count}|{project_updated_at}"
        )
    return fingerprint


def get_full_task(task_id, user_id, minimal_persons=False, with_emails=False):
    """
    Return a task with all the data that the task page shows:
    - entity
    - project
    - task type
    - status
    - assignees
    - subscription state.
    If minimal_persons is True, the assignees and the assigner are minimal
    person dicts, with the emails if with_emails is True.
    """
    task = get_task(task_id, relations=True)
    task_type = task_types_service.get_task_type(task["task_type_id"])
    project = projects_service.get_project(task["project_id"])
    task_status = task_types_service.get_task_status(task["task_status_id"])
    entity = entities_service.get_entity(task["entity_id"])
    entity_type = entity_types_service.get_entity_type(
        entity["entity_type_id"]
    )
    is_subscribed = subscriptions_service.is_person_subscribed(
        user_id, task_id
    )
    assignees = persons_service.get_persons_by_ids(
        task["assignees"], minimal=minimal_persons, with_email=with_emails
    )

    task.update(
        {
            "entity": entity,
            "entity_type": entity_type,
            "is_subscribed": is_subscribed,
            "persons": assignees,
            "project": project,
            "task_status": task_status,
            "task_type": task_type,
            "type": "Task",
        }
    )

    try:
        assigner = persons_service.get_person(
            task["assigner_id"],
            minimal=minimal_persons,
            with_email=with_emails,
        )
        task["assigner"] = assigner
    except PersonNotFoundException:
        pass

    if entity["parent_id"] is not None:
        if entity_type["name"] == "Sequence":
            sequence = entity
        elif entity_type["name"] in ["Shot", "Scene"]:
            sequence = shots_service.get_sequence(entity["parent_id"])
        else:
            # If the code gets here, the entity is an asset, and assets are
            # not linked to specific sequences or episodes.
            return task

        task["sequence"] = sequence
        episode_id = sequence["parent_id"]
        if episode_id is not None:
            episode = shots_service.get_episode(episode_id)
            task["episode"] = episode

    return task


def reset_tasks_data(project_id):
    """
    Compute again the derived fields of all tasks of the given project.
    """
    for task in Task.get_all_by(project_id=project_id):
        reset_task_data(str(task.id))


def reset_task_data(task_id):
    """
    Compute again the fields that come from the comment history and the
    time spents of the task:
    - status
    - retake count
    - duration
    - start date
    - end date
    - done date
    - last comment date.
    """
    task = base_service.get_instance(Task, task_id, TaskNotFoundException)
    entity = entities_service.get_entity(task.entity_id)
    data = {
        "task_status_id": task_types_service.get_default_task_status(
            for_concept=entity["entity_type_id"]
            == entity_types_service.get_concept_type()["id"]
        )["id"],
        "retake_count": 0,
        "real_start_date": None,
        "last_comment_date": None,
        "end_date": None,
        "done_date": None,
    }
    comments = (
        Comment.query.join(TaskStatus)
        .filter(Comment.object_id == task_id)
        .filter(Comment.is_draft.isnot(True))
        .order_by(Comment.created_at)
        .all()
    )
    for comment in comments:
        data.update(
            get_status_change_fields(
                data, comment.task_status_id, comment.created_at
            )
        )
        data["task_status_id"] = comment.task_status_id
        data["last_comment_date"] = comment.created_at

    data["duration"] = sum(
        time_spent.duration
        for time_spent in TimeSpent.get_all_by(task_id=task.id)
    )
    task.update(data)
    # Invalidate after the write. Else, a concurrent read can put the old
    # row in the cache again between the invalidation and the update.
    clear_task_cache(task_id)
    project_id = str(task.project_id)
    events.emit(
        "task:update", {"task_id": str(task.id)}, project_id=project_id
    )
    return task.serialize(relations=True)


@dataclasses.dataclass
class OpenTasksFilters:
    """
    Criteria of the open task listings. The listing, its stats and the
    burndown read the same object. Thus the three queries always agree on
    the tasks in the pool.
    """

    task_type_id: Optional[str] = None
    task_status_id: Optional[str] = None
    project_id: Optional[str] = None
    person_id: Optional[str] = None
    studio_id: Optional[str] = None
    department_id: Optional[str] = None
    start_date: Optional[str] = None
    due_date: Optional[str] = None
    priority: Optional[int] = None

    @classmethod
    def from_args(cls, args):
        """
        Build the filters from the parsed query arguments of a route.
        """
        return cls(
            **{
                field.name: args.get(field.name)
                for field in dataclasses.fields(cls)
            }
        )


def update_entity_preview(entity_id, preview_file_id):
    """
    Update the main preview of the given entity. If the entity or the
    preview does not exist, raise an exception. The returned entity has the
    status of that preview, as the event has.
    """
    entity = Entity.get(entity_id)
    if entity is None:
        raise EntityNotFoundException

    preview_file = PreviewFile.get(preview_file_id)
    if preview_file is None:
        raise PreviewFileNotFoundException

    try:
        entity.update({"preview_file_id": preview_file.id})
    except IntegrityError:
        raise PreviewFileNotFoundException
    # Read after the commit, so that the code sees a job that made the
    # preview ready in the meantime. Read only the column: a read of
    # preview_file now loads its annotations again.
    preview_file_status = fields.serialize_value(
        PreviewFile.query.with_entities(PreviewFile.status)
        .filter(PreviewFile.id == preview_file_id)
        .scalar()
    )
    return _announce_entity_preview(
        entity, preview_file_id, preview_file_status
    )


def unset_entity_main_preview(entity_id):
    """
    Remove the main preview of the given entity. The event has a null
    preview file ID, and the clients show it as an empty thumbnail.
    """
    entity = Entity.get(entity_id)
    if entity is None:
        raise EntityNotFoundException
    if entity.preview_file_id is not None:
        entity.update({"preview_file_id": None})
    return _announce_entity_preview(entity, None, None)


def _announce_entity_preview(entity, preview_file_id, preview_file_status):
    """
    Remove the caches of the given entity and notify the clients of its
    new main preview.
    """
    entity_id = str(entity.id)
    entities_service.clear_entity_cache(entity_id)
    events.emit(
        "preview-file:set-main",
        {
            "entity_id": entity_id,
            "preview_file_id": preview_file_id,
            "preview_file_status": preview_file_status,
        },
        project_id=str(entity.project_id),
    )
    entity_type = EntityType.get(entity.entity_type_id)
    entity_type_name = "asset"
    if entity_type.name in entities_service.TEMPORAL_ENTITY_TYPE_NAMES:
        entity_type_name = entity_type.name.lower()
    events.emit(
        f"{entity_type_name}:update",
        {f"{entity_type_name}_id": entity_id},
        project_id=str(entity.project_id),
    )
    assets_service.clear_asset_cache(entity_id)
    edits_service.clear_edit_cache(entity_id)
    shots_service.clear_shot_cache(entity_id)
    shots_service.clear_episode_cache(entity_id)
    shots_service.clear_sequence_cache(entity_id)
    return {**entity.serialize(), "preview_file_status": preview_file_status}


def get_entity_tasks(entity):
    """
    Return all tasks of the given entity.
    """
    entity_type = entity_types_service.get_entity_type(
        entity_type_id=entity["entity_type_id"]
    )
    entity_type_name = entity_type["name"]
    if entity_types_service.is_asset_type(entity_type):
        entity_type_name = "Asset"
    get_tasks = getattr(
        tasks_service, "get_tasks_for_" + entity_type_name.lower()
    )
    return get_tasks(entity["id"])
