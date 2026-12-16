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
from zou.app.services import files_service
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

# The pictures that Zou makes for a preview, movie or picture.
PICTURE_PREFIXES = [
    "thumbnails",
    "thumbnails-square",
    "original",
    "previews",
    "tiles",
]


def generate_db_backup(host, port, user, password, database, filename):
    """
    Write a gzipped Postgres dump of the database to ``filename`` and
    return the file name.

    If pg_dump exits with a non-zero code, raise BackupFailedException.
    The data that pg_dump wrote before a failure is a truncated dump that
    you cannot restore, so the function removes the file.
    """
    cmd = ["pg_dump", "-h", host, "-p", port, "-U", user, database]
    try:
        with gzip.open(filename, "wb") as f:
            popen = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                universal_newlines=True,
                # Keep PATH, and the PG* variables such as PGSSLMODE.
                env={**os.environ, "PGPASSWORD": password},
            )

            for stdout_line in iter(popen.stdout.readline, ""):
                f.write(stdout_line.encode("utf-8"))

            popen.stdout.close()
            return_code = popen.wait()

        if return_code != 0:
            raise BackupFailedException(
                f"pg_dump exited with code {return_code} while dumping "
                f"{database}."
            )
    except Exception:
        if os.path.exists(filename):
            os.remove(filename)
        raise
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
    Upload all the files of the preview entries to object storage. At the
    end, log how many entries have no local file. If *days* is set, upload
    only the entries updated in the last *days* days.
    """
    query = PreviewFile.query
    if days is not None:
        limit_date = date_helpers.get_date_from_now(int(days))
        query = query.filter(PreviewFile.updated_at >= limit_date)

    nb_missing = 0
    for preview_file in query.yield_per(500):
        if not upload_preview(preview_file):
            nb_missing += 1
    if nb_missing > 0:
        logger.warning(f"{nb_missing} previews have no local file.")


def upload_entity_thumbnail(entity):
    """
    Upload the thumbnail file of the given entity to object storage. If the
    file does not exist locally, log it and go on.
    """
    if not entity.has_avatar:
        return
    file_path = local_picture.path("thumbnails-" + str(entity.id))
    if not os.path.exists(file_path):
        logger.warning(f"{file_path} is missing")
        return
    file_store.add_picture("thumbnails", str(entity.id), file_path)
    logger.info(f"{file_path} uploaded")


def upload_preview(preview_file):
    """
    Upload the files of the given preview entry (preview file, original,
    thumbnails, tiles and movie versions) that exist locally and are not in
    the object storage yet. If no file exists locally, return False.
    """
    logger.info(f"upload preview {preview_file.id} ({preview_file.extension})")

    pictures = [
        (
            prefix,
            local_picture,
            file_store.exists_picture,
            file_store.add_picture,
        )
        for prefix in PICTURE_PREFIXES
    ]
    if preview_file.extension == "mp4":
        variants = pictures + [
            (
                prefix,
                local_movie,
                file_store.exists_movie,
                file_store.add_movie,
            )
            for prefix in files_service.MOVIE_PREFIXES
        ]
    elif preview_file.extension == "png":
        variants = pictures
    else:
        variants = [
            (
                "previews",
                local_file,
                file_store.exists_file,
                file_store.add_file,
            )
        ]
    # Not a generator: any() would stop at the first file.
    return any(
        [
            upload_variant(str(preview_file.id), *variant)
            for variant in variants
        ]
    )


def upload_variant(preview_file_id, prefix, local_store, exists, add):
    """
    Upload one file of a preview entry if it is not in the object storage yet.
    If the file does not exist locally, return False.
    """
    file_path = local_store.path(f"{prefix}-{preview_file_id}")
    if not os.path.exists(file_path):
        return False
    if not exists(prefix, preview_file_id):
        add(prefix, preview_file_id, file_path)
        logger.info(f"{file_path} uploaded")
    return True


def upload_entity_thumbnails_to_storage(days=None):
    """
    Upload the thumbnail files of the projects, organisations and persons
    to object storage.
    """
    upload_entity_thumbnails(Project, days)
    upload_entity_thumbnails(Organisation, days)
    upload_entity_thumbnails(Person, days)


def upload_entity_thumbnails(model, days=None):
    """
    Upload the thumbnails of each row of the given model to object storage.
    If *days* is set, upload only the rows updated in the last *days* days.
    """
    query = model.query
    if days is not None:
        limit_date = date_helpers.get_date_from_now(int(days))
        query = query.filter(model.updated_at >= limit_date)

    for entity in query.all():
        upload_entity_thumbnail(entity)
