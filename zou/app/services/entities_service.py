import copy

from sqlalchemy import Text, cast, func, or_

from zou.app import db
from zou.app.exceptions import (
    EntityLinkNotFoundException,
    EntityNotFoundException,
    WrongParameterException,
)
from zou.app.models.entity import Entity, EntityConceptLink, EntityLink
from zou.app.models.entity_type import EntityType
from zou.app.models.project import Project, ProjectTaskTypeLink
from zou.app.models.subscription import Subscription
from zou.app.models.task import Task, TaskPersonLink
from zou.app.services import (
    base_service,
    entity_types_service,
    persons_service,
    subscriptions_service,
)
from zou.app.utils import (
    cache,
    date_helpers,
    fields,
    http_cache,
    permissions,
    query as query_utils,
)

# The entity types that have a position in time, as opposed to the asset types.
# Their name is also the event prefix (shot:update, edit:update...). Thus the
# clients get each type that is not in this list as an asset.
TEMPORAL_ENTITY_TYPE_NAMES = [
    "Shot",
    "Sequence",
    "Scene",
    "Edit",
    "Concept",
    "ConceptFolder",
    "Episode",
]


# The builders for each task field of the with-tasks views. Each view selects
# its exact field list, so that the shape of its response does not change.
# build_task always adds is_subscribed and assignees.
_TASK_FIELD_BUILDERS = {
    "id": lambda row: row.id,
    "entity_id": lambda row: row.entity_id,
    "task_type_id": lambda row: row.task_type_id,
    "task_status_id": lambda row: row.task_status_id,
    "priority": lambda row: row.priority or 0,
    "estimation": lambda row: row.estimation,
    "duration": lambda row: row.duration,
    "retake_count": lambda row: row.retake_count,
    "real_start_date": lambda row: fields.serialize_datetime(
        row.real_start_date
    ),
    "end_date": lambda row: fields.serialize_datetime(row.end_date),
    "start_date": lambda row: fields.serialize_datetime(row.start_date),
    "due_date": lambda row: fields.serialize_datetime(row.due_date),
    "done_date": lambda row: fields.serialize_datetime(row.done_date),
    "last_comment_date": lambda row: fields.serialize_datetime(
        row.last_comment_date
    ),
    "last_preview_file_id": lambda row: row.last_preview_file_id,
    "nb_assets_ready": lambda row: row.nb_assets_ready,
    "difficulty": lambda row: row.difficulty,
    "nb_drawings": lambda row: row.nb_drawings,
    "data": lambda row: fields.serialize_value(row.data),
}

# The blank studio values of a task: who works on it, how long it takes, when
# it is due, and how many times it came back. A client never reads these
# values. The keys stay, so that all consumers keep the response shape.
CLIENT_BLANK_TASK_VALUES = {
    "assignees": [],
    "assigner_id": None,
    "completion_rate": 0,
    "difficulty": None,
    "done_date": None,
    "due_date": None,
    "duration": 0,
    "end_date": None,
    "estimation": 0,
    "last_comment_date": None,
    "nb_assets_ready": 0,
    "nb_drawings": 0,
    "priority": 0,
    "real_start_date": None,
    "retake_count": 0,
    "start_date": None,
}

ENTITIES_AND_TASKS_TASK_FIELDS = [
    "id",
    "estimation",
    "entity_id",
    "end_date",
    "due_date",
    "done_date",
    "duration",
    "last_comment_date",
    "last_preview_file_id",
    "priority",
    "real_start_date",
    "retake_count",
    "start_date",
    "difficulty",
    "task_status_id",
    "task_type_id",
    "data",
]


def clear_entity_cache(entity_id):
    """
    Remove the memoized serialization and full name of the given entity.
    """
    # If a parent (sequence, episode) gets a new name, the names of the
    # children stay in the cache until their TTL ends. Only the name of the
    # entity is removed.
    entity_id = str(entity_id)
    cache.cache.delete_memoized(_get_entity_cached, entity_id)
    cache.cache.delete_memoized(get_full_entity_name, entity_id)


