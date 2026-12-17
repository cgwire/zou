import dataclasses
import logging
import os
from collections import Counter
from typing import Optional

import redis
from sqlalchemy.orm import aliased
from sqlalchemy.orm.exc import ObjectDeletedError

from zou.app import config
from zou.app.exceptions import (
    EpisodeNotFoundException,
    JobQueueDisabledException,
    ProjectNotFoundException,
)
from zou.app.models.entity import Entity
from zou.app.models.preview_file import PreviewFile
from zou.app.models.preview_file_storage_state import PreviewFileStorageState
from zou.app.models.project import Project
from zou.app.models.project_status import ProjectStatus
from zou.app.models.task import Task
from zou.app.services import (
    entity_types_service,
    files_service,
    preview_file_states_service,
    preview_files_service,
    projects_service,
    shots_service,
    stored_files_service,
)
from zou.app.stores import config_store, file_store, queue_store, redis_client
from zou.app.utils import (
    fields,
    flask_utils,
    fs,
    remote_job,
    thumbnail as thumbnail_utils,
)
from zou.app.utils.progress import NullProgress
from zou.utils import movie

logger = logging.getLogger(__name__)

REMOTE_TILE_VERSION = 1
# Seconds before a missing tile sheet is built again for the same movie.
TILE_RETRY_DELAY = 3600
# The local tile build holds this lock while it runs. Thus only one
# ffmpeg decode runs at a time near the API.
LOCAL_TILE_BUILD_LOCK_KEY = "tile-build:local"


def _get_preview_files_to_reset(extension):
    """
    Return the usable preview files of open projects with the given
    extension. Their metadata can be read again from the storage.
    """
    return (
        PreviewFile.query.join(Task)
        .join(Project)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .filter(ProjectStatus.name.in_(("Active", "open", "Open")))
        .filter(PreviewFile.status.not_in(("broken", "missing", "processing")))
        .filter(PreviewFile.extension == extension)
    )


def reset_movie_files_metadata():
    """
    Calculate again the width, height, file size and duration of the mp4
    previews of open projects from the stored movies. Save the values.
    """
    for preview_file in _get_preview_files_to_reset("mp4"):
        try:
            preview_file_path = preview_files_service.locate_stored_movie(
                {
                    "id": str(preview_file.id),
                    "extension": "mp4",
                    "data": files_service.get_preview_file_data(preview_file),
                }
            )
            file_size = os.path.getsize(preview_file_path)
            width, height = movie.get_movie_size(preview_file_path)
            duration = float(movie.get_movie_duration(preview_file_path))
            preview_files_service.update_loaded_preview_file(
                preview_file,
                {
                    "width": width,
                    "height": height,
                    "file_size": file_size,
                    "duration": duration,
                },
            )
            logger.info(
                f"Size information stored for preview file {preview_file.id}",
            )
        except Exception as e:
            logger.warning(
                f"Failed to store information for preview file {preview_file.id}: {e}"
            )


def reset_picture_files_metadata():
    """
    Calculate again the width, height and file size of the png previews
    of open projects from the stored pictures. Save the values.
    """
    for preview_file in _get_preview_files_to_reset("png"):
        try:
            preview_file_path = fs.get_file_path_and_file(
                config,
                file_store.get_local_picture_path,
                file_store.open_picture,
                "original",
                str(preview_file.id),
                "png",
            )
            width, height = thumbnail_utils.get_dimensions(preview_file_path)
            file_size = os.path.getsize(preview_file_path)
            preview_files_service.update_loaded_preview_file(
                preview_file,
                {
                    "width": width,
                    "height": height,
                    "file_size": file_size,
                },
            )
            logger.info(
                f"Size information stored for preview file {preview_file.id}",
            )
        except Exception as e:
            logger.warning(
                f"Failed to store information for preview file {preview_file.id}: {e}"
            )


