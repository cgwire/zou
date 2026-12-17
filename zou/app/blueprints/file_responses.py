"""
The responses that send a stored file, for the blueprints that serve the
same files: the previews, the playlists and the share links.
"""

import os
import unicodedata
from urllib.parse import quote

import slugify
from flask import (
    Response,
    after_this_request,
    current_app,
    jsonify,
    request,
    send_file as flask_send_file,
)
from flask_fs.errors import FileNotFound
from werkzeug.exceptions import NotFound
from werkzeug.wsgi import FileWrapper as WerkzeugFileWrapper

from zou.app import config
from zou.app.services import (
    attachment_files_service,
    comments_service,
    files_service,
    playlist_builds_service,
    preview_file_states_service,
    preview_files_service,
    projects_service,
)
from zou.app.stores import file_store
from zou.app.utils import date_helpers, dbhelpers, fs, http_cache

ALLOWED_PICTURE_EXTENSION = {"jpe", "jpeg", "jpg", "png"}
ALLOWED_MOVIE_EXTENSION = {
    "avi",
    "m4v",
    "mkv",
    "mov",
    "mp4",
    "webm",
    "wmv",
}
ALLOWED_FILE_EXTENSION = {
    "ae",
    "ai",
    "blend",
    "clip",
    "comp",
    "diff",
    "exr",
    "fbx",
    "fla",
    "flv",
    "gif",
    "glb",
    "gltf",
    "hip",
    "kra",
    "ma",
    "mb",
    "md",
    "mp3",
    "obj",
    "pdf",
    "psd",
    "psb",
    "rar",
    "rev",
    "riv",
    "sai",
    "sai2",
    "sbbkp",
    "svg",
    "swf",
    "tvpp",
    "wav",
    "zip",
}

PROCESSING_RETRY_AFTER = 5


def send_standard_file(
    preview_file_id,
    extension,
    mimetype="application/octet-stream",
    as_attachment=False,
    last_modified=None,
):
    """
    Send the stored file of a preview that is not a picture or a movie,
    with send_storage_file.
    """
    return send_storage_file(
        file_store.get_local_file_path,
        file_store.open_file,
        "previews",
        preview_file_id,
        extension,
        mimetype=mimetype,
        as_attachment=as_attachment,
        last_modified=last_modified,
    )


class SeekableFileWrapper(WerkzeugFileWrapper):
    """
    Werkzeug's file wrapper, which can seek (the gunicorn wrapper cannot).
    It adds the attribute that the sendfile path of gunicorn reads, on a
    response that is an instance of the wrapper in wsgi.file_wrapper.
    """

    @property
    def filelike(self):
        return self.file


def get_single_byte_range():
    """
    Return the Range header of the request if it asks for one byte range,
    as a movie player does. Else return None: a multipart range gets the
    full file, as a request with no range.
    """
    byte_range = request.range
    if (
        byte_range is not None
        and byte_range.units == "bytes"
        and len(byte_range.ranges) == 1
    ):
        return byte_range.to_header()
    return None


def stream_movie_from_storage(
    prefix,
    preview_file_id,
    range_header,
    mimetype,
    as_attachment,
    download_name,
    max_age,
):
    """
    Serve a movie that is not in the local cache yet directly from the
    object storage. Thus the first play does not wait until the full file
    is on the disk.
    """
    content_length, content_range, generator = file_store.read_movie_range(
        prefix, preview_file_id, range_header
    )
    response = Response(
        generator,
        status=206 if content_range else 200,
        mimetype=mimetype,
        direct_passthrough=True,
    )
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Content-Length"] = content_length
    if content_range:
        response.headers["Content-Range"] = content_range
    if as_attachment:
        # Same folding as werkzeug's send_file on the warm path: for gunicorn,
        # a raw non-ASCII name is not a valid header value.
        try:
            download_name.encode("ascii")
            names = {"filename": download_name}
        except UnicodeEncodeError:
            simple = unicodedata.normalize("NFKD", download_name)
            names = {
                "filename": simple.encode("ascii", "ignore").decode("ascii"),
                "filename*": "UTF-8''"
                + quote(download_name, safe="!#$&+-.^_`|~"),
            }
        response.headers.set("Content-Disposition", "attachment", **names)
    response.cache_control.private = True
    response.cache_control.max_age = max_age
    return response


def wants_json_over_picture():
    """
    Tell whether the client prefers JSON to an image. A browser asks for
    image/* explicitly and keeps the 404 that it can handle. If a client
    sends Accept: application/json, the response tells it that the file is
    in preparation.
    """
    accept = request.accept_mimetypes
    return accept["application/json"] > accept["image/png"]