def lock_entity_data(entity):
    """
    Read again the data of the given active record and lock its row until the
    next commit.
    """
    db.session.refresh(entity, ["data"], with_for_update=True)


def _load_entities(entity_ids, *already_loaded):
    """
    Return the serialized entities for the given IDs, keyed by id. Use again
    the entities that are in the loaded maps, and query only the other
    entities. The search goes through the maps in order, so the first map has
    priority.
    """
    entities = {}
    missing = {str(entity_id) for entity_id in entity_ids}
    for loaded in already_loaded:
        for entity_id in missing & loaded.keys():
            entities[entity_id] = loaded[entity_id]
        missing -= entities.keys()

    if missing:
        for entity in Entity.query.filter(Entity.id.in_(list(missing))).all():
            entities[str(entity.id)] = entity.serialize()
    return entities


def _collect_parent_ids(entities_map):
    """
    Return the ids of the parents of the given entities. Skip the roots.
    """
    return {
        entity["parent_id"]
        for entity in entities_map.values()
        if entity["parent_id"] is not None
    }


@cache.memoize_function(1200)
def get_full_entity_name(entity_id):
    """
    Return the full name of an entity, for an asset or a shot. Return a tuple
    (name, episode_id, preview_file_id). The name has these forms:
    - for a shot: "Episode name / Sequence name / Shot name",
    - for a sequence: "Episode name / Sequence name",
    - for an asset: "Asset type name / Asset name".
    """
    entity = get_entity(entity_id)
    episode_id = None
    if entity_types_service.is_shot(entity) and entity["parent_id"] is None:
        name = entity["name"]
    elif entity_types_service.is_shot(entity):
        sequence = get_entity(entity["parent_id"])
        if sequence["parent_id"] is None:
            name = f"{sequence['name']} / {entity['name']}"
        else:
            episode = get_entity(sequence["parent_id"])
            episode_id = episode["id"]
            name = f"{episode['name']} / {sequence['name']} / {entity['name']}"
    elif entity_types_service.is_episode(entity):
        name = entity["name"]
    elif entity_types_service.is_sequence(entity):
        name = entity["name"]
        if entity["parent_id"] is not None:
            episode = get_entity(entity["parent_id"])
            episode_id = episode["id"]
            name = f"{episode['name']} / {entity['name']}"
    else:
        asset_type = entity_types_service.get_entity_type(
            entity["entity_type_id"]
        )
        episode_id = entity["source_id"]
        name = f"{asset_type['name']} / {entity['name']}"
    return name, episode_id, entity["preview_file_id"]


