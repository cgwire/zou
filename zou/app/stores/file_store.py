import logging
import os
import tempfile
import time
from contextlib import contextmanager

import flask_fs
from flask import current_app, has_request_context
from flask_fs.backends.local import LocalBackend
from werkzeug.exceptions import RequestedRangeNotSatisfiable
from werkzeug.utils import cached_property

from zou.app import config
from zou.app.stores import swift_auth_store
from zou.app.utils import fs

logger = logging.getLogger(__name__)

# ----------------------------------------------------------------------
# Module state
# ----------------------------------------------------------------------

pictures = None
movies = None
files = None

RANGE_CHUNK_SIZE = 1024 * 1024

# Seconds to wait before each new attempt of a storage operation that
# failed because Keystone could not hand out a token.
AUTH_RETRY_DELAYS = (1, 2, 4)


# ----------------------------------------------------------------------
# Prometheus metrics
# ----------------------------------------------------------------------

_PROM_ENABLED = False

_OPS = _BYTES = _DURATION = _INFLIGHT = _ETAG_MISMATCH = None

try:
    from flask_fs.backends.swift import ETagMismatchError as _ETagMismatchError
except ImportError:
    _ETagMismatchError = None

if getattr(config, "PROMETHEUS_METRICS_ENABLED", False):
    try:
        from prometheus_client import Counter, Gauge, Histogram

        _OPS = Counter(
            "zou_storage_operations_total",
            "Storage operations by op, bucket and status",
            ["op", "bucket", "status"],
        )
        _BYTES = Counter(
            "zou_storage_bytes_total",
            "Bytes transferred for storage operations",
            ["op", "bucket"],
        )
        _DURATION = Histogram(
            "zou_storage_operation_duration_seconds",
            "Duration of storage operations in seconds",
            ["op", "bucket"],
            buckets=(
                0.05,
                0.1,
                0.25,
                0.5,
                1,
                2.5,
                5,
                10,
                30,
                60,
                120,
                300,
                600,
            ),
        )
        _INFLIGHT = Gauge(
            "zou_storage_operations_inflight",
            "In-flight storage operations",
            ["op", "bucket"],
            multiprocess_mode="livesum",
        )
        _ETAG_MISMATCH = Counter(
            "zou_storage_etag_mismatch_total",
            "ETag mismatches detected on Swift upload",
            ["bucket"],
        )
        _PROM_ENABLED = True
    except (ImportError, ValueError):
        _PROM_ENABLED = False


class _ByteTracker:
    """
    Mutable counter passed into ``_measure`` so streaming callers can
    accumulate transferred bytes incrementally before the context exits.
    """

    __slots__ = ("bytes",)

    def __init__(self):
        self.bytes = 0

    def add(self, n):
        self.bytes += n


def _is_etag_mismatch(exc):
    if _ETagMismatchError is not None and isinstance(exc, _ETagMismatchError):
        return True
    return "ETag mismatch" in str(exc)


@contextmanager
def _measure(op, bucket, byte_count=None, tracker=None):
    """
    Time a storage operation and record Prometheus metrics.

    Pass ``byte_count`` for ops that know the size up-front (upload).
    Pass ``tracker`` for streaming ops that accumulate bytes incrementally.
    Bytes are recorded only on success. Exceptions are classified as
    ``etag_mismatch`` (corruption detected by SwiftBackend) or ``error``.

    """
    if not _PROM_ENABLED:
        yield
        return
    start = time.monotonic()
    _INFLIGHT.labels(op=op, bucket=bucket).inc()
    status = "success"
    try:
        yield
    except Exception as exc:
        if _is_etag_mismatch(exc):
            status = "etag_mismatch"
            _ETAG_MISMATCH.labels(bucket=bucket).inc()
        else:
            status = "error"
        raise
    finally:
        _INFLIGHT.labels(op=op, bucket=bucket).dec()
        _OPS.labels(op=op, bucket=bucket, status=status).inc()
        _DURATION.labels(op=op, bucket=bucket).observe(
            time.monotonic() - start
        )
        if status == "success":
            n = (
                byte_count
                if byte_count is not None
                else (tracker.bytes if tracker is not None else None)
            )
            if n is not None:
                _BYTES.labels(op=op, bucket=bucket).inc(n)


