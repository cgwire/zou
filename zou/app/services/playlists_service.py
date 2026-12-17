import logging
from operator import itemgetter

from sqlalchemy import null, or_
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import aliased, defer, joinedload

from zou.app import db
from zou.app.exceptions import (
    PlaylistLockTimeoutException,
    PlaylistNotFoundException,
    TaskNotFoundException,
)
from zou.app.models.entity import Entity
from zou.app.models.entity_type import EntityType
from zou.app.models.playlist import Playlist
from zou.app.models.preview_file import PreviewFile
from zou.app.models.task import Task
from zou.app.models.task_type import TaskType
from zou.app.services import (
    base_service,
    entities_service,
    entity_types_service,
    projects_service,
    tasks_service,
)
from zou.app.stores.redis_lock import with_playlist_lock
from zou.app.utils import events, fields, query as query_utils

logger = logging.getLogger(__name__)

# Page size for the playlist list endpoints.
PLAYLISTS_PAGE_SIZE = 20

# Allowlist of the accepted Playlist.for_entity values. For historical
# reasons, the column is a permissive String(10). The consumers (gazu
# Literal, kitsu UI branches, docs) only use the values of this set.
# Validate at the CRUD boundary, so that no other value goes into storage.
VALID_FOR_ENTITY_VALUES = ("shot", "asset", "sequence", "edit", "episode")

# The preview_file_id of the first entry for the list rows (PostgreSQL
# jsonb path). With defer(Playlist.shots), it prevents the load of the
# full `shots` column.
_FIRST_SHOT_PREVIEW_FILE_ID_SQL = Playlist.shots[0][
    "preview_file_id"
].astext.label("first_preview_file_id")

# Sentinel: build_playlist_dict() must read the shots on the model
# (tests / legacy).
_FIRST_PREVIEW_FILE_ID_FROM_QUERY_UNSET = object()

# Scalar attributes for the playlist list dict. They prevent the
# serialization of the shots JSON, which is heavy.
_PLAYLIST_LIST_ATTRS = (
    "id",
    "name",
    "project_id",
    "episode_id",
    "task_type_id",
    "for_client",
    "for_entity",
    "is_for_all",
    "created_at",
    "updated_at",
    "created_by",
)


def emit_playlist_event(event, playlist):
    """
    Every user connected to the event stream hears of the event, while a
    client can read only the playlists shared with clients: with the flag,
    as it stands after the change, Kitsu skips reloading the others. A
    playlist without the flag is internal, as for
    check_playlist_read_access.
    """
    return events.emit(
        event,
        {
            "playlist_id": playlist["id"],
            "for_client": bool(playlist.get("for_client")),
        },
        project_id=playlist.get("project_id"),
    )


def _apply_playlist_pagination(query, page, sort_by):
    """
    Apply the sort to the query, normalize the page, and apply the limit
    and the offset to the query.
    """
    query = query_utils.apply_sort_by(Playlist, query, sort_by)
    if page < 1:
        page = 1
    offset = (page - 1) * PLAYLISTS_PAGE_SIZE
    return query.limit(PLAYLISTS_PAGE_SIZE).offset(offset)


def all_playlists_for_project(
    project_id,
    for_client=False,
    page=1,
    sort_by="updated_at",
    task_type_id=None,
):
    """
    Return one page of the playlists of the given project, as the light
    dicts of build_playlist_dict.
    """
    result = []
    query = Playlist.query.filter(Playlist.project_id == project_id)
    if for_client:
        query = query.filter(Playlist.for_client)

    if task_type_id is not None and len(task_type_id) > 0:
        query = query.filter(Playlist.task_type_id == task_type_id)

    query = _apply_playlist_pagination(query, page, sort_by)
    query = query.options(defer(Playlist.shots)).add_columns(
        _FIRST_SHOT_PREVIEW_FILE_ID_SQL
    )
    for playlist, first_preview_file_id in query.all():
        result.append(
            build_playlist_dict(
                playlist, first_preview_file_id=first_preview_file_id
            )
        )
    return result