def get_full_entity_names(entity_ids):
    """
    Return the full names of many entities, as get_full_entity_name does. The
    function takes a list of entity IDs. It returns a dict that maps entity_id
    to (name, episode_id, preview_file_id). It uses 2 or 3 queries, not N.
    """
    if not entity_ids:
        return {}

    unique_ids = list(set(entity_ids))

    entities_map = _load_entities(unique_ids)
    parent_ids = _collect_parent_ids(entities_map)
    parents_map = _load_entities(parent_ids, entities_map)
    # The grandparents are the episodes of the sequences.
    grandparent_ids = _collect_parent_ids(parents_map)
    grandparents_map = _load_entities(
        grandparent_ids, entities_map, parents_map
    )

    all_entities = {}
    all_entities.update(grandparents_map)
    all_entities.update(parents_map)
    all_entities.update(entities_map)

    shot_type = entity_types_service.get_shot_type()
    episode_type = entity_types_service.get_episode_type()
    sequence_type = entity_types_service.get_sequence_type()

    # All entities that are not a shot, an episode or a sequence are assets.
    # Thus the name needs the entity type of the asset.
    asset_type_ids = {
        entity["entity_type_id"]
        for entity in entities_map.values()
        if str(entity["entity_type_id"])
        not in (shot_type["id"], episode_type["id"], sequence_type["id"])
    }
    asset_types_map = {}
    if asset_type_ids:
        asset_types_map = {
            str(entity_type.id): entity_type.serialize()
            for entity_type in EntityType.query.filter(
                EntityType.id.in_(list(asset_type_ids))
            ).all()
        }

    result = {}
    for eid in unique_ids:
        str_eid = str(eid)
        entity = entities_map.get(str_eid)
        if entity is None:
            continue

        episode_id = None
        etype = str(entity["entity_type_id"])

        if etype == shot_type["id"]:
            parent = all_entities.get(str(entity["parent_id"]))
            if parent is None:
                name = entity["name"]
            elif parent["parent_id"] is None:
                name = f"{parent['name']} / {entity['name']}"
            else:
                grandparent = all_entities.get(str(parent["parent_id"]))
                if grandparent:
                    episode_id = grandparent["id"]
                    name = (
                        f"{grandparent['name']} / {parent['name']} / "
                        f"{entity['name']}"
                    )
                else:
                    name = f"{parent['name']} / {entity['name']}"
        elif etype == episode_type["id"]:
            name = entity["name"]
        elif etype == sequence_type["id"]:
            if entity["parent_id"] is None:
                name = entity["name"]
            else:
                parent = all_entities.get(str(entity["parent_id"]))
                if parent:
                    episode_id = parent["id"]
                    name = f"{parent['name']} / {entity['name']}"
                else:
                    name = entity["name"]
        else:
            asset_type = asset_types_map.get(str(entity["entity_type_id"]))
            episode_id = entity["source_id"]
            if asset_type:
                name = f"{asset_type['name']} / {entity['name']}"
            else:
                name = entity["name"]

        result[str_eid] = name, episode_id, entity["preview_file_id"]

    return result


def find_entity_raw(**lookup):
    """
    Return the entity that has the given column values (name, project_id,
    entity_type_id, parent_id...) as an active record, or None.
    """
    return Entity.get_by(**lookup)


def is_entity_name_taken(
    name, project_id, entity_type_id, parent_id, exclude_id
):
    """
    Return True if an entity other than the given one has the given name,
    project, entity type and parent. A None parent matches the entities
    without a parent.
    """
    query = Entity.query.filter(
        Entity.name == name,
        Entity.project_id == project_id,
        Entity.entity_type_id == entity_type_id,
        Entity.id != exclude_id,
    )
    if parent_id is None:
        query = query.filter(Entity.parent_id.is_(None))
    else:
        query = query.filter(Entity.parent_id == parent_id)
    return query.first() is not None


def remove_entity_links_no_commit(entity):
    """
    Delete the links of the given entity dict, and the subscriptions of a
    sequence. Do not commit: the caller commits.
    """
    if entity_types_service.is_sequence(entity):
        Subscription.delete_all_by_no_commit(entity_id=entity["id"])
    EntityLink.delete_all_by_no_commit(entity_in_id=entity["id"])
    EntityLink.delete_all_by_no_commit(entity_out_id=entity["id"])
    EntityConceptLink.delete_all_by_no_commit(entity_in_id=entity["id"])
    EntityConceptLink.delete_all_by_no_commit(entity_out_id=entity["id"])


def check_episode_of_project(episode_id, project_id):
    """
    If the given ID is not an episode of the given project, raise
    WrongParameterException.
    """
    try:
        episode = get_entity(episode_id)
    except EntityNotFoundException:
        episode = None
    if (
        episode is None
        or not entity_types_service.is_episode(episode)
        or episode["project_id"] != str(project_id)
    ):
        raise WrongParameterException(
            f"{episode_id} is not an episode of this project."
        )


def get_entity_raw(entity_id):
    """
    Return the entity that has the given ID, as an active record. If the entity
    does not exist, raise an exception.
    """
    return base_service.get_instance(
        Entity, entity_id, EntityNotFoundException
    )


@cache.memoize_function(120)
def _get_entity_cached(entity_id):
    return base_service.get_instance(
        Entity, entity_id, EntityNotFoundException
    ).serialize()


def get_entity(entity_id):
    """
    Return the entity that has the given ID, as a dict. If the entity does not
    exist, raise an exception.

    The id is normalized before it goes to the memoization: see
    entity_types_service.get_entity_type.
    """
    return _get_entity_cached(str(entity_id))