@contextmanager
def _noop_measure():
    yield


def _safe_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


# ----------------------------------------------------------------------
# LocalBackend patches
# ----------------------------------------------------------------------


def path(self, filename):
    """
    Resolve a storage key to its absolute path on disk (LocalBackend only).

    Keys follow ``{prefix}-{id}`` (see ``make_key``): the first dash separates
    the logical folder (e.g. ``thumbnails``, ``dbbackup``) from the file id.

    Layout rules:
    - ``dbbackup`` keys are flat: ``{root}/dbbackup/{id}``. The id may contain
      dashes (backup timestamps), so UUID-style sharding is skipped.
    - All other keys are sharded by the first six characters of the id to
      avoid huge directories: ``{root}/{prefix}/{id[0:3]}/{id[3:6]}/{id}``.

    Example::

        thumbnails-63e453f1-9655-49ad-acba-ff7f27c49e9d
        -> {root}/thumbnails/63e/453/63e453f1-9655-49ad-acba-ff7f27c49e9d

    Also exposed as ``file_store.path(bucket, key)`` for direct lookups.
    """
    folder_one = filename.split("-")[0]
    file_name = "-".join(filename.split("-")[1:])

    # Ensure root is absolute to avoid issues with relative paths
    root = (
        os.path.abspath(self.root)
        if not os.path.isabs(self.root)
        else self.root
    )

    if folder_one == "dbbackup":
        file_path = os.path.join(root, folder_one, file_name)
    else:
        folder_two = file_name[:3]
        folder_three = file_name[3:6]
        file_path = os.path.join(
            root, folder_one, folder_two, folder_three, file_name
        )

    # Normalize path to handle any remaining relative components
    return os.path.normpath(file_path)


LocalBackend.path = path

# The mode a plain open() gives a new file. mkstemp creates it as 0600.
_umask = os.umask(0)
os.umask(_umask)
_FILE_MODE = 0o666 & ~_umask


def write(self, filename, content):
    """
    Write the content to a temporary file next to the target, then move
    it over the target in one step. If the write fails, the previous file
    stays intact and readers never see a partial file.
    """
    self.ensure_path(filename)
    file_path = self.path(filename)
    fd, tmp_path = tempfile.mkstemp(
        dir=os.path.dirname(file_path), prefix=".tmp-"
    )
    try:
        with os.fdopen(fd, "wb") as f:
            if hasattr(content, "read"):
                written = f.write(content.read())
            else:
                written = f.write(self.as_binary(content))
        os.chmod(tmp_path, _FILE_MODE)
        os.replace(tmp_path, file_path)
    except BaseException:
        os.remove(tmp_path)
        raise
    return written


LocalBackend.write = write


@cached_property
def _default_root(self):
    """
    Read the storage default root without opening a nested app context.

    The upstream LocalBackend wraps this in ``with current_app.app_context():``
    which, on teardown, triggers Flask-SQLAlchemy's ``db.session.remove()``
    handler. Since storage operations always happen inside a request that
    already has an app context, the nested context only serves to wipe the
    outer request's session and detach every loaded ORM instance.
    """
    default_root = current_app.config.get("FS_ROOT")
    return current_app.config.get("FS_LOCAL_ROOT", default_root)


LocalBackend.default_root = _default_root


# ----------------------------------------------------------------------
# Storage setup
# ----------------------------------------------------------------------


def make_storage(bucket):
    """
    Create the flask_fs storage of a bucket, its name prefixed with
    FS_BUCKET_PREFIX. A write replaces the object of the same key.
    """
    return flask_fs.Storage(
        f"{config.FS_BUCKET_PREFIX}{bucket}",
        overwrite=True,
    )