def all_playlists_for_episode(
    project_id,
    episode_id,
    for_client=False,
    page=1,
    sort_by="updated_at",
    task_type_id=None,
    for_entity=None,
):
    """
    Return one page of the playlists of the given episode, as the light
    dicts of build_playlist_dict. The "main" pseudo-episode lists the
    playlists without an episode that are not for all episodes. The "all"
    pseudo-episode lists the playlists of the full production, for all the
    entity types. If `for_entity` is given, it limits them to one type
    (Kitsu shows them as All assets and All shots).
    """
    result = []
    query = Playlist.query
    if for_client:
        query = query.filter(Playlist.for_client)

    if for_entity:
        query = query.filter(Playlist.for_entity == for_entity)

    if task_type_id is not None and len(task_type_id) > 0:
        query = query.filter(Playlist.task_type_id == task_type_id)

    if episode_id == "main":
        query = (
            query.filter(Playlist.episode_id == None)
            .filter(Playlist.project_id == project_id)
            .filter(
                or_(
                    Playlist.is_for_all.is_(None),
                    Playlist.is_for_all == False,
                )
            )
        )
    elif episode_id == "all":
        query = (
            query.filter(Playlist.episode_id == None)
            .filter(Playlist.project_id == project_id)
            .filter(Playlist.is_for_all == True)
        )
    else:
        query = query.filter(Playlist.episode_id == episode_id).filter(
            Playlist.project_id == project_id
        )

    query = _apply_playlist_pagination(query, page, sort_by)
    query = query.options(defer(Playlist.shots)).add_columns(
        _FIRST_SHOT_PREVIEW_FILE_ID_SQL
    )
    for playlist, first_preview_file_id in query.all():
        result.append(
            build_playlist_dict(
                playlist, first_preview_file_id=first_preview_file_id
            )
        )
    return result


def build_playlist_dict(
    playlist, first_preview_file_id=_FIRST_PREVIEW_FILE_ID_FROM_QUERY_UNSET
):
    """
    Build a dict with a simple version of the playlist. It has only the
    data that the list of playlists shows. The function does not change the
    playlist model. It uses only scalar attributes, so it does not
    serialize the shots JSON column, which can be large.
    """
    out = {"type": "Playlist"}
    for attr in _PLAYLIST_LIST_ATTRS:
        if hasattr(playlist, attr):
            out[attr] = fields.serialize_value(getattr(playlist, attr))
    if playlist.for_entity is None:
        out["for_entity"] = "shot"
    if first_preview_file_id is not _FIRST_PREVIEW_FILE_ID_FROM_QUERY_UNSET:
        if first_preview_file_id:
            out["first_preview_file_id"] = fields.serialize_value(
                first_preview_file_id
            )
    else:
        first_shot_preview_file_id = get_first_shot_preview_file_id(playlist)
        if first_shot_preview_file_id is not None:
            out["first_preview_file_id"] = first_shot_preview_file_id
    return out


def get_first_shot_preview_file_id(playlist):
    """
    Return the preview_file_id of the first shot, or None.
    """
    if not playlist.shots or not isinstance(playlist.shots, list):
        return None
    first = playlist.shots[0]
    return first.get("preview_file_id") if isinstance(first, dict) else None


