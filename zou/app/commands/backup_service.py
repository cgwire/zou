import gzip
import logging
import os
import subprocess

from flask_fs.backends.local import LocalBackend

from zou.app import config
from zou.app.exceptions import BackupFailedException
from zou.app.models.organisation import Organisation
from zou.app.models.person import Person
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import Project
from zou.app.stores import file_store
from zou.app.utils import date_helpers

logger = logging.getLogger(__name__)


preview_folder = config.PREVIEW_FOLDER
local_picture = LocalBackend(
    "local", {"root": os.path.join(preview_folder, "pictures")}
)
local_movie = LocalBackend(
    "local", {"root": os.path.join(preview_folder, "movies")}
)
local_file = LocalBackend(
    "local", {"root": os.path.join(preview_folder, "files")}
)


def generate_db_backup(host, port, user, password, database, filename):
    """
    Write a gzipped Postgres dump of the database to ``filename`` and
    return the file name.

    Raises BackupFailedException when pg_dump exits non-zero: whatever it
    wrote before failing is a truncated dump, and returning the file name
    would advertise a backup that cannot be restored.
    """
    cmd = ["pg_dump", "-h", host, "-p", port, "-U", user, database]
    with gzip.open(filename, "wb") as f:
        popen = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            universal_newlines=True,
            env={"PGPASSWORD": password},
        )

        for stdout_line in iter(popen.stdout.readline, ""):
            f.write(stdout_line.encode("utf-8"))

        popen.stdout.close()
        return_code = popen.wait()

    if return_code != 0:
        raise BackupFailedException(
            f"pg_dump exited with code {return_code} while dumping "
            f"{database}, {filename} is incomplete."
        )
    return filename


def store_db_backup(filename, path):
    """
    Store the file at ``path`` in the files bucket under the `dbbackup`
    prefix, with ``filename`` as key.
    """
    from zou.app import app

    with app.app_context():
        file_store.add_file("dbbackup", filename, path)


def upload_preview_files_to_storage(days=None):
    """
    Upload the thumbnail, original and preview files of the preview
    entries to object storage, restricted to the ones updated in the last
    *days* when set.
    """
    query = PreviewFile.query
    if days is not None:
        limit_date = date_helpers.get_date_from_now(int(days))
        query = query.filter(PreviewFile.updated_at >= limit_date)

    for preview_file in query.yield_per(500):
        upload_preview(preview_file)


def upload_entity_thumbnail(entity):
    """
    Upload thumbnail file for given entity to object storage.
    """
    local = LocalBackend(
        "local", {"root": os.path.join(preview_folder, "pictures")}
    )

    file_path = local.path("thumbnails-" + str(entity.id))
    if entity.has_avatar:
        file_store.add_picture("thumbnails", str(entity.id), file_path)
        logger.info(f"{file_path} uploaded")


def upload_preview(preview_file):
    """
    Upload the files of given preview entry (preview file, original and
    thumbnails) that exist locally and are not in the object storage yet.
    """
    logger.info(f"upload preview {preview_file.id} ({preview_file.extension})")

    local_picture = LocalBackend(
        "local", {"root": os.path.join(preview_folder, "pictures")}
    )
    local_movie = LocalBackend(
        "local", {"root": os.path.join(preview_folder, "movies")}
    )
    local_file = LocalBackend(
        "local", {"root": os.path.join(preview_folder, "files")}
    )

    is_movie = preview_file.extension == "mp4"
    is_picture = preview_file.extension == "png"
    is_file = not is_movie and not is_picture

    preview_file_id = str(preview_file.id)
    file_key = f"previews-{preview_file_id}"
    if is_picture:
        file_path = local_picture.path(file_key)
        ul_func = file_store.add_picture
        exists_func = file_store.exists_picture
    elif is_movie:
        file_path = local_movie.path(file_key)
        ul_func = file_store.add_movie
        exists_func = file_store.exists_movie
    elif is_file:
        file_path = local_file.path(file_key)
        ul_func = file_store.add_file
        exists_func = file_store.exists_file

    if is_movie or is_picture:
        for prefix in ["thumbnails", "thumbnails-square", "original"]:
            pic_file_path = local_picture.path(f"{prefix}-{preview_file.id!s}")
            if os.path.exists(pic_file_path) and not file_store.exists_picture(
                prefix, preview_file_id
            ):
                file_store.add_picture(prefix, preview_file_id, pic_file_path)

    prefix = "previews"
    if os.path.exists(file_path) and not exists_func(prefix, preview_file_id):
        ul_func(prefix, preview_file_id, file_path)
    logger.info(f"{file_path} uploaded")


def upload_entity_thumbnails_to_storage(days=None):
    """
    Upload all thumbnail files for non preview entries to object storage.
    """
    upload_entity_thumbnails(Project, days)
    upload_entity_thumbnails(Organisation, days)
    upload_entity_thumbnails(Person, days)


def upload_entity_thumbnails(model, days=None):
    """
    Upload the thumbnails of every row of given model to object storage,
    restricted to the ones updated in the last *days* when set.
    """
    query = model.query
    if days is not None:
        limit_date = date_helpers.get_date_from_now(int(days))
        query = query.filter(model.updated_at >= limit_date)

    for entity in query.all():
        upload_entity_thumbnail(entity)