def get_for_entity_from_task(task):
    """
    Return the entity type name for the given task. Return "Asset" for all
    asset types.
    """
    entity = get_entity(task["entity_id"])
    entity_type = entity_types_service.get_entity_type(
        entity["entity_type_id"]
    )
    if entity_type["name"] in TEMPORAL_ENTITY_TYPE_NAMES:
        return entity_type["name"]
    return "Asset"


def build_assigned_task_filter():
    """
    Return a filter that keeps the entities with a task assigned to the current
    user. An EXISTS clause never repeats an entity, but a join on its tasks
    can. Thus a limit on the query counts entities.
    """
    return (
        db.session.query(Task.id)
        .filter(Task.entity_id == Entity.id)
        .filter(persons_service.build_assignee_filter())
        .exists()
    )


def filter_entities_by_projects(
    query, projects_filter, vendor_project_ids, client_project_ids
):
    """
    Return the given entity query limited by the given project filter. On
    the given vendor projects, keep only the entities with a task assigned
    to the current user. On the given client projects, remove the concepts.
    """
    query = query.join(Project).filter(projects_filter)
    if client_project_ids:
        query = query.filter(
            or_(
                Entity.project_id.not_in(client_project_ids),
                Entity.entity_type_id.not_in(
                    entity_types_service.get_concept_item_type_ids()
                ),
            )
        )
    if vendor_project_ids:
        assigned_entity_ids = Task.query.with_entities(Task.entity_id).filter(
            persons_service.build_assignee_filter()
        )
        query = query.filter(
            or_(
                Entity.project_id.not_in(vendor_project_ids),
                Entity.id.in_(assigned_entity_ids),
            )
        )
    return query


def build_assigned_child_query(Child):
    """
    Return the query of the tasks assigned to the current user on the given
    child, an alias of Entity. The caller tells how the child relates to the
    listed entity, and makes an EXISTS filter from the query. This filter never
    repeats an entity, but joins can. Thus a limit counts entities.
    """
    return (
        db.session.query(Task.id)
        .join(Child, Child.id == Task.entity_id)
        .filter(persons_service.build_assignee_filter())
    )


def get_entities_for_project(
    project_id,
    entity_type_id,
    obj_type="Entity",
    episode_id=None,
    only_assigned=False,
    scope=None,
    page=0,
    limit=None,
    cursor_id=None,
):
    """
    Return the entities of the given project that have the given entity type:
    all of them, a page of them, or the entities after a cursor (see
    query_utils.get_paginated_results). The scope is one more filter, for the
    listings that limit a user to a part of the production.
    """
    query = (
        Entity.query.filter(Entity.entity_type_id == entity_type_id)
        .filter(Entity.project_id == project_id)
        .order_by(Entity.name)
    )

    if episode_id is not None:
        query = query.filter(Entity.parent_id == episode_id)

    if only_assigned:
        query = query.filter(build_assigned_task_filter())
    if scope is not None:
        query = query.filter(scope)
    return query_utils.get_paginated_results(
        query,
        page,
        limit,
        cursor_id=cursor_id,
        serialize=lambda rows: Entity.serialize_list(rows, obj_type=obj_type),
    )


def get_entity_links_for_project(
    project_id,
    page=None,
    limit=None,
    cursor_created_at=None,
):
    """
    Return the entity links of the given project.
    """
    query = EntityLink.query.filter(Entity.project_id == project_id).join(
        Entity, EntityLink.entity_in_id == Entity.id
    )

    results = []
    if page is not None and page > 0:
        if limit < 1:
            limit = None
        query = query.order_by(EntityLink.created_at, EntityLink.id)
        results = query_utils.get_paginated_results(query, page, limit=limit)
    elif cursor_created_at is not None:
        if limit < 1:
            limit = None
        created_at = date_helpers.get_datetime_from_string(
            cursor_created_at, milliseconds=True
        )
        results = query_utils.get_cursor_results(
            EntityLink, query, created_at, limit=limit
        )
    else:
        query = query.order_by(EntityLink.created_at, EntityLink.id)
        if limit is not None and limit > 0:
            query = query.limit(limit)
        for entity_link in query.all():
            results.append(
                {
                    "id": entity_link.id,
                    "entity_in_id": entity_link.entity_in_id,
                    "entity_out_id": entity_link.entity_out_id,
                    "nb_occurences": entity_link.nb_occurences,
                    "label": entity_link.label,
                    "data": entity_link.data,
                    "created_at": date_helpers.get_date_string(
                        entity_link.created_at, milliseconds=True
                    ),
                    "type": "EntityLink",
                }
            )
    return results