def _build_preview_extra_query(
    project=None,
    entity_id=None,
    episodes=None,
    only_shots=False,
    only_assets=False,
    extensions=("mp4", "png"),
):
    """
    Return a query of the ready previews of the open projects that the
    preview extra commands use. Filter it on project, entity, episodes and
    entity kind.
    """
    if episodes is None:
        episodes = []
    query = (
        PreviewFile.query.join(Task)
        .join(Entity)
        .join(Project)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .filter(ProjectStatus.name.in_(("Active", "open", "Open")))
        .filter(PreviewFile.status.not_in(("broken", "missing", "processing")))
        .filter(PreviewFile.extension.in_(extensions))
    )
    project_id = None
    if project is not None:
        try:
            project_id = projects_service.get_project_by_name(project)["id"]
        except ProjectNotFoundException:
            project_id = projects_service.get_project(project)["id"]
        query = query.filter(Project.id == project_id)

    if entity_id is not None:
        query = query.filter(Task.entity_id == entity_id)

    if episodes:
        get_episode_by_name = project is not None
        episode_ids = []
        for episode in episodes:
            try:
                episode_id = shots_service.get_episode(episode)["id"]
            except EpisodeNotFoundException as e:
                if get_episode_by_name:
                    episode_id = shots_service.get_episode_by_name(
                        project_id, episode
                    )["id"]
                else:
                    raise e
            episode_ids.append(episode_id)
        Sequence = aliased(Entity)
        query = query.join(Sequence, Sequence.id == Entity.parent_id).filter(
            Sequence.parent_id.in_(episode_ids)
        )
    if only_shots:
        query = query.filter(
            Entity.entity_type_id == entity_types_service.get_shot_type()["id"]
        )
    elif only_assets:
        query = query.filter(
            Entity.entity_type_id.not_in(
                entity_types_service.get_temporal_type_ids()
            )
        )
    return query


def queue_missing_tiles(
    project=None,
    entity_id=None,
    episodes=None,
    only_shots=False,
    only_assets=False,
    limit=None,
    force=False,
    progress=None,
):
    """
    Queue the tile build of the movies that have no tile, with one job for
    each movie. If a tile job is configured, the job runs on Nomad. If
    not, it runs on this host. The command does not decode and does not
    wait for the builds.

    The query does not include the movies with a recorded stored tile. For
    the other known movies, the recorded state gives the answer. Each
    remaining movie costs one storage round trip, and the answer is
    recorded. If a movie had an attempt in the last hour, skip it, unless
    force is set. The limit is the maximum number of queued jobs, newest
    movies first. Return the counts for each outcome. If the job queue is
    off, raise JobQueueDisabledException.
    """
    if not config.ENABLE_JOB_QUEUE:
        raise JobQueueDisabledException(
            "No job queue: tiles cannot be built in the background. "
            "Use --with-tiles to build them in this command instead."
        )
    query = _build_preview_extra_query(
        project=project,
        entity_id=entity_id,
        episodes=episodes,
        only_shots=only_shots,
        only_assets=only_assets,
        extensions=("mp4",),
    )
    bucket, prefix = preview_file_states_service.TILE
    stored_tile = PreviewFileStorageState.query.filter(
        PreviewFileStorageState.preview_file_id == PreviewFile.id,
        PreviewFileStorageState.bucket == bucket,
        PreviewFileStorageState.prefix == prefix,
        PreviewFileStorageState.state == preview_file_states_service.OK,
    ).exists()
    query = query.filter(~stored_tile).order_by(
        PreviewFile.created_at.desc(), PreviewFile.id
    )

    progress = progress or NullProgress()
    summary = Counter()
    preview_files = query.all()
    progress.start(len(preview_files))
    try:
        for preview_file in preview_files:
            if limit is not None and summary["queued"] >= limit:
                break
            _queue_missing_tile(preview_file, summary, force)
            progress.advance()
    finally:
        progress.stop()
    return summary


def _queue_missing_tile(preview_file, summary, force):
    """
    Queue the tile build of one movie, and count the outcome.
    """
    try:
        preview_file_id = str(preview_file.id)
    except ObjectDeletedError:
        return
    summary["checked"] += 1
    stored = _has_stored_tile(preview_file_id)
    if stored is None:
        summary["storage_errors"] += 1
        return
    if stored:
        summary["stored"] += 1
        return
    if force:
        _tile_store().delete(_tile_attempt_key(preview_file_id))
    if generate_tile_later(preview_file_id):
        summary["queued"] += 1
    else:
        summary["recently_attempted"] += 1


def _has_stored_tile(preview_file_id):
    """
    Return True if the tile of a movie is stored. Use the recorded state
    if there is one. If not, ask the storage. If the storage did not
    answer, return None: a transient failure does not record or queue.
    """
    states = preview_file_states_service.get_file_states(preview_file_id)
    state = preview_file_states_service.get_state(states, "pictures", "tiles")
    if state is not None:
        return state == preview_file_states_service.OK
    probed = preview_file_states_service.probe_file_states(
        preview_file_id, "mp4", files=[preview_file_states_service.TILE]
    )
    if not probed:
        return None
    preview_file_states_service.record_file_states(preview_file_id, probed)
    return (
        probed[preview_file_states_service.TILE]
        == preview_file_states_service.OK
    )