def get_playlist_with_preview_file_revisions(
    playlist_id, with_annotations=True
):
    """
    Return the given playlist. The shot list has, for each shot, all the
    available previews.

    If with_annotations is False, the response does not include the
    annotation blobs. They are the heaviest part of a playlist, and the web
    client loads them when it needs them. Callers that cannot load them
    later (for example the shared guest player) keep the default. They get
    the annotations in the response.
    """
    # Load build_jobs eagerly to prevent N+1 queries when the function
    # builds the build_jobs list.
    playlist = (
        Playlist.query.options(joinedload(Playlist.build_jobs))
        .filter(Playlist.id == playlist_id)
        .first()
    )
    if playlist is None:
        raise PlaylistNotFoundException()
    playlist_dict = playlist.serialize()
    playlist_dict = _add_build_job_infos_to_playlist_dict(
        playlist, playlist_dict
    )

    if playlist_dict["shots"] is None:
        playlist_dict["shots"] = []
    playlist_dict, preview_file_map = set_preview_files_for_entities(
        playlist_dict, with_annotations=with_annotations
    )

    for shot in playlist_dict["shots"]:
        try:
            preview_file = preview_file_map.get(shot["preview_file_id"], None)
            if preview_file is not None:
                shot["preview_file_id"] = preview_file["id"]
                shot["preview_file_original_name"] = preview_file[
                    "original_name"
                ]
                shot["preview_file_extension"] = preview_file["extension"]
                shot["preview_file_revision"] = preview_file["revision"]
                shot["preview_file_width"] = preview_file["width"]
                shot["preview_file_height"] = preview_file["height"]
                shot["preview_file_duration"] = preview_file["duration"]
                shot["preview_file_status"] = preview_file["status"]
                shot["preview_file_task_id"] = preview_file["task_id"]
                shot["preview_file_previews"] = preview_file.get(
                    "previews", []
                )
                if with_annotations:
                    shot["preview_file_annotations"] = preview_file.get(
                        "annotations"
                    )
            else:
                del shot["preview_file_id"]
        except Exception as e:
            logger.warning(
                "Failed to enrich shot with preview file: shot_id=%s, error=%s",
                shot.get("id"),
                e,
            )
    return playlist_dict


def is_task_in_client_playlist(task):
    """
    Return True if a playlist for the clients shows a preview of the given
    task dict.
    """
    preview_file_ids = PreviewFile.query.with_entities(PreviewFile.id).filter(
        PreviewFile.task_id == task["id"]
    )
    is_shown = [
        Playlist.shots.contains([{"preview_file_id": str(preview_file_id)}])
        for (preview_file_id,) in preview_file_ids
    ]
    if not is_shown:
        return False
    query = Playlist.query.filter(
        Playlist.project_id == task["project_id"],
        Playlist.for_client.is_(True),
        or_(*is_shown),
    )
    return db.session.query(query.exists()).scalar()


def remove_hidden_task_types(playlist_dict):
    """
    Remove from each entry of the playlist dict the previews of the task
    types that are hidden from the clients. The task type that the entry
    shows stays: the studio chose to send it. Return the playlist dict.
    """
    hidden_ids = entities_service.get_client_hidden_task_type_ids(
        playlist_dict["project_id"]
    )
    for shot in playlist_dict["shots"] if hidden_ids else []:
        task_id = shot.get("preview_file_task_id")
        shot["preview_files"] = {
            task_type_id: previews
            for task_type_id, previews in dict(shot["preview_files"]).items()
            if task_type_id not in hidden_ids
            or any(preview["task_id"] == task_id for preview in previews)
        }
    return playlist_dict


def _add_build_job_infos_to_playlist_dict(playlist, playlist_dict):
    """
    Add the build jobs of the playlist to a playlist dict, newest first.
    Because of this, the client knows if a movie is available or if its
    build is not complete.
    """
    playlist_dict["build_jobs"] = []
    for build_job in reversed(playlist.build_jobs):
        playlist_dict["build_jobs"].append(build_job.present())
    return playlist_dict