def preview_processing_response(preview_file_id):
    """
    Return the response for a preview file whose files are still in
    preparation. This response is not an error, and it has no cache.
    """
    response = jsonify(
        {"status": "processing", "preview_file_id": preview_file_id}
    )
    response.status_code = 202
    response.headers["Retry-After"] = str(PROCESSING_RETRY_AFTER)
    response.cache_control.no_store = True
    return response


def _processing_answer(preview_file):
    """
    Return the response for a preview file in processing, or None if the
    preview file is not in processing. A JSON client gets a request to come
    back later. All other clients get the 404 that they already handle. In
    the two cases, the function records no storage state: an expected
    absence is not a real absence.

    The function builds and returns the 404 response, and does not raise
    FileNotFound, so that the response has Cache-Control: no-store. If it
    raises FileNotFound, the caller changes it into a bare werkzeug 404
    (through PreviewFileNotFoundException). A browser can cache that 404
    heuristically and continue to show it after the preview is ready.
    """
    # .get: if a version before "status" memoized an entry, that entry
    # stays in the cache after a deploy, for the cache TTL.
    preview_file_id = preview_file["id"]
    if preview_file.get("status") == "processing":
        # The memoized status can stay after the job that made the preview
        # ready. The causes are a cache local to this process, or a read that
        # races the clear after the update of the job.
        files_service.clear_preview_file_cache(preview_file_id)
        preview_file = files_service.get_preview_file_for_access(
            preview_file_id
        )
    if preview_file.get("status") != "processing":
        return None
    if wants_json_over_picture():
        return preview_processing_response(preview_file_id)
    response = jsonify(error=True, message="Preview file was not found.")
    response.status_code = 404
    response.cache_control.no_store = True
    return response


def send_movie_file(
    preview_file_id,
    as_attachment=False,
    lowdef=False,
    last_modified=None,
    preview_file=None,
):
    """
    Send the requested movie version. If it is not available, try the other
    stored versions. A configuration that skips part of the normalization
    (SKIP_NORMALIZATION_FULL, SKIP_NORMALIZATION_HIGHDEF) stores only one
    version. The uploaded source is the last option. The function serves
    the source as video/mp4, whatever its real container is, and the source
    has no faststart flag.

    The versions that are really stored come first. A missing object costs
    a round trip on the object storage, and a movie player asks for the
    same file once per range. The function reads these versions from the
    access lookup that the route already did (`preview_file`). If a preview
    file predates the record, the function serves the versions in the
    default order. Then it probes the record and writes it back after the
    response starts: the probe costs one round trip per version, more than
    the movie read. The function skips the versions known as missing until
    the recheck delay is over.
    """
    if preview_file is None:
        preview_file = files_service.get_preview_file_for_access(
            preview_file_id
        )
    processing = _processing_answer(preview_file)
    if processing is not None:
        return processing
    # .get: if the previous release memoized a dict, it has no such key.
    recorded_prefixes = preview_file.get("movie_prefixes")
    prefixes = files_service.get_movie_prefixes(
        recorded_prefixes or [], lowdef
    )
    states = preview_file_states_service.get_file_states(preview_file_id)
    candidates = [
        prefix
        for prefix in prefixes
        if not preview_file_states_service.is_known_missing(
            states, "movies", prefix
        )
    ]
    if not candidates:
        raise FileNotFound(f"movies-{preview_file_id}")
    for prefix in candidates:
        try:
            response = send_storage_file(
                file_store.get_local_movie_path,
                file_store.open_movie,
                prefix,
                preview_file_id,
                "mp4",
                mimetype="video/mp4",
                as_attachment=as_attachment,
                last_modified=last_modified,
                stream_cold=True,
            )
        except FileNotFound as exception:
            if isinstance(exception, fs.ConfirmedFileNotFound):
                _record_confirmed_missing(
                    states, "movies", prefix, preview_file_id
                )
            if prefix == candidates[-1]:
                raise
            continue
        preview_file_states_service.record_file_state(
            preview_file_id, "movies", prefix, preview_file_states_service.OK
        )
        if recorded_prefixes is None or prefix != prefixes[0]:
            # No record yet, or a record that is not up to date with the
            # storage (a removed version, a row imported from another
            # instance).
            files_service.record_movie_prefixes_later(
                preview_file_id, prefix, recorded_prefixes
            )
        return response


def send_source_movie_file(preview_file_id, last_modified=None):
    """
    Send the uploaded source movie, and only that one. The sync between two
    instances must distinguish it from the encoded versions.
    """
    return send_storage_file(
        file_store.get_local_movie_path,
        file_store.open_movie,
        "source",
        preview_file_id,
        "mp4",
        mimetype="video/mp4",
        last_modified=last_modified,
    )