def blank_task_for_client(task):
    """
    Return the given task dict with blank studio fields, for a client.
    """
    return {
        **task,
        **{
            name: value
            for name, value in CLIENT_BLANK_TASK_VALUES.items()
            if name in task
        },
    }


def build_client_visible_task_filter():
    """
    Return the query filter that removes the tasks whose type the project
    hides from its clients. Only an explicit false hides a type.
    """
    return ~(
        ProjectTaskTypeLink.query.filter(
            ProjectTaskTypeLink.project_id == Task.project_id,
            ProjectTaskTypeLink.task_type_id == Task.task_type_id,
            ProjectTaskTypeLink.is_client_visible.is_(False),
        ).exists()
    )


def get_client_hidden_task_type_ids(project_id):
    """
    Return the IDs of the task types that the project hides from its clients.
    """
    links = ProjectTaskTypeLink.query.filter(
        ProjectTaskTypeLink.project_id == project_id,
        ProjectTaskTypeLink.is_client_visible.is_(False),
    )
    return {str(link.task_type_id) for link in links}


def blank_tasks_for_current_user(tasks, project_id):
    """
    If the current user is a client on the given project, which the caller
    resolved, make the studio fields of the given task dicts blank, and remove
    the tasks whose type is hidden from the clients. Otherwise, return them as
    they are.
    """
    if not permissions.has_client_permissions():
        return tasks
    hidden_task_type_ids = get_client_hidden_task_type_ids(project_id)
    return [
        blank_task_for_client(task)
        for task in tasks
        if task["task_type_id"] not in hidden_task_type_ids
    ]


def blank_entity_tasks_for_current_user(entity):
    """
    Return the given entity dict. If the current user is a client on the
    resolved project, its tasks follow blank_tasks_for_current_user. The dict
    can come from a memoized getter, so the function copies it and never
    changes it.
    """
    if not permissions.has_client_permissions():
        return entity
    tasks = blank_tasks_for_current_user(entity["tasks"], entity["project_id"])
    return {**entity, "tasks": tasks}


def _blank_builder(name):
    """
    Return a task field builder that gives the blank value of the given field
    to each row. Each row gets a new copy, so that no row shares a list.
    """
    return lambda row: copy.copy(CLIENT_BLANK_TASK_VALUES[name])