def set_preview_files_for_entities(playlist_dict, with_annotations=True):
    """
    Get all the preview files of the entities of the given playlist. Add to
    each entity a dict with task type IDs as keys and preview lists as
    values. If the entity has no preview, the list is empty. Return the
    playlist dict and a map of the preview files by ID.

    The annotation blobs are included only if with_annotations is True. The
    web client does not include them, to keep the payload small. It loads
    them when it needs them.
    """
    entity_ids = []
    for entity in playlist_dict["shots"]:
        entity_id = (
            entity.get("id")
            or entity.get("shot_id")
            or entity.get("entity_id")
        )
        if entity_id:
            entity_ids.append(entity_id)
            entity.setdefault("id", entity_id)
    previews = {}
    preview_file_map = {}

    # Select scalar columns, not full PreviewFile ORM objects. A playlist can
    # have thousands of revisions, and the creation of so many ORM instances
    # took most of the query time. Also skip the heavy JSONB blobs `data`
    # (never used) and `annotations` (only if the caller asks for them). This
    # is the same as in get_entity_previews_by_task_type().
    preview_columns = [
        PreviewFile.id,
        PreviewFile.revision,
        PreviewFile.original_name,
        PreviewFile.extension,
        PreviewFile.width,
        PreviewFile.height,
        PreviewFile.duration,
        PreviewFile.status,
        PreviewFile.created_at,
        PreviewFile.task_id,
        Task.task_type_id,
        Task.entity_id,
    ]
    if with_annotations:
        preview_columns.append(PreviewFile.annotations)

    preview_rows = (
        PreviewFile.query.with_entities(*preview_columns)
        .join(Task)
        .join(TaskType)
        .filter(Task.entity_id.in_(entity_ids))
        .order_by(TaskType.priority.desc())
        .order_by(TaskType.name)
        .order_by(PreviewFile.revision.desc())
        .order_by(PreviewFile.position)
        .order_by(PreviewFile.created_at)
        .all()
    )

    for row in preview_rows:
        entity_id = str(row.entity_id)
        task_type_id = str(row.task_type_id)
        if entity_id not in previews:
            previews[entity_id] = {}

        if task_type_id not in previews[entity_id]:
            previews[entity_id][task_type_id] = []

        preview_file_id = str(row.id)

        light_preview_file = {
            "id": preview_file_id,
            "revision": row.revision,
            "original_name": row.original_name,
            "extension": row.extension,
            "width": row.width,
            "height": row.height,
            "duration": float(row.duration or 0),
            "status": fields.serialize_value(row.status),
            "created_at": fields.serialize_value(row.created_at),
            "task_id": str(row.task_id),
        }  # Do not add more fields: the responses must stay small
        if with_annotations:
            light_preview_file["annotations"] = row.annotations
        previews[entity_id][task_type_id].append(light_preview_file)
        preview_file_map[preview_file_id] = light_preview_file

    for entity_id in previews.keys():
        for task_type_id in previews[entity_id].keys():
            previews[entity_id][task_type_id] = mix_preview_file_revisions(
                previews[entity_id][task_type_id]
            )

    for entity in playlist_dict["shots"]:
        entity_id = entity.get("id")
        if entity_id and str(entity_id) in previews:
            entity["preview_files"] = previews[str(entity_id)]
        else:
            entity["preview_files"] = []

    # playlist_dict is already JSON-safe here:
    # - the top-level fields and shots came through playlist.serialize().
    # - build_jobs came through BuildJob.present().
    # - the function builds each preview file dict with serialized values.
    # A second serialize_value() pass on the full (large) structure only
    # walks and copies it again, for no result.
    return playlist_dict, preview_file_map


def get_entity_previews_by_task_type(entity_id, for_client=False):
    """
    Return all the preview files of the given entity, with their
    annotations, as a dict. The keys are task type IDs. The values are
    preview lists grouped by revision. If for_client is True, the previews
    that the studio rejected and the task types that are hidden from the
    clients are not in the dict.
    """
    return get_entities_previews_by_task_type(
        [entity_id], for_client=for_client
    ).get(str(entity_id), {})