def configure_storages(app):
    """
    Configure the storage buckets for the application.
    """
    global pictures, movies, files
    pictures = make_storage("pictures")
    movies = make_storage("movies")
    files = make_storage("files")

    flask_fs.init_app(app, *[pictures, movies, files])
    if config.FS_BACKEND == "swift":
        for storage in (pictures, movies, files):
            _setup_swift_auth(storage.backend)


def _setup_swift_auth(backend):
    """
    Make the connections of a Swift backend retry a Keystone failure,
    and reuse the token shared through Redis, sharing the one they obtain
    when there is none or Swift refuses it (swiftclient authenticates
    again on a 401). Every RQ job runs in a fork of its own, so the
    connection pool of flask_fs never outlives a job: without the
    sharing, each job asks Keystone for a new token. Every operation
    authenticates through get_auth, reads and exists() included. Private
    flask_fs members, flask-fs2 being pinned at 0.8.2 (see
    _read_swift_range). FS_SWIFT_TOKEN_CACHE_TTL at 0 or less turns the
    sharing off.
    """
    import swiftclient

    ttl = config.FS_SWIFT_TOKEN_CACHE_TTL
    cache_key = swift_auth_store.make_key(
        backend._authurl, backend._user, backend._os_options
    )
    configured_storage_url = backend._os_options.get("object_storage_url")

    class SharedTokenConnection(swiftclient.Connection):
        def get_auth(self):
            # preauthurl pins os_options["object_storage_url"], which
            # swiftclient returns as is instead of the catalog one: it
            # would be shared again, and outlive an endpoint change.
            if configured_storage_url is None:
                self.os_options.pop("object_storage_url", None)
            else:
                self.os_options["object_storage_url"] = configured_storage_url
            url, token = _retry_on_auth_failure(super().get_auth)
            swift_auth_store.add(cache_key, url, token, ttl)
            return url, token

    def new_connection():
        url, token = (
            swift_auth_store.get(cache_key) if ttl > 0 else (None, None)
        )
        return SharedTokenConnection(
            user=backend._user,
            key=backend._key,
            authurl=backend._authurl,
            auth_version=backend._auth_version,
            os_options=dict(backend._os_options),
            timeout=backend._timeout,
            retries=backend._retries,
            preauthurl=url,
            preauthtoken=token,
        )

    backend._new_connection = new_connection


def clear_bucket(bucket):
    """
    Delete all files in a storage bucket. The stored file registry is
    not updated.
    """
    for filename in bucket.list_files():
        if isinstance(bucket.backend, LocalBackend):
            parts = filename.split("/")
            if len(parts) >= 2:
                bucket.delete(f"{parts[0]}-{parts[-1]}")
            else:
                bucket.delete(filename)
        else:
            bucket.delete(filename)


def clear():
    """
    Delete all files of the pictures, movies and files buckets.
    """
    clear_bucket(pictures)
    clear_bucket(movies)
    clear_bucket(files)


# ----------------------------------------------------------------------
# Generic bucket operations
# ----------------------------------------------------------------------


def make_key(prefix, id):
    """
    Build a storage key as ``{prefix}-{id}`` (see ``path``).
    """
    return f"{prefix}-{id}"


def _read(bucket, key, bucket_name):
    tracker = _ByteTracker()
    with _measure("download", bucket_name, tracker=tracker):
        data = bucket.read(key)
        if data is not None:
            tracker.add(len(data))
    return data


def _retry_on_auth_failure(operation):
    """
    Run an operation again, after a growing delay, as long as it fails
    on authentication and attempts remain: a single Keystone hiccup would
    otherwise mark the preview file being stored as broken. Not within
    an API request, which fails fast instead of holding its worker for
    several Keystone timeouts.
    """
    if has_request_context():
        return operation()
    for delay in AUTH_RETRY_DELAYS:
        try:
            return operation()
        except Exception as exc:
            if not fs.is_auth_failure(exc):
                raise
            logger.warning(
                f"Swift authentication failed, retrying in {delay}s: {exc}"
            )
            time.sleep(delay)
    return operation()


def _registry():
    # Imported late: the services import the file store.
    from zou.app.services import stored_files_service

    return stored_files_service