def fetch_entity_task_map(
    apply_filters,
    subscription_map,
    task_fields,
    assigned_to=False,
    compact=False,
    for_client=None,
):
    """
    Get the tasks and the assignee links of the entities that apply_filters
    selects, and group them. This is the shared core of the get_*_and_tasks
    views. apply_filters is a callable. It adds entity filters and joins to a
    query whose FROM clause contains Entity. The function uses two narrow flat
    queries.

    Return (tasks_by_entity, build_task):
    - tasks_by_entity: the task rows grouped by entity id (uuid as text),
    - build_task: a builder that makes task dicts with only task_fields. Thus
      each view keeps its exact response shape.

    With compact=True, the builder makes a list of values in the order of
    task_fields. With assigned_to=True, the function gets only the tasks
    assigned to the current user. With for_client=True, the studio fields are
    blank, as CLIENT_BLANK_TASK_VALUES lists them, and the tasks whose type is
    hidden from the clients are not in the result. If for_client is None, the
    function reads the role, so the caller must resolve the project before. A
    memoized caller gives False, and its route makes the fields blank after the
    access check.
    """
    task_query = apply_filters(
        Task.query.join(Entity, Task.entity_id == Entity.id)
    ).with_entities(
        # Use uuid::text in SQL. A cast of the uuids for each task row in
        # Python is visible in the profiles of productions with many tasks.
        cast(Task.id, Text).label("id"),
        cast(Task.entity_id, Text).label("entity_id"),
        cast(Task.task_type_id, Text).label("task_type_id"),
        cast(Task.task_status_id, Text).label("task_status_id"),
        Task.priority,
        Task.estimation,
        Task.duration,
        Task.retake_count,
        Task.real_start_date,
        Task.end_date,
        Task.start_date,
        Task.due_date,
        Task.done_date,
        Task.last_comment_date,
        cast(Task.last_preview_file_id, Text).label("last_preview_file_id"),
        Task.nb_assets_ready,
        Task.difficulty,
        Task.nb_drawings,
        Task.data,
    )
    if for_client is None:
        for_client = permissions.has_client_permissions()
    if for_client:
        task_query = task_query.filter(build_client_visible_task_filter())
    if assigned_to:
        task_query = task_query.filter(persons_service.build_assignee_filter())
    task_rows = task_query.all()

    link_query = apply_filters(
        db.session.query(TaskPersonLink)
        .join(Task, TaskPersonLink.task_id == Task.id)
        .join(Entity, Task.entity_id == Entity.id)
    ).with_entities(
        cast(TaskPersonLink.task_id, Text),
        cast(TaskPersonLink.person_id, Text),
    )
    if assigned_to:
        link_query = link_query.filter(persons_service.build_assignee_filter())

    # The views without assignees in task_fields still add them below. A client
    # gets no links, so no assignee comes back.
    assignees_by_task = {}
    if not for_client:
        for task_id, person_id in link_query.all():
            if person_id:
                assignees_by_task.setdefault(task_id, []).append(person_id)

    tasks_by_entity = {}
    for row in task_rows:
        tasks_by_entity.setdefault(row.entity_id, []).append(row)

    builders = [
        (
            name,
            _TASK_FIELD_BUILDERS.get(name)
            or {
                "is_subscribed": lambda row: subscription_map.get(
                    row.id, False
                ),
                "assignees": lambda row: assignees_by_task.get(row.id, []),
            }[name],
        )
        for name in task_fields
    ]
    if for_client:
        client_builders = []
        for name, builder in builders:
            if name in CLIENT_BLANK_TASK_VALUES:
                builder = _blank_builder(name)
            client_builders.append((name, builder))
        builders = client_builders

    if compact:

        def build_task(row):
            return [builder(row) for _, builder in builders]

    else:

        def build_task(row):
            task = {name: builder(row) for name, builder in builders}
            task.setdefault(
                "is_subscribed", subscription_map.get(row.id, False)
            )
            task.setdefault("assignees", assignees_by_task.get(row.id, []))
            return task

    return tasks_by_entity, build_task


def get_project_board_fingerprint(project_id, user_id):
    """
    Return a cheap change signal for the with-tasks boards of the given
    project. The signal covers all the data in these payloads:
    - the entities of the project, with the names of the parents (a sequence is
      also an entity),
    - the tasks (an assignment saves the task),
    - the project row,
    - the entity type names,
    - the subscriptions of the caller.

    It uses five scalar reads. It is much cheaper than the boards that it
    guards.
    """
    signals = [
        Entity.query.with_entities(
            func.max(Entity.updated_at), func.count(Entity.id)
        )
        .filter(Entity.project_id == project_id)
        .one(),
        Task.query.with_entities(
            func.max(Task.updated_at), func.count(Task.id)
        )
        .filter(Task.project_id == project_id)
        .one(),
        EntityType.query.with_entities(
            func.max(EntityType.updated_at), func.count(EntityType.id)
        ).one(),
        Subscription.query.with_entities(
            func.max(Subscription.updated_at), func.count(Subscription.id)
        )
        .filter(Subscription.person_id == user_id)
        .one(),
    ]
    project_updated_at = (
        Project.query.with_entities(Project.updated_at)
        .filter(Project.id == project_id)
        .scalar()
    )
    parts = [f"{updated_at}:{count}" for updated_at, count in signals]
    parts.append(str(project_updated_at))
    return "|".join(parts)