def get_entities_previews_by_task_type(
    entity_ids, with_annotations=True, for_client=False
):
    """
    Return the preview files of the given entities in one query, as a dict
    with entity IDs as keys. Each value has the shape that
    get_entity_previews_by_task_type returns. An entity with no preview is
    not in the dict.
    """
    if len(entity_ids) == 0:
        return {}
    previews = {}
    task_entity_ids = {}
    # A NULL in their place leaves the annotations in the database.
    annotations_column = (
        PreviewFile.annotations if with_annotations else null()
    )
    query = (
        Task.query.filter(Task.entity_id.in_(entity_ids))
        .with_entities(
            Task.id,
            Task.entity_id,
            Task.task_type_id,
            PreviewFile.id,
            PreviewFile.revision,
            PreviewFile.position,
            PreviewFile.original_name,
            PreviewFile.extension,
            PreviewFile.width,
            PreviewFile.height,
            PreviewFile.duration,
            PreviewFile.status,
            annotations_column,
            PreviewFile.created_at,
            PreviewFile.task_id,
            PreviewFile.data,
        )
        .join(PreviewFile, Task.id == PreviewFile.task_id)
        .join(TaskType)
        .order_by(TaskType.priority.desc())
        .order_by(TaskType.name)
        .order_by(PreviewFile.revision.desc())
        .order_by(PreviewFile.created_at)
    )
    if for_client:
        query = query.filter(
            PreviewFile.validation_status != "rejected",
            entities_service.build_client_visible_task_filter(),
        )

    task_previews = {}
    for (
        task_id,
        task_entity_id,
        task_type_id,
        preview_file_id,
        preview_file_revision,
        preview_file_position,
        preview_file_original_name,
        preview_file_extension,
        preview_file_width,
        preview_file_height,
        preview_file_duration,
        preview_file_status,
        preview_file_annotations,
        preview_file_created_at,
        preview_file_task_id,
        preview_file_data,
    ) in query.all():
        task_id = str(task_id)
        if task_id not in task_previews:
            task_previews[task_id] = []
            task_entity_ids[task_id] = str(task_entity_id)
        data = preview_file_data or {}
        task_previews[task_id].append(
            fields.serialize_dict(
                {
                    "id": preview_file_id,
                    "revision": preview_file_revision,
                    "position": preview_file_position,
                    "original_name": preview_file_original_name,
                    "extension": preview_file_extension,
                    "width": preview_file_width,
                    "height": preview_file_height,
                    "duration": float(preview_file_duration or 0),
                    "status": preview_file_status,
                    **(
                        {"annotations": preview_file_annotations}
                        if with_annotations
                        else {}
                    ),
                    "created_at": preview_file_created_at,
                    "task_id": task_id,
                    "task_type_id": str(task_type_id),
                    "original_width": data.get("original_width"),
                    "original_height": data.get("original_height"),
                    "original_duration": data.get("original_duration"),
                    "original_file_size": data.get("original_file_size"),
                }
            )
        )

    for task_id in task_previews.keys():
        preview_files = task_previews[task_id]
        task_type_id = task_previews[task_id][0]["task_type_id"]

        if len(preview_files) > 0:
            preview_files = mix_preview_file_revisions(preview_files)
            entity_previews = previews.setdefault(task_entity_ids[task_id], {})
            entity_previews[task_type_id] = [
                {
                    "id": preview_file["id"],
                    "revision": preview_file["revision"],
                    "original_name": preview_file["original_name"],
                    "extension": preview_file["extension"],
                    "width": preview_file["width"],
                    "height": preview_file["height"],
                    "duration": preview_file["duration"],
                    "status": preview_file["status"],
                    **(
                        {"annotations": preview_file["annotations"]}
                        if with_annotations
                        else {}
                    ),
                    "previews": preview_file["previews"],
                    "created_at": preview_file["created_at"],
                    "task_id": preview_file["task_id"],
                    "original_width": preview_file.get("original_width"),
                    "original_height": preview_file.get("original_height"),
                    "original_duration": preview_file.get("original_duration"),
                    "original_file_size": preview_file.get(
                        "original_file_size"
                    ),
                }
                for preview_file in preview_files
            ]  # Do not add more fields: the responses must stay small
    return previews


def mix_preview_file_revisions(preview_files):
    """
    Group the preview files that have the same revision in one preview
    file. This preview file contains the other preview files.
    """
    revision_map = {}
    result = []
    for preview_file in preview_files:
        revision = preview_file["revision"]
        if revision not in revision_map:
            preview_file["previews"] = []
            revision_map[revision] = preview_file
            result.append(preview_file)
        else:
            parent_preview_file = revision_map[revision]
            parent_preview_file["previews"].append(preview_file)
    return result


def get_playlist_raw(playlist_id):
    """
    Return the given playlist as an active record.
    """
    return base_service.get_instance(
        Playlist, playlist_id, PlaylistNotFoundException
    )


def get_playlist(playlist_id):
    """
    Return the given playlist as a dict.
    """
    return get_playlist_raw(playlist_id).serialize()


def get_project_playlist(project_id, playlist_id):
    """
    Return the id, the project and the client flag of the given playlist,
    if it belongs to the given project. A read check needs only these
    values. The caller loads the shots after this call. The client gives
    the ID together with a project that it can access. If the playlist is
    in another project, or if the ID is not valid, the playlist is not
    found.
    """
    try:
        playlist = (
            Playlist.query.with_entities(Playlist.for_client)
            .filter(
                Playlist.id == playlist_id, Playlist.project_id == project_id
            )
            .first()
        )
    except StatementError:
        raise PlaylistNotFoundException()
    if playlist is None:
        raise PlaylistNotFoundException()
    return {
        "id": str(playlist_id),
        "project_id": str(project_id),
        "for_client": playlist.for_client,
    }