def _upload(bucket, prefix, id, path, bucket_name):
    size = _safe_size(path)
    # Recorded first: a key marked deleted is revived before the new
    # object lands, so that a purge running meanwhile cannot remove it.
    _registry().record_write(bucket_name, prefix, id, size=size)
    with _measure("upload", bucket_name, byte_count=size):
        with open(path, "rb") as fd:
            return bucket.write(make_key(prefix, id), fd)


def _exists(bucket, key, bucket_name):
    with _measure("exists", bucket_name):
        return bucket.exists(key)


def _bucket_by_name(bucket_name):
    # Read lazily: pictures/movies/files are only set once configure_storages
    # runs, so a module-level dict built at import time would stay empty.
    return {"movies": movies, "pictures": pictures, "files": files}[
        bucket_name
    ]


def exists_confirmed(bucket_name, prefix, id):
    """
    Tell whether a file is confirmed present or confirmed absent, raising
    on anything else. The exists_* helpers below answer False to a
    transient failure exactly like flask_fs does (the S3 backend on any
    ClientError, the Swift backend on any ClientException that is not a
    404): fine for a preview route falling back to another prefix, wrong
    for a storage state probe, which must never take a 503 for a
    confirmed absence.
    """
    bucket = _bucket_by_name(bucket_name)
    key = make_key(prefix, id)
    with _measure("exists", bucket_name):
        if config.FS_BACKEND == "local":
            return bucket.exists(key)
        if config.FS_BACKEND == "s3":
            try:
                bucket.backend.bucket.Object(key).load()
            except Exception as exc:
                if fs.is_missing_file_error(exc):
                    return False
                raise
            return True
        # swift: flask-fs2 is pinned at 0.8.2, whose SwiftBackend._borrow is
        # a private pool-borrowing context manager (see _read_swift_range
        # for the same private-member trade-off).
        backend = bucket.backend
        try:
            with backend._borrow() as conn:
                conn.head_object(backend.name, key)
        except Exception as exc:
            if fs.is_missing_file_error(exc):
                return False
            raise
        return True


def remove_files(files, force=False):
    """
    Mark the given (bucket name, prefix, id) objects deleted in the
    stored file registry, and remove them right away when REMOVE_FILES
    or force is set: two registry transactions, whatever the number of
    objects. Without them, the objects stay in the storage until a purge
    is allowed to remove them. A removal failure is recorded for the
    purge job, not raised. If the registry cannot be reached, the
    objects are removed without it; the first failure is raised once
    they have all been tried.
    """
    marked = _registry().mark_deleted(files, force=force)
    if not (config.REMOVE_FILES or force):
        return
    if marked is not None:
        _registry().purge(files, _remove_registered_object)
        return
    error = None
    for bucket_name, prefix, id in files:
        try:
            _remove_object(bucket_name, make_key(prefix, id))
        except Exception as exc:
            error = error or exc
    if error is not None:
        raise error


def _delete(bucket_name, prefix, id, force=False):
    remove_files([(bucket_name, prefix, id)], force=force)


def _delete_exact(bucket, key):
    """
    Remove the object of this exact key. Storage.delete removes every
    object whose key starts with the given one on S3 (and GridFS), and
    on Swift when the exact key is missing: fine for a UUID-suffixed
    key, a trap for anything else.
    """
    backend = bucket.backend
    if config.FS_BACKEND == "s3":
        backend.bucket.Object(key).delete()
    elif config.FS_BACKEND == "swift":
        # Private pool member, see _read_swift_range.
        with backend._borrow() as conn:
            conn.delete_object(backend.name, key)
    else:
        backend.delete(key)


def _remove_object(bucket_name, key):
    """
    Remove an object, a missing one counting as removed.
    """
    try:
        with _measure("delete", bucket_name):
            _delete_exact(_bucket_by_name(bucket_name), key)
    except Exception as exc:
        if not fs.is_missing_file_error(exc):
            raise


def _remove_registered_object(bucket_name, prefix, id):
    _remove_object(bucket_name, make_key(prefix, id))