def get_project_board_etag(criterions):
    """
    Build the conditional GET validator for a with-tasks board. If the request
    is not for one project, return None. The validator is a hash of the Zou
    version, the board fingerprint, the caller, its effective role, and the
    resolved criterions (vendor scoping included). Call it after the
    permission checks. The effective role needs the resolved project.
    """
    project_id = criterions.get("project_id")
    if project_id is None:
        return None
    user_id = persons_service.get_current_user()["id"]
    return http_cache.build_etag(
        get_project_board_fingerprint(project_id, user_id),
        user_id,
        permissions.get_effective_role(),
        str(sorted(criterions.items())),
    )


def get_entities_and_tasks(criterions=None):
    """
    Return all entities for the given criterions, with the related tasks of
    each entity, as a list of dicts.
    """
    if criterions is None:
        criterions = {}

    subscription_map = subscriptions_service.get_subscriptions_for_user(
        criterions.get("project_id", None),
        criterions.get("entity_type_id", None),
    )

    def apply_filters(query):
        if "entity_type_id" in criterions:
            query = query.filter(
                Entity.entity_type_id == criterions["entity_type_id"]
            )
        if "project_id" in criterions:
            query = query.filter(Entity.project_id == criterions["project_id"])
        # "all" is the pseudo-episode for all episodes that Kitsu uses for its
        # views of the full production. Like shots_service, do not filter on
        # the episode.
        episode_id = criterions.get("episode_id")
        if episode_id == "main":
            query = query.filter(Entity.parent_id == None)
        elif episode_id is not None and episode_id != "all":
            query = query.filter(Entity.parent_id == episode_id)
        if "entity_ids" in criterions:
            query = query.filter(Entity.id.in_(criterions["entity_ids"]))
        return query

    entity_rows = (
        apply_filters(Entity.query)
        .with_entities(
            cast(Entity.id, Text).label("id"),
            Entity.name,
            Entity.status,
            cast(Entity.parent_id, Text).label("parent_id"),
            Entity.description,
            Entity.data,
            cast(Entity.preview_file_id, Text).label("preview_file_id"),
            Entity.canceled,
        )
        .all()
    )

    tasks_by_entity, build_task = fetch_entity_task_map(
        apply_filters, subscription_map, ENTITIES_AND_TASKS_TASK_FIELDS
    )

    assigned_to = criterions.get("assigned_to")
    entities = []
    for row in entity_rows:
        data = row.data or {}
        status = "running"
        if row.status is not None:
            status = str(row.status.code)
        tasks = [
            build_task(task_row)
            for task_row in tasks_by_entity.get(row.id, ())
        ]
        if assigned_to is not None:
            tasks = [
                task for task in tasks if assigned_to in task["assignees"]
            ]
        entities.append(
            {
                "id": row.id,
                "name": row.name,
                "status": status,
                "episode_id": row.parent_id,
                "description": row.description,
                "frame_in": data.get("frame_in", None),
                "frame_out": data.get("frame_out", None),
                "fps": data.get("fps", None),
                "preview_file_id": row.preview_file_id or "",
                "canceled": row.canceled,
                "data": fields.serialize_value(data),
                "tasks": tasks,
            }
        )
    return entities


def get_entity_link(link_id):
    """
    Return the entity link that has the given ID, as a dict. If the link does
    not exist, raise an exception.
    """
    link = EntityLink.get_by(id=link_id)
    if link is None:
        raise EntityLinkNotFoundException
    return link.serialize()