def add_entity_to_playlist(playlist_id, entity_id, preview_file_id=None):
    """
    Append one entity to the list of playlist shots. The rules are the same
    as in add_entities_to_playlist, which this function calls. A playlist
    entry is the couple (entity, preview). Because of this, you can add the
    same entity again with a different preview. If a call gives no
    preview, the entry gets the latest preview.
    """
    return add_entities_to_playlist(
        playlist_id,
        [{"entity_id": entity_id, "preview_file_id": preview_file_id}],
    )


def get_latest_preview_file_ids_for_entities(entity_ids, task_type_id=None):
    """
    Return a map of entity ID to the ID of its latest preview file. The
    latest preview file has the highest revision. If a revision has more than
    one, take the first position, as the preview of the task. If task_type_id
    is set, use only the preview files uploaded for this task type.
    """
    if not entity_ids:
        return {}
    query = (
        PreviewFile.query.join(Task, PreviewFile.task_id == Task.id)
        .filter(Task.entity_id.in_(entity_ids))
        .with_entities(PreviewFile.id, Task.entity_id)
        .order_by(
            Task.entity_id,
            PreviewFile.revision.desc(),
            PreviewFile.position,
            PreviewFile.created_at.desc(),
        )
    )
    if task_type_id is not None:
        query = query.filter(Task.task_type_id == task_type_id)
    latest = {}
    for preview_file_id, entity_id in query.all():
        entity_id_str = str(entity_id)
        if entity_id_str not in latest:
            latest[entity_id_str] = str(preview_file_id)
    return latest


def add_entities_to_playlist(playlist_id, entities):
    """
    Append many (entity, preview) couples to the list of playlist shots, in
    one atomic database write. A playlist entry is the couple (entity_id,
    preview_file_id). The same entity can occur many times with different
    previews, so the function skips only exact duplicate couples.

    If a couple has no preview_file_id, use the latest preview of the
    entity. This is the highest revision. If the playlist has a task type,
    use only the previews of this task type. Emit a playlist:add_entity
    event for each added couple. If the function cannot get the playlist
    lock, raise PlaylistLockTimeoutException.
    """
    couples = [
        (
            str(entity["entity_id"]),
            (
                str(entity["preview_file_id"])
                if entity.get("preview_file_id") is not None
                else None
            ),
        )
        for entity in entities
    ]
    with with_playlist_lock(
        playlist_id, timeout=30, wait_timeout=35
    ) as acquired:
        if not acquired:
            raise PlaylistLockTimeoutException(
                "Could not acquire the lock of this playlist"
            )
        playlist = get_playlist_raw(playlist_id)
        task_type_id = (
            str(playlist.task_type_id)
            if playlist.task_type_id is not None
            else None
        )
        entity_ids_to_resolve = [
            entity_id
            for entity_id, preview_file_id in couples
            if preview_file_id is None
        ]
        resolved_preview_ids = (
            get_latest_preview_file_ids_for_entities(
                entity_ids_to_resolve, task_type_id
            )
            if entity_ids_to_resolve
            else {}
        )
        shots = list(playlist.shots or [])
        present_couples = {
            (shot.get("entity_id"), shot.get("preview_file_id"))
            for shot in shots
        }
        added_shots = []
        for entity_id, preview_file_id in couples:
            if preview_file_id is None:
                preview_file_id = resolved_preview_ids.get(entity_id)
            couple = (entity_id, preview_file_id)
            if couple not in present_couples:
                shot = {"entity_id": entity_id}
                if preview_file_id is not None:
                    shot["preview_file_id"] = preview_file_id
                shots.append(shot)
                present_couples.add(couple)
                added_shots.append(shot)
        if added_shots:
            playlist.update({"shots": shots})
        playlist_dict = playlist.serialize()

    for shot in added_shots:
        events.emit(
            "playlist:add_entity",
            {
                "playlist_id": playlist_dict["id"],
                "entity_id": shot["entity_id"],
                "preview_file_id": shot.get("preview_file_id"),
            },
            project_id=playlist_dict["project_id"],
        )
    return playlist_dict