@dataclasses.dataclass
class PreviewExtraOptions:
    """
    The previews that generate_preview_extra selects (project, entity_id,
    episodes, only_shots, only_assets) and the extras that it builds
    (with_tiles, with_metadata, with_thumbnails).
    """

    project: Optional[str] = None
    entity_id: Optional[str] = None
    episodes: Optional[list] = None
    only_shots: bool = False
    only_assets: bool = False
    with_tiles: bool = False
    with_metadata: bool = False
    with_thumbnails: bool = False
    force_regenerate_tiles: bool = False


def generate_preview_extra(options=None, progress=None):
    """
    Process the mp4 and png previews of open projects that are not
    broken, missing or processing. For each preview, do these steps:
    - build the tiles (options.with_tiles)
    - calculate the size data again (options.with_metadata)
    - build the thumbnails (options.with_thumbnails).
    Return the number of previews found.
    """
    options = options or PreviewExtraOptions()
    progress = progress or NullProgress()
    logger.info("Generating preview extras...")
    query = _build_preview_extra_query(
        project=options.project,
        entity_id=options.entity_id,
        episodes=options.episodes,
        only_shots=options.only_shots,
        only_assets=options.only_assets,
    )

    total = query.count()
    logger.info(f"{total} previews found.")
    progress.start(total)
    for index, preview_file in enumerate(query.all()):
        try:
            preview_file_id = str(preview_file.id)
        except ObjectDeletedError:
            progress.advance()
            continue
        if preview_file.extension == "mp4":
            prefixes = preview_files_service.get_stored_movie_prefixes(
                {"data": files_service.get_preview_file_data(preview_file)}
            )
        else:
            prefixes = ["original"]
        if config.FS_BACKEND != "local":
            preview_file_already_in_cache = any(
                os.path.isfile(
                    os.path.join(
                        config.TMP_DIR,
                        f"cache-{prefix}-{preview_file_id}"
                        f".{preview_file.extension}",
                    )
                )
                for prefix in prefixes
            )
        try:
            preview_file_path = None
            if preview_file.extension == "mp4":
                try:
                    preview_file_path = (
                        preview_files_service.locate_stored_movie(
                            {
                                "id": preview_file_id,
                                "data": files_service.get_preview_file_data(
                                    preview_file
                                ),
                            }
                        )
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to get preview file {preview_file_id}: {e}."
                    )
            else:
                preview_file_path = (
                    preview_files_service.retrieve_preview_file(
                        config, file_store, "original", preview_file
                    )
                )
            if options.with_tiles:
                preview_files_service.generate_tiles(
                    file_store,
                    preview_file,
                    preview_file_path,
                    total,
                    index + 1,
                    force=options.force_regenerate_tiles,
                )
            if options.with_metadata:
                _reset_preview_file_metadata(
                    preview_file, preview_file_path, total, index + 1
                )
            if options.with_thumbnails:
                preview_files_service.generate_thumbnails(
                    preview_file, preview_file_path, total, index + 1
                )
        finally:
            if (
                config.FS_BACKEND != "local"
                and not preview_file_already_in_cache
            ):
                try:
                    if preview_file_path is not None:
                        os.remove(preview_file_path)
                except OSError:
                    pass
        progress.advance()

    progress.stop()
    logger.info("Extra information generated.")
    return total


def generate_tile_later(preview_file_id):
    """
    Build the missing tile sheet of a movie on the job queue. If there is
    no queue, do nothing: the web process does not run ffmpeg. Do not
    repeat an attempt that started less than an hour ago, if it runs or
    if it failed. A Redis key records the attempt. All processes share
    this key, and it stays after a reboot. Thus a movie that ffmpeg
    cannot tile does not cost a job for each hover on the progress bar.
    Return True if a job is queued.
    """
    if not config.ENABLE_JOB_QUEUE:
        return False
    try:
        is_first_attempt = _tile_store().set(
            _tile_attempt_key(preview_file_id),
            1,
            nx=True,
            ex=TILE_RETRY_DELAY,
        )
    except redis.RedisError:
        return False
    if not is_first_attempt:
        return False
    queue_store.job_queue.enqueue(
        generate_missing_tile,
        args=(preview_file_id,),
        job_timeout=config.JOB_QUEUE_TIMEOUT,
    )
    return True