def purge(bucket_name, prefix, id):
    """
    Remove an object marked deleted from the storage, and record it in
    the registry. The registry locks the row meanwhile and leaves alone
    an object written again since it was marked. A failure is recorded
    for the purge job to try again, it never raises. Return whether the
    object was removed.
    """
    removed = _registry().purge(
        [(bucket_name, prefix, id)], _remove_registered_object
    )
    return (bucket_name, make_key(prefix, id)) in removed


def _copy(bucket, prefix, id, new_prefix, new_id, bucket_name):
    # Recorded first, see _upload.
    _registry().record_write(bucket_name, new_prefix, new_id)
    with _measure("copy", bucket_name):
        return bucket.copy(make_key(prefix, id), make_key(new_prefix, new_id))


def _read_chunks(bucket, key):
    """
    flask_fs checks that the object exists before reading it, and the S3
    and Swift backends answer False to any error, a 503 included: every
    failure would reach the caller as FileNotFound. Read straight from
    the backend so that only a genuine 404 becomes one.
    """
    backend = bucket.backend
    try:
        generator = backend.read_chunks(key)
    except Exception as exc:
        if fs.is_missing_file_error(exc):
            raise fs.ConfirmedFileNotFound(key) from exc
        raise
    if backend.encryptor is not None:
        generator = backend.encryptor.decrypt_file_from_generator(generator)
    return generator


def make_read_generator(bucket, key, bucket_name=None):
    """
    Create a generator that yields chunks from the storage bucket.
    This function ensures proper cleanup of the underlying stream to avoid
    reentrant call errors when the stream is accessed concurrently.

    When ``bucket_name`` is provided and Prometheus is enabled, the generator
    records a ``download`` operation with cumulative byte count.

    Raise ConfirmedFileNotFound when the object is missing: at the call,
    or at the first chunk with the local backend.
    """
    return _measured_read(_read_chunks(bucket, key), key, bucket_name)


def _measured_read(read_stream, key, bucket_name=None):
    def read_generator(read_stream):
        tracker = _ByteTracker()
        measured = (
            _measure("download", bucket_name, tracker=tracker)
            if bucket_name is not None
            else _noop_measure()
        )
        try:
            with measured:
                for chunk in read_stream:
                    tracker.add(len(chunk))
                    yield chunk
        except FileNotFoundError as exc:
            # The local backend only opens the file on the first read.
            raise fs.ConfirmedFileNotFound(key) from exc
        finally:
            if hasattr(read_stream, "close"):
                try:
                    read_stream.close()
                except Exception:
                    pass

    return read_generator(read_stream)


def can_stream_movie_ranges():
    """
    Tell whether a movie can be served straight from the object storage by
    byte range. Encrypted objects (S3 or Swift) cannot: the cipher stream
    has to be read from its start.
    """
    return (
        config.FS_BACKEND in ("s3", "swift")
        and movies.backend.encryptor is None
    )


def _read_swift_range(backend, key, range_header):
    """
    SwiftBackend.read_chunks does not take a Range header: borrow a
    connection from the backend's pool the same way it does, and hand it
    back once the stream is closed or dropped. A swiftclient.Connection
    is not thread-safe, the pool is what keeps the request thread and the
    cache fill thread apart. Private flask_fs members: moving the Range
    support into read_chunks would drop them.
    """
    from flask_fs.backends.swift import _PoolReleasingStream

    slot = backend._acquire_slot()
    conn = slot if slot is not None else backend._new_connection()
    headers = {"Range": range_header} if range_header else None
    try:
        resp_headers, chunks = conn.get_object(
            backend.name,
            key,
            resp_chunk_size=RANGE_CHUNK_SIZE,
            headers=headers,
        )
    except Exception:
        backend._release(conn, healthy=False)
        raise
    return resp_headers, _PoolReleasingStream(chunks, backend._pool, conn)