def playlist_previews(shots, only_movies=False):
    """
    Return the preview ID and extension for all the given shots. Use one
    batch query, not N queries (this prevents N+1 queries).
    """
    preview_file_ids = []
    for entity in shots:
        if not isinstance(entity, dict):
            continue
        pf_id = entity.get("preview_file_id")
        if pf_id is not None and len(str(pf_id).strip()) > 0:
            preview_file_ids.append(str(pf_id))
    if not preview_file_ids:
        return []

    preview_rows = (
        PreviewFile.query.with_entities(PreviewFile.id, PreviewFile.extension)
        .filter(PreviewFile.id.in_(preview_file_ids))
        .all()
    )
    id_to_preview = {
        str(pf_id): {"id": str(pf_id), "extension": ext}
        for pf_id, ext in preview_rows
    }

    # Keep the order of the shots and apply the only_movies filter.
    result = []
    for entity in shots:
        if not isinstance(entity, dict):
            continue
        pf_id = entity.get("preview_file_id")
        if not pf_id:
            continue
        preview = id_to_preview.get(str(pf_id))
        if preview is None:
            continue
        if only_movies and preview["extension"] != "mp4":
            continue
        result.append(preview)
    return result


def get_playlists_for_project(project_id, page=0):
    """
    Return the playlists of the given project with their relations. The
    pagination is the same as in query_utils.get_paginated_results.
    """
    query = Playlist.query.filter(Playlist.project_id == project_id)
    return query_utils.get_paginated_results(query, page, relations=True)


def generate_temp_playlist(task_ids, sort=True, annotated_task_ids=()):
    """
    Make the data structure of a playlist for the given list of tasks. It
    does not save anything. It makes a temporary playlist that shows a
    quick preview of many shots.

    The entries come without annotations, except those of the tasks in
    annotated_task_ids.
    """
    if len(task_ids) == 0:
        return []

    task = tasks_service.get_task(task_ids[0])
    for_entity = entities_service.get_for_entity_from_task(task)
    task_type_links = projects_service.get_task_type_links(
        task["project_id"], for_entity
    )
    entities = generate_playlisted_entities_from_tasks(
        task_ids, task_type_links, annotated_task_ids
    )
    if not sort:
        return entities
    # Each entry has the full key set (empty if it does not apply).
    # Because of this, one composite key sorts shots by sequence, edits by
    # episode and assets by type. A check of one key at a time selected
    # episode_name for shots, and the sequence order was lost.
    return sorted(
        entities,
        key=itemgetter(
            "episode_name", "sequence_name", "asset_type_name", "name"
        ),
    )


def get_playlist_task_id_for_entity(entity_id):
    """
    Return the task that makes the playlist entry for the given entity:
    the task with the most recent review among the tasks that have a
    preview. If no task of the entity has a preview, return None.
    """
    task = (
        Task.query.filter(Task.entity_id == entity_id)
        .filter(Task.last_preview_file_id.isnot(None))
        .order_by(Task.last_comment_date.desc())
        .first()
    )
    return str(task.id) if task is not None else None