def send_picture_file(
    prefix,
    preview_file_id,
    as_attachment=False,
    extension="png",
    download_name="",
    last_modified=None,
):
    """
    Send a stored picture through send_storage_file. The mimetype follows
    the extension: PNG, Radiance HDR, or binary for the other extensions.
    """
    if extension == "png":
        mimetype = "image/png"
    elif extension == "hdr":
        mimetype = "image/vnd.radiance"
    else:
        mimetype = "application/octet-stream"
    return send_storage_file(
        file_store.get_local_picture_path,
        file_store.open_picture,
        prefix,
        preview_file_id,
        extension,
        mimetype=mimetype,
        as_attachment=as_attachment,
        download_name=download_name,
        last_modified=last_modified,
    )


def send_preview_picture_file(
    prefix, preview_file_id, preview_file=None, **kwargs
):
    """
    Call send_picture_file for a picture of a preview file, and keep its
    storage state up to date. If the file is known as missing, answer 404
    and do not ask the storage. Record a confirmed 404, and also a
    successful read.
    """
    return _send_preview_variant(
        "pictures",
        prefix,
        preview_file_id,
        lambda: send_picture_file(prefix, preview_file_id, **kwargs),
        preview_file,
    )


def send_preview_standard_file(preview_file_id, extension, **kwargs):
    """
    Call send_standard_file for a preview file that is not a picture or a
    movie. Keep its storage state up to date, as send_preview_picture_file
    does.
    """
    return _send_preview_variant(
        "files",
        "previews",
        preview_file_id,
        lambda: send_standard_file(preview_file_id, extension, **kwargs),
    )


def _send_preview_variant(
    bucket, prefix, preview_file_id, send, preview_file=None
):
    if preview_file is None:
        preview_file = files_service.get_preview_file_for_access(
            preview_file_id
        )
    processing = _processing_answer(preview_file)
    if processing is not None:
        return processing
    states = preview_file_states_service.get_file_states(preview_file_id)
    if preview_file_states_service.is_known_missing(states, bucket, prefix):
        raise FileNotFound(f"{prefix}-{preview_file_id}")
    try:
        response = send()
    except fs.ConfirmedFileNotFound:
        _record_confirmed_missing(states, bucket, prefix, preview_file_id)
        raise
    # The record reads the known states again: call it only for a change.
    current = preview_file_states_service.get_state(states, bucket, prefix)
    if current != preview_file_states_service.OK:
        preview_file_states_service.record_file_state(
            preview_file_id, bucket, prefix, preview_file_states_service.OK
        )
    return response


def _record_confirmed_missing(states, bucket, prefix, preview_file_id):
    """
    Record a confirmed missing file. If the generation of the file failed,
    the file stays in the failed state. The function always refreshes the
    date, so the short-circuit applies for one more delay.
    """
    current = preview_file_states_service.get_state(states, bucket, prefix)
    state = (
        preview_file_states_service.FAILED
        if current == preview_file_states_service.FAILED
        else preview_file_states_service.MISSING
    )
    preview_file_states_service.record_file_state(
        preview_file_id, bucket, prefix, state, refresh=True
    )