def is_remote_tile_enabled():
    """
    Return True if a remote worker builds the tile sheets. This occurs if
    the job queue is set to remote and a Nomad tile job is configured.
    """
    return (
        config.ENABLE_JOB_QUEUE_REMOTE
        and len(config_store.get_nomad_tile_job()) > 0
    )


def generate_missing_tile(preview_file_id):
    """
    Build and store the tile sheet of a ready movie that has no tile. If
    a tile job is configured, use Nomad. If not, build it locally. This
    function is a job, thus it runs in its own app context.
    """
    with flask_utils.app_context():
        preview_file = files_service.get_preview_file(preview_file_id)
        if (
            preview_file["extension"] != "mp4"
            or preview_file["status"] != "ready"
        ):
            return False
        preview_file_raw = files_service.get_preview_file_raw(preview_file_id)
        if is_remote_tile_enabled():
            return _run_remote_tile_job(preview_file_raw)
        return _generate_missing_tile_locally(preview_file_raw)


def _run_remote_tile_job(preview_file):
    """
    Give the tile build to the Nomad runner and wait for it. The runner
    tries the recorded prefixes first, then the others. Record the tile
    in the stored file registry before the job. Record its storage state
    after the job.
    """
    recorded_prefixes = files_service.get_preview_file_data(preview_file).get(
        files_service.MOVIE_PREFIXES_KEY
    )
    params = {
        "version": str(REMOTE_TILE_VERSION),
        "preview_file_id": str(preview_file.id),
        "movie_prefixes": recorded_prefixes or [],
    }
    # A Nomad dispatch error or a timeout is transient: do not change the
    # tile state and do not record a failure. Only a job that completed
    # without the tile counts as failed, below.
    stored_files_service.record_remote_writes(
        [(*preview_file_states_service.TILE, str(preview_file.id))]
    )
    result = remote_job.run_job(
        config, config_store.get_nomad_tile_job(), params
    )
    probed = preview_file_states_service.probe_file_states(
        preview_file.id, "mp4", files=[preview_file_states_service.TILE]
    )
    preview_file_states_service.record_file_states(
        preview_file.id,
        preview_file_states_service.fail_missing(
            probed, [preview_file_states_service.TILE]
        ),
    )
    return result


def _generate_missing_tile_locally(preview_file):
    """
    Build the tile sheet on this host, one movie at a time. If another
    build runs, stop and forget the attempt. The next 404 queues it again.
    Thus the decodes do not accumulate on the API cores.
    """
    store = _tile_store()
    # Use a plain SET NX, not the Lock of redis-py. Its release runs a Lua
    # script, and the fakeredis of the tests does not support Lua scripts.
    token = fields.gen_uuid().hex
    if not store.set(
        LOCAL_TILE_BUILD_LOCK_KEY,
        token,
        nx=True,
        ex=config.JOB_QUEUE_TIMEOUT,
    ):
        store.delete(_tile_attempt_key(preview_file.id))
        return False
    try:
        movie_path = preview_files_service.retrieve_stored_movie(preview_file)
        if movie_path is None:
            return False
        preview_files_service.generate_tiles(
            file_store, preview_file, movie_path, 1, 1
        )
        return True
    finally:
        # Release the lock only if it is still ours. After it expired,
        # another build can have it.
        if store.get(LOCAL_TILE_BUILD_LOCK_KEY) == token:
            store.delete(LOCAL_TILE_BUILD_LOCK_KEY)


def _tile_store():
    return redis_client.get_client(config.KV_JOB_DB_INDEX)


def _tile_attempt_key(preview_file_id):
    return f"tile-attempt:{preview_file_id}"


def _reset_preview_file_metadata(
    preview_file, preview_file_path, total, index
):
    """
    Calculate again the width, height, duration and file size of one
    preview from the file on disk.
    """
    try:
        if preview_file.extension == "mp4":
            width, height = movie.get_movie_size(preview_file_path)
        else:
            width, height = thumbnail_utils.get_dimensions(preview_file_path)
        file_size = os.path.getsize(preview_file_path)
        duration = (
            float(movie.get_movie_duration(preview_file_path))
            if preview_file.extension == "mp4"
            else None
        )
        preview_files_service.update_loaded_preview_file(
            preview_file,
            {
                "width": width,
                "height": height,
                "file_size": file_size,
                "duration": duration,
            },
        )
        logger.info(
            f"{index:0{len(str(total))}}/{total} Size information stored for {preview_file.id}.",
        )
    except Exception as e:
        logger.warning(
            f"Failed to store information for preview file {preview_file.id}: {e}.",
        )