def generate_playlisted_entities_from_tasks(
    task_ids, task_type_links, annotated_task_ids=()
):
    """
    Make the playlist entries of the given tasks, in their order. It does not
    save anything. The entries come without annotations, except those of the
    tasks in annotated_task_ids.

    The tasks, their entities, the parents and the previews load in a few
    queries for the whole list: with one lookup per task, a large selection
    sent thousands of queries and cache reads.
    """
    annotated_task_ids = {str(task_id) for task_id in annotated_task_ids}
    Parent = aliased(Entity)
    rows = {
        str(row.task_id): row
        for row in Task.query.filter(Task.id.in_(task_ids))
        .join(Entity, Entity.id == Task.entity_id)
        .join(EntityType, EntityType.id == Entity.entity_type_id)
        .outerjoin(Parent, Parent.id == Entity.parent_id)
        .with_entities(
            Task.id.label("task_id"),
            Task.task_type_id,
            Entity.id.label("entity_id"),
            Entity.name.label("entity_name"),
            Entity.entity_type_id,
            EntityType.name.label("entity_type_name"),
            Parent.id.label("parent_id"),
            Parent.name.label("parent_name"),
        )
    }
    previews = {
        with_annotations: get_entities_previews_by_task_type(
            {
                str(row.entity_id)
                for task_id, row in rows.items()
                if (task_id in annotated_task_ids) == with_annotations
            },
            with_annotations=with_annotations,
        )
        for with_annotations in (False, True)
    }
    shot_type_id = entity_types_service.get_shot_type()["id"]
    episode_type_id = entity_types_service.get_episode_type()["id"]
    episode_child_type_ids = (
        entity_types_service.get_sequence_type()["id"],
        entity_types_service.get_edit_type()["id"],
    )

    entries = []
    for task_id in map(str, task_ids):
        row = rows.get(task_id)
        if row is None:
            raise TaskNotFoundException()
        entity_type_id = str(row.entity_type_id)
        parent_id = str(row.parent_id) if row.parent_id else ""
        parent_name = row.parent_name or ""
        if entity_type_id == shot_type_id:
            extra = {"sequence_id": parent_id, "sequence_name": parent_name}
        elif entity_type_id in episode_child_type_ids:
            extra = {"episode_id": parent_id, "episode_name": parent_name}
        elif entity_type_id == episode_type_id:
            parent_name = ""
            extra = {}
        else:
            parent_name = row.entity_type_name
            extra = {
                "asset_type_id": entity_type_id,
                "asset_type_name": row.entity_type_name,
            }
        entry = _build_playlisted_entity(
            {"id": str(row.entity_id), "name": row.entity_name},
            task_id,
            parent_name=parent_name,
            **extra,
        )
        with_annotations = task_id in annotated_task_ids
        _set_playlisted_entity_preview(
            entry,
            previews[with_annotations].get(str(row.entity_id), {}),
            str(row.task_type_id),
            task_type_links,
            with_annotations,
        )
        entries.append(entry)
    return entries


def _set_playlisted_entity_preview(
    entry, preview_files, task_type_id, task_type_links, with_annotations
):
    """
    Add to the playlist entry the preview files of its entity, and the
    fields of the preview it shows: the last preview of the task type of the
    task, else of the first task type of the project that has one.
    """
    preview_file = None
    if task_type_id in preview_files and len(preview_files[task_type_id]) > 0:
        preview_file = preview_files[task_type_id][0]

    if preview_file is None and len(preview_files.keys()) > 0:
        available_task_types = [
            link["task_type_id"]
            for link in task_type_links
            if link["task_type_id"] in preview_files
        ]
        if len(available_task_types) > 0:
            task_type_id = available_task_types[0]
            preview_file = preview_files[task_type_id][0]

    if preview_file is not None:
        entry.update(
            {
                "preview_file_id": preview_file["id"],
                "preview_file_original_name": preview_file["original_name"],
                "preview_file_extension": preview_file["extension"],
                "preview_file_width": preview_file["width"],
                "preview_file_height": preview_file["height"],
                "preview_file_duration": preview_file["duration"],
                "preview_file_revision": preview_file["revision"],
                "preview_file_status": preview_file["status"],
                "preview_file_previews": preview_file["previews"],
            }
        )
        if with_annotations:
            entry["preview_file_annotations"] = (
                preview_file["annotations"] or []
            )
    entry["preview_files"] = preview_files


def _build_playlisted_entity(entity, task_id, parent_name="", **extra):
    """
    Build a playlist entry with the full key set, for all kinds of entity.
    Because of this, a consumer can read episode_id or sequence_name on all
    entries. It does not have to know which builder made the entry. The
    keys that do not apply stay empty, and the clients read them as
    absent.
    """
    entry = {
        "id": entity["id"],
        "name": entity["name"],
        "preview_file_task_id": task_id,
        "parent_name": parent_name,
        "episode_id": "",
        "episode_name": "",
        "sequence_id": "",
        "sequence_name": "",
        "asset_type_id": "",
        "asset_type_name": "",
    }
    entry.update(extra)
    return entry