def send_storage_file(
    get_local_path,
    open_file,
    prefix,
    preview_file_id,
    extension,
    mimetype="application/octet-stream",
    as_attachment=False,
    max_age=config.CLIENT_CACHE_MAX_AGE,
    download_name="",
    last_modified=None,
    stream_cold=False,
):
    """
    Send a file from the storage. If the storage is not local, put the file
    in a temporary cache folder before the send. The function accepts
    conditional headers.

    With ``stream_cold``, if a movie is not in that cache, the function
    streams it from the storage immediately, and a background download
    fills the cache. Only a ranged request (a player) gets this behavior: a
    request for the full file would cost two full storage reads and lose
    the validators.
    """
    file_size = None
    try:
        # The recorded file_size is the size of the normalized movie, the
        # "previews" version (a "movies" prefix never existed). The low def
        # and source versions have their own sizes. For a movie, the check
        # only protects the cache copy of an object store. The local store
        # has no copy that can become stale. Also, during the renormalization
        # of a movie, the size is not up to date with the file: the check
        # would flag the high def version as missing.
        is_cached_movie = (
            prefix == "previews"
            and extension == "mp4"
            and config.FS_BACKEND != "local"
        )
        if is_cached_movie or prefix in ["original", "preview-backgrounds"]:
            if prefix == "preview-backgrounds":
                preview_file = files_service.get_preview_background_file(
                    preview_file_id
                )
            else:
                preview_file = files_service.get_preview_file_for_access(
                    preview_file_id
                )
            if (
                preview_file.get("file_size") is not None
                and preview_file["file_size"] > 0
                and preview_file["extension"] == extension
            ):
                file_size = preview_file["file_size"]
    except NotFound:
        pass
    if as_attachment:
        download_name = preview_files_service.get_preview_file_name(
            preview_file_id
        )

    if config.FS_BACKEND != "local":
        # The read of the storage can take seconds. Do not hold a connection
        # of the pool for that time: a burst of cold thumbnails uses them all.
        dbhelpers.release_connection()

    # Werkzeug never starts the body generator of a HEAD response: if
    # the code opens a storage stream for it, only the refcount closes it.
    range_header = (
        get_single_byte_range()
        if stream_cold and request.method != "HEAD"
        else None
    )
    if range_header and file_store.can_stream_movie_ranges():
        cache_path = fs.get_cache_file_path(
            config, prefix, preview_file_id, extension
        )
        if fs.is_invalid_file(cache_path, file_size):
            # No ETag or Last-Modified on purpose: if a browser gets one here,
            # it sends it back as If-Range after the cache is warm. There,
            # send_file computes a different validator and would answer with
            # the full file. The bytes are the same in the two cases.
            response = stream_movie_from_storage(
                prefix,
                preview_file_id,
                range_header,
                mimetype,
                as_attachment,
                download_name,
                max_age,
            )
            # Do this only after the range read proved that the storage
            # holds this prefix. The fallback tries prefixes that the storage
            # possibly does not hold, and a fill for a missing prefix wastes a
            # download.
            fs.fill_cache_in_background(
                cache_path, open_file, prefix, preview_file_id
            )
            return response

    file_path = fs.get_file_path_and_file(
        config,
        get_local_path,
        open_file,
        prefix,
        preview_file_id,
        extension,
        file_size=file_size,
    )

    # send_file wraps the file in the wrapper that the WSGI server put in
    # wsgi.file_wrapper. The range wrapper of Werkzeug seeks only if that
    # wrapper has a seekable() method. The FileWrapper of gunicorn has no
    # such method. Thus each Range request read and discarded the file
    # from byte 0 to the range. The time was linear in the offset, some
    # seconds per request at the end of a long movie, and it blocked the
    # worker. Use a seekable wrapper for this response.
    request.environ["wsgi.file_wrapper"] = SeekableFileWrapper
    try:
        response = flask_send_file(
            file_path,
            conditional=True,
            mimetype=mimetype,
            as_attachment=as_attachment,
            download_name=download_name,
            max_age=max_age,
            last_modified=last_modified,
        )
    except IOError as e:
        current_app.logger.error(e)
        raise FileNotFound
    return http_cache.make_private(response)


def send_attachment_file(attachment_file):
    """
    Send the file of an attachment of a comment or of a chat message. The
    caller checks that the user can read it.
    """
    response = flask_send_file(
        attachment_files_service.get_attachment_file_path(attachment_file),
        conditional=True,
        mimetype=attachment_file["mimetype"],
        # Serve the safe raster images inline, so that the browser shows
        # them. Send all other files as downloads. The mimetype comes
        # unchanged from the uploader, who can be a guest without account.
        # If the route served an HTML or SVG file inline, an attacker could
        # run code in the origin of Kitsu (stored XSS).
        as_attachment=not comments_service.is_inline_safe_mimetype(
            attachment_file["mimetype"]
        ),
        download_name=attachment_file["name"],
        max_age=config.CLIENT_CACHE_MAX_AGE,
        last_modified=date_helpers.get_datetime_from_string(
            attachment_file["updated_at"]
        ),
    )
    return http_cache.make_private(response)


def send_playlist_zip(playlist):
    """
    Build the ZIP file of a playlist, send it as an attachment and remove
    it after the send.
    """
    project = projects_service.get_project(playlist["project_id"])
    zip_file_path = playlist_builds_service.build_playlist_zip_file(playlist)
    context_name = playlist_builds_service.get_playlist_download_context_name(
        project, playlist
    )
    download_name = (
        f"{context_name}_"
        f"{slugify.slugify(playlist['name'], separator='_')}.zip"
    )

    @after_this_request
    def cleanup(response):
        try:
            os.remove(zip_file_path)
        except OSError:
            pass
        return response

    return flask_send_file(
        zip_file_path,
        conditional=True,
        mimetype="application/zip",
        as_attachment=True,
        download_name=download_name,
    )