def get_linked_entities_with_tasks(entity_id, only_assigned=False):
    """
    Return all entities linked to the given entity, with their tasks. With
    only_assigned, return only the entities with a task assigned to the current
    user, and only these tasks.
    """
    entities_in = (
        db.session.query(EntityConceptLink.entity_in_id)
        .filter(EntityConceptLink.entity_out_id == entity_id)
        .distinct()
    )

    entity_map = {}
    task_map = {}

    query = (
        Entity.query.join(Project, Project.id == Entity.project_id)
        .outerjoin(Task, Task.entity_id == Entity.id)
        .outerjoin(TaskPersonLink)
        .join(EntityType)
        .add_columns(
            Task.id,
            Task.task_type_id,
            Task.task_status_id,
            Task.priority,
            Task.estimation,
            Task.duration,
            Task.retake_count,
            Task.real_start_date,
            Task.end_date,
            Task.start_date,
            Task.due_date,
            Task.last_comment_date,
            Task.nb_assets_ready,
            Task.assigner_id,
            TaskPersonLink.person_id,
            Project.id,
            Project.name,
            EntityType.name,
        )
        .filter(Entity.id.in_(entities_in))
    )
    if only_assigned:
        query = query.filter(persons_service.build_assignee_filter())
    query_result = query.all()

    for (
        entity,
        task_id,
        task_type_id,
        task_status_id,
        task_priority,
        task_estimation,
        task_duration,
        task_retake_count,
        task_real_start_date,
        task_end_date,
        task_start_date,
        task_due_date,
        task_last_comment_date,
        task_nb_assets_ready,
        task_assigner_id,
        person_id,
        project_id,
        project_name,
        entity_type_name,
    ) in query_result:
        entity_id = str(entity.id)

        if entity_id not in entity_map:
            data = fields.serialize_value(entity.data or {})

            entity_map[entity_id] = fields.serialize_dict(
                {
                    "canceled": entity.canceled,
                    "data": data,
                    "description": entity.description,
                    "entity_type_id": entity.entity_type_id,
                    "fps": data.get("fps", None),
                    "frame_in": data.get("frame_in", None),
                    "frame_out": data.get("frame_out", None),
                    "id": entity.id,
                    "name": entity.name,
                    "nb_frames": entity.nb_frames,
                    "parent_id": entity.parent_id,
                    "preview_file_id": entity.preview_file_id or None,
                    "project_id": project_id,
                    "project_name": project_name,
                    "source_id": entity.source_id,
                    "nb_entities_out": entity.nb_entities_out,
                    "is_casting_standby": entity.is_casting_standby,
                    "tasks": [],
                    "entity_concept_links": entity.entity_concept_links,
                    "type": (
                        entity_type_name
                        if entity_type_name in TEMPORAL_ENTITY_TYPE_NAMES
                        else "Asset"
                    ),
                    "updated_at": entity.updated_at,
                    "created_at": entity.created_at,
                    "created_by": entity.created_by,
                }
            )

        if task_id is not None:
            task_id = str(task_id)
            if task_id not in task_map:
                task_dict = fields.serialize_dict(
                    {
                        "id": task_id,
                        "duration": task_duration,
                        "due_date": task_due_date,
                        "end_date": task_end_date,
                        "entity_id": entity_id,
                        "estimation": task_estimation,
                        "last_comment_date": task_last_comment_date,
                        "nb_assets_ready": task_nb_assets_ready,
                        "priority": task_priority or 0,
                        "real_start_date": task_real_start_date,
                        "retake_count": task_retake_count,
                        "start_date": task_start_date,
                        "task_status_id": task_status_id,
                        "task_type_id": task_type_id,
                        "assigner_id": task_assigner_id,
                        "assignees": [],
                    }
                )
                task_map[task_id] = task_dict
                entity_dict = entity_map[entity_id]
                entity_dict["tasks"].append(task_dict)

            if person_id:
                task_map[task_id]["assignees"].append(str(person_id))

    return list(entity_map.values())


def has_entities_out_of_project(entity_ids, project_id):
    """
    Tell if one of the given entities is part of another project and is not a
    shared asset. Ignore the unknown IDs.
    """
    return db.session.query(
        Entity.query.filter(
            Entity.id.in_(
                [
                    entity_id
                    for entity_id in entity_ids
                    if fields.is_valid_id(entity_id)
                ]
            ),
            Entity.project_id != project_id,
            Entity.is_shared.isnot(True),
        ).exists()
    ).scalar()