def read_movie_range(prefix, id, range_header=None):
    """
    Stream a movie from the object storage without caching it locally,
    the given ``Range`` header value (``bytes=start-end``) applied by the
    storage itself. Return ``(content_length, content_range, generator)``:
    ``content_range`` is None when no range was asked. Raise
    ConfirmedFileNotFound when the movie is missing, and
    RequestedRangeNotSatisfiable when the storage refuses the range.
    """
    key = make_key(prefix, id)
    backend = movies.backend
    try:
        if config.FS_BACKEND == "s3":
            kwargs = {"Range": range_header} if range_header else {}
            obj = backend.bucket.Object(key).get(**kwargs)
            body = obj["Body"]

            def read_stream(body=body):
                try:
                    yield from body.iter_chunks(RANGE_CHUNK_SIZE)
                finally:
                    body.close()

            content_length = obj["ContentLength"]
            content_range = obj.get("ContentRange")
            generator = read_stream()
        else:
            resp_headers, generator = _read_swift_range(
                backend, key, range_header
            )
            content_length = int(resp_headers["content-length"])
            content_range = resp_headers.get("content-range")
    except Exception as exc:
        if fs.is_missing_file_error(exc):
            raise fs.ConfirmedFileNotFound(key) from exc
        if fs.is_range_error(exc):
            raise RequestedRangeNotSatisfiable() from exc
        raise
    return (
        content_length,
        content_range,
        _measured_read(generator, key, bucket_name="movies"),
    )


# ----------------------------------------------------------------------
# Pictures
# ----------------------------------------------------------------------


def add_picture(prefix, id, path):
    return _upload(pictures, prefix, id, path, "pictures")


def get_picture(prefix, id):
    return _read(pictures, make_key(prefix, id), "pictures")


def open_picture(prefix, id):
    key = make_key(prefix, id)
    return make_read_generator(pictures, key, bucket_name="pictures")


def read_picture(prefix, id):
    return _read(pictures, make_key(prefix, id), "pictures")


def exists_picture(prefix, id):
    return _exists(pictures, make_key(prefix, id), "pictures")


def remove_picture(prefix, id, force=False):
    return _delete("pictures", prefix, id, force=force)


def get_local_picture_path(prefix, id):
    return path(pictures, make_key(prefix, id))


def copy_picture(prefix, id, new_prefix, new_id):
    return _copy(pictures, prefix, id, new_prefix, new_id, "pictures")


# ----------------------------------------------------------------------
# Movies
# ----------------------------------------------------------------------


def add_movie(prefix, id, path):
    return _upload(movies, prefix, id, path, "movies")


def get_movie(prefix, id):
    return _read(movies, make_key(prefix, id), "movies")


def open_movie(prefix, id):
    key = make_key(prefix, id)
    return make_read_generator(movies, key, bucket_name="movies")


def read_movie(prefix, id):
    return _read(movies, make_key(prefix, id), "movies")


def exists_movie(prefix, id):
    return _exists(movies, make_key(prefix, id), "movies")


def remove_movie(prefix, id, force=False):
    return _delete("movies", prefix, id, force=force)


def get_local_movie_path(prefix, id):
    return path(movies, make_key(prefix, id))


def copy_movie(prefix, id, new_prefix, new_id):
    return _copy(movies, prefix, id, new_prefix, new_id, "movies")


# ----------------------------------------------------------------------
# Files
# ----------------------------------------------------------------------


def add_file(prefix, id, path):
    return _upload(files, prefix, id, path, "files")


def get_file(prefix, id):
    return _read(files, make_key(prefix, id), "files")


def open_file(prefix, id):
    key = make_key(prefix, id)
    return make_read_generator(files, key, bucket_name="files")


def read_file(prefix, id):
    return _read(files, make_key(prefix, id), "files")


def exists_file(prefix, id):
    return _exists(files, make_key(prefix, id), "files")


def remove_file(prefix, id, force=False):
    return _delete("files", prefix, id, force=force)


def get_local_file_path(prefix, id):
    return path(files, make_key(prefix, id))


def copy_file(prefix, id, new_prefix, new_id):
    return _copy(files, prefix, id, new_prefix, new_id, "files")
