import os
import re
import unicodedata
from urllib.parse import quote

import meteorjson as json
from flask import (
    Response,
    current_app,
    jsonify,
    request,
    send_file as flask_send_file,
)
from flask.views import MethodView
from flask_fs.errors import FileNotFound
from flask_jwt_extended import jwt_required
from werkzeug.exceptions import NotFound
from werkzeug.wsgi import FileWrapper as WerkzeugFileWrapper

from zou.app import config
from zou.app.blueprints.previews.schemas import (
    AnnotationsUpdateSchema,
    ExtractAnnotatedFrameSchema,
    ExtractFrameSchema,
    PreviewFilePositionSchema,
    PreviewFileTrimSchema,
    PreviewFileUploadSchema,
)
from zou.app.exceptions import (
    PreviewBackgroundFileNotFoundException,
    PreviewFileNotFoundException,
    PreviewFileReuploadNotAllowedException,
    PreviewProcessingFailedException,
    WrongParameterException,
)
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    attachment_files_service,
    chats_service,
    comments_service,
    deletion_service,
    entities_service,
    files_service,
    news_service,
    organisation_service,
    permissions_service,
    persons_service,
    preview_annotations_service,
    preview_file_states_service,
    preview_files_service,
    preview_maintenance_service,
    projects_service,
    task_types_service,
    tasks_service,
)
from zou.app.stores import file_store
from zou.app.utils import (
    date_helpers,
    events,
    fields,
    fs,
    permissions,
    thumbnail as thumbnail_utils,
    validation as validation_utils,
)
from zou.app.utils.openapi import load_specs, swag_from
from zou.utils import movie

SPECS = load_specs(__file__, "openapi.yml")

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
ALLOWED_PREVIEW_BACKGROUND_EXTENSION = {"hdr"}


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


def _processing_answer(preview_file_id):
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
    preview_file = files_service.get_preview_file_for_access(preview_file_id)
    # .get: if a version before "status" memoized an entry, that entry
    # stays in the cache after a deploy, for the cache TTL.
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
    processing = _processing_answer(preview_file_id)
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


def send_preview_picture_file(prefix, preview_file_id, **kwargs):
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


def _send_preview_variant(bucket, prefix, preview_file_id, send):
    processing = _processing_answer(preview_file_id)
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
                preview_file = files_service.get_preview_file(preview_file_id)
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
    # A JWT or a share link token protects the preview bytes: do not let
    # a shared proxy store them. Change the Werkzeug default `public,
    # max-age=N` to `private, max-age=N`. Thus the browser continues to
    # cache them, but intermediaries do not.
    response.cache_control.public = False
    response.cache_control.private = True
    return response


class BaseNewPreviewFilePicture:
    """
    Base class to add previews.
    """

    def save_picture_preview(self, instance_id, uploaded_file):
        """
        Get the uploaded picture, read the metadata that the response
        carries, and give the variants to the job queue.
        """
        tmp_folder = config.TMP_DIR
        original_tmp_path = thumbnail_utils.save_file(
            tmp_folder, instance_id, uploaded_file
        )
        file_size = fs.get_file_size(original_tmp_path)
        width, height = thumbnail_utils.get_dimensions(original_tmp_path)
        queued = preview_files_service.dispatch_picture_processing(
            instance_id, original_tmp_path, no_job=self.get_no_job()
        )
        return {
            "preview_file_id": instance_id,
            "file_size": file_size,
            "extension": "png",
            "width": width,
            "height": height,
            "queued": queued,
        }

    @staticmethod
    def _get_upload_stream_size(uploaded_file):
        """
        Return the size in bytes of the uploaded file stream, or None if
        the stream is not seekable.
        """
        try:
            stream = uploaded_file.stream
            position = stream.tell()
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(position)
            return size
        except (AttributeError, OSError, ValueError):
            return None

    def save_movie_preview(
        self, preview_file_id, uploaded_file, normalize=True
    ):
        """
        Save the uploaded movie in the temporary folder. Then give the
        normalization, the thumbnails and the storage to
        dispatch_movie_processing. If the file is empty, raise
        WrongParameterException. If the write is partial, raise
        PreviewProcessingFailedException. Return the preview file ID.
        """
        no_job = self.get_no_job()
        tmp_folder = config.TMP_DIR
        uploaded_movie_path = movie.save_file(
            tmp_folder, preview_file_id, uploaded_file
        )
        if (
            not os.path.exists(uploaded_movie_path)
            or os.path.getsize(uploaded_movie_path) == 0
        ):
            raise WrongParameterException(
                "Uploaded movie could not be written to temporary storage "
                "or is empty; aborting before dispatching normalization."
            )
        expected_size = self._get_upload_stream_size(uploaded_file)
        written_size = os.path.getsize(uploaded_movie_path)
        if expected_size is not None and written_size != expected_size:
            fs.rm_file(uploaded_movie_path)
            raise PreviewProcessingFailedException(
                f"Uploaded movie was only partially written to temporary "
                f"storage ({written_size}/{expected_size} bytes); the "
                f"temporary disk may be full."
            )
        # The remote worker reads the movie from the object storage. Without
        # normalization, that source is the only stored movie: upload it,
        # whatever PREVIEW_SAVE_SOURCE_FILE says.
        save_source_file = (
            config.PREVIEW_SAVE_SOURCE_FILE
            or preview_files_service.is_remote_normalization_enabled()
        )
        preview_files_service.dispatch_movie_processing(
            preview_file_id,
            uploaded_movie_path,
            normalize=normalize,
            add_source_to_file_store=save_source_file,
            no_job=no_job,
        )
        return preview_file_id

    def save_file_preview(self, instance_id, uploaded_file, extension):
        """
        Save the uploaded file in the file storage. Record its storage state
        and its size on the preview file, then remove the temporary copy.
        Return the path of that temporary copy.
        """
        tmp_folder = config.TMP_DIR
        file_name = f"{instance_id}.{extension}"
        file_path = os.path.join(tmp_folder, file_name)
        uploaded_file.save(file_path)
        try:
            preview_files_service.store_preview_file_content(
                instance_id, file_path
            )
        finally:
            if os.path.exists(file_path):
                os.remove(file_path)
        return file_path

    def emit_app_preview_event(self, preview_file_id):
        """
        If the preview is attached to a comment, clear the news cache of
        that comment and emit comment:update and preview-file:add-file.
        """
        preview_file = files_service.get_preview_file(preview_file_id)
        comment = tasks_service.get_comment_by_preview_file_id(preview_file_id)
        task = tasks_service.get_task(preview_file["task_id"])
        comment_id = None
        if comment is not None:
            comment_id = comment["id"]
            news_service.clear_comment_news_cache(
                comment_id, task["project_id"]
            )
            events.emit(
                "comment:update",
                {
                    "comment_id": comment_id,
                    "task_id": comment["object_id"],
                    "person_id": comment["person_id"],
                    "for_client": comment["for_client"],
                },
                project_id=task["project_id"],
            )
            events.emit(
                "preview-file:add-file",
                {
                    "comment_id": comment_id,
                    "task_id": preview_file["task_id"],
                    "preview_file_id": preview_file["id"],
                    "revision": preview_file["revision"],
                    "extension": preview_file["extension"],
                    "status": preview_file["status"],
                },
                project_id=task["project_id"],
            )

    def process_uploaded_file(
        self, instance_id, uploaded_file, abort_on_failed=False
    ):
        """
        Store the uploaded picture, movie or file for the given preview file
        and update the preview file. If the extension is wrong or the movie
        fails, remove the preview file. Then, if abort_on_failed is true,
        raise, else return None. If the store succeeds, emit the preview
        events.
        """
        file_name_parts = uploaded_file.filename.split(".")
        extension = file_name_parts.pop().lower()
        original_file_name = ".".join(file_name_parts)
        preview_file = None
        if extension in ALLOWED_PICTURE_EXTENSION:
            try:
                metadata = self.save_picture_preview(
                    instance_id, uploaded_file
                )
            except WrongParameterException:
                # Pillow cannot read the file. Without it, the preview file
                # would show as processing for good.
                deletion_service.remove_preview_file_by_id(
                    instance_id, force=True
                )
                if abort_on_failed:
                    raise
                return None
            data = {
                "extension": "png",
                "original_name": original_file_name,
                "width": metadata["width"],
                "height": metadata["height"],
                "file_size": metadata["file_size"],
            }
            if not metadata["queued"]:
                data["status"] = "ready"
            preview_file = preview_files_service.update_preview_file(
                instance_id, data
            )
        elif extension in ALLOWED_MOVIE_EXTENSION:
            normalize = self.get_bool_parameter("normalize", "true")
            try:
                self.save_movie_preview(instance_id, uploaded_file, normalize)
            except WrongParameterException:
                # Upload that is not valid (for example, an empty or corrupted
                # transfer): the problem is the file, so keep the original 400
                # message.
                deletion_service.remove_preview_file_by_id(
                    instance_id, force=True
                )
                if abort_on_failed:
                    raise
                return None
            except Exception as e:
                # Real processing failure on the server (ffmpeg, storage,
                # normalization...): the client is not the cause. Report it as
                # a 500. The underlying error goes to the logs only: it can
                # hold temporary paths and ffmpeg output.
                current_app.logger.error(e, exc_info=1)
                if normalize:
                    message = "Movie preview normalization failed."
                else:
                    message = (
                        "Movie preview processing failed "
                        "(normalization disabled)."
                    )
                current_app.logger.error(message)
                deletion_service.remove_preview_file_by_id(
                    instance_id, force=True
                )
                if abort_on_failed:
                    raise PreviewProcessingFailedException(message)
                return None
            preview_file = preview_files_service.update_preview_file(
                instance_id,
                {"extension": "mp4", "original_name": original_file_name},
            )
        elif extension in ALLOWED_FILE_EXTENSION:
            self.save_file_preview(instance_id, uploaded_file, extension)
            preview_file = preview_files_service.update_preview_file(
                instance_id,
                {
                    "extension": extension,
                    "original_name": original_file_name,
                    "status": "ready",
                },
            )

        if preview_file is None:
            current_app.logger.info(
                "Wrong file format, extension: %s", extension
            )
            deletion_service.remove_preview_file_by_id(instance_id)
            if abort_on_failed:
                raise WrongParameterException(
                    f"Wrong file format, extension: {extension}"
                )
        else:
            self.emit_app_preview_event(instance_id)
        return preview_file


class CreatePreviewFilePictureResource(
    BaseNewPreviewFilePicture, MethodView, ArgsMixin
):

    @jwt_required()
    @swag_from(SPECS["CreatePreviewFilePictureResource_post"])
    def post(self, instance_id):
        """
        Create preview file
        """
        self.is_allowed(instance_id)

        if "file" not in request.files:
            raise WrongParameterException("File not provided.")

        return (
            self.process_uploaded_file(
                instance_id, request.files["file"], abort_on_failed=True
            ),
            201,
        )

    def is_allowed(self, preview_file_id):
        """
        Make sure that the user can work on the task of the preview file,
        and return True. If the preview file already has an uploaded file,
        raise PreviewFileReuploadNotAllowedException. If the user cannot
        work on the task, raise PermissionDenied.
        """
        preview_file = files_service.get_preview_file(preview_file_id)
        if preview_file["original_name"]:
            current_app.logger.info(
                f"Reupload of an existing preview file ({preview_file_id}) not allowed."
            )
            raise PreviewFileReuploadNotAllowedException

        permissions_service.check_task_work_access(preview_file["task_id"])
        return True


class BaseBatchComment(BaseNewPreviewFilePicture, ArgsMixin):
    """
    Base class to add comments, previews and attachments.
    """

    def get_comments_args(self):
        """
        Return the arguments of the comments.
        """
        if request.is_json:
            return self.get_args(
                [
                    {
                        "name": "comments",
                        "required": True,
                        "default": [],
                        "type": dict,
                        "action": "append",
                        "help": "List of comments to add",
                    }
                ],
            )
        else:
            args = self.get_args(
                [
                    {
                        "name": "comments",
                        "required": True,
                        "default": "[]",
                        "help": "List of comments to add",
                    }
                ],
            )
            try:
                args["comments"] = json.loads(args["comments"])
            except ValueError:
                raise WrongParameterException("comments is not valid JSON.")
            return args

    def check_comments(self, comments, required_fields):
        """
        Make sure that each comment has the required fields, and that its
        created_at, checklist and links have the type that the creation
        reads. Thus, a comment of a bad shape refuses the request before the
        first comment is created.
        """
        if not isinstance(comments, list):
            raise WrongParameterException("comments must be a list.")
        for i, comment in enumerate(comments):
            for field in required_fields:
                if not isinstance(comment, dict) or not isinstance(
                    comment.get(field), str
                ):
                    raise WrongParameterException(
                        f"Comment {i} must be an object with a {field}."
                    )
            for field, expected_type, expected in (
                ("created_at", str, "a date"),
                ("checklist", list, "a list"),
                ("links", list, "a list of texts"),
            ):
                value = comment.get(field)
                if value is not None and not isinstance(value, expected_type):
                    raise WrongParameterException(
                        f"The {field} of comment {i} must be {expected}."
                    )
            if not all(
                isinstance(link, str) for link in comment.get("links") or []
            ):
                raise WrongParameterException(
                    f"The links of comment {i} must be a list of texts."
                )

    def get_comment_files(self, kind, index):
        """
        Return the uploaded files of the given kind (attachment_file or
        preview_file) for the comment at the given index of the batch. The
        name of the form field is kind-index or kind-index-position.
        """
        # A digit after the index is the name of another comment: 1 and 10.
        pattern = re.compile(rf"{kind}-{index}(?!\d)")
        return {
            name: uploaded_file
            for name, uploaded_file in request.files.items()
            if pattern.match(name)
        }

    def process_comments(self, task_id=None):
        """
        Create the comments of the request, with their attachments and their
        previews from the uploaded files. Return the new comments and the 201
        status.
        """
        args = self.get_comments_args()
        required_fields = ["task_status_id", "text"]

        if task_id is None:
            required_fields.append("task_id")
        else:
            permissions_service.check_task_action_access(task_id)
        self.check_comments(args["comments"], required_fields)

        # Check all the comments before the first write. Then, if the route
        # refuses one comment, it posts no part of the batch.
        for i, comment in enumerate(args["comments"]):
            if task_id is None:
                permissions_service.check_task_action_access(
                    comment["task_id"]
                )
            if self.get_comment_files("preview_file", i):
                permissions_service.check_task_work_access(
                    task_id or comment["task_id"]
                )

            project_id = tasks_service.get_task(task_id or comment["task_id"])[
                "project_id"
            ]
            permissions_service.resolve_project_role(project_id)
            permissions_service.check_task_status_access(
                comment["task_status_id"], project_id
            )

            if not permissions.has_manager_permissions():
                comment["person_id"] = None
                comment["created_at"] = None

            comments_service.check_comment(
                comment.get("person_id"),
                task_id or comment["task_id"],
                comment["task_status_id"],
                comment.get("created_at"),
            )

        # The hashtags do not post the text again on a task that the batch
        # posts it on.
        posted_comments = {
            (str(task_id or comment["task_id"]), comment["text"])
            for comment in args["comments"]
        }
        new_comments = []
        for i, comment in enumerate(args["comments"]):
            new_comment = comments_service.create_comment(
                comment.get("person_id", None),
                task_id or comment["task_id"],
                comment["task_status_id"],
                comment["text"],
                comment.get("checklist", []),
                self.get_comment_files("attachment_file", i),
                comment.get("created_at", None),
                comment.get("links", []),
                posted_comments=posted_comments,
            )

            new_comment["preview_files"] = []
            for uploaded_preview_file in self.get_comment_files(
                "preview_file", i
            ).values():
                new_preview_file = (
                    comments_service.add_preview_file_to_comment(
                        new_comment["id"],
                        new_comment["person_id"],
                        task_id or comment["task_id"],
                    )
                )
                new_preview_file = self.process_uploaded_file(
                    new_preview_file["id"],
                    uploaded_preview_file,
                    abort_on_failed=False,
                )
                if new_preview_file:
                    new_comment["preview_files"].append(new_preview_file)

            new_comments.append(new_comment)

        return new_comments, 201


class AddTaskBatchCommentResource(BaseBatchComment, MethodView):

    @jwt_required()
    @swag_from(SPECS["AddTaskBatchCommentResource_post"])
    def post(self, task_id):
        """
        Add task batch comments
        """
        return self.process_comments(task_id)


class AddTasksBatchCommentResource(BaseBatchComment, MethodView):

    @jwt_required()
    @swag_from(SPECS["AddTasksBatchCommentResource_post"])
    def post(self):
        """
        Add tasks batch comments
        """
        return self.process_comments()


class BasePreviewFileResource(MethodView):
    """
    Base class to download a preview file.
    """

    def __init__(self):
        MethodView.__init__(self)
        self.preview_file = None
        self.last_modified = None

    def is_allowed(self, preview_file_id):
        """
        Load the preview file and its last modification date. If the user
        cannot access its task, raise PermissionDenied.
        """
        self.preview_file = files_service.get_preview_file_for_access(
            preview_file_id
        )
        permissions_service.check_task_access(self.preview_file["task_id"])
        self.last_modified = date_helpers.get_datetime_from_string(
            self.preview_file["updated_at"]
        )


class PreviewFileMovieResource(BasePreviewFileResource):
    """
    Download a movie preview.
    """

    @jwt_required()
    @swag_from(SPECS["PreviewFileMovieResource_get"])
    def get(self, instance_id):
        """
        Get preview movie
        """
        self.is_allowed(instance_id)

        try:
            return send_movie_file(
                instance_id,
                last_modified=self.last_modified,
                preview_file=self.preview_file,
            )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Movie file was not found for: {instance_id}"
                )
            raise PreviewFileNotFoundException


class PreviewFileLowMovieResource(BasePreviewFileResource):
    """
    Download the low definition version of a movie preview.
    """

    @jwt_required()
    @swag_from(SPECS["PreviewFileLowMovieResource_get"])
    def get(self, instance_id):
        """
        Get preview lowdef movie
        """
        self.is_allowed(instance_id)

        try:
            # If this version is missing, send_movie_file already tries the
            # full quality version, then the source.
            return send_movie_file(
                instance_id,
                lowdef=True,
                last_modified=self.last_modified,
                preview_file=self.preview_file,
            )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Movie file was not found for: {instance_id}"
                )
            raise PreviewFileNotFoundException


class PreviewFileSourceMovieResource(BasePreviewFileResource):
    """
    Download the source movie of a preview.
    """

    @jwt_required()
    @swag_from(SPECS["PreviewFileSourceMovieResource_get"])
    def get(self, instance_id):
        """
        Get preview source movie
        """
        self.is_allowed(instance_id)

        try:
            return send_source_movie_file(
                instance_id, last_modified=self.last_modified
            )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Source movie file was not found for: {instance_id}"
                )
            raise PreviewFileNotFoundException


class PreviewFileMovieDownloadResource(BasePreviewFileResource):
    """
    Download a movie preview.
    """

    @jwt_required()
    @swag_from(SPECS["PreviewFileMovieDownloadResource_get"])
    def get(self, instance_id):
        """
        Download preview movie
        """
        self.is_allowed(instance_id)

        try:
            return send_movie_file(
                instance_id,
                as_attachment=True,
                last_modified=self.last_modified,
                preview_file=self.preview_file,
            )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Movie file was not found for: {instance_id}"
                )
            raise PreviewFileNotFoundException


class PreviewFileResource(BasePreviewFileResource):
    """
    Download a generic preview file.
    """

    @jwt_required()
    @swag_from(SPECS["PreviewFileResource_get"])
    def get(self, instance_id, extension):
        """
        Get preview file
        """
        self.is_allowed(instance_id)

        try:
            extension = extension.lower()
            if (
                extension
                not in ALLOWED_PICTURE_EXTENSION | ALLOWED_FILE_EXTENSION
            ):
                raise WrongParameterException(
                    f"Extension not allowed: {extension}"
                )
            if extension == "png":
                return send_preview_picture_file(
                    "original", instance_id, last_modified=self.last_modified
                )
            elif extension == "pdf":
                mimetype = "application/pdf"
                return send_preview_standard_file(
                    instance_id,
                    extension,
                    mimetype=mimetype,
                    last_modified=self.last_modified,
                )
            else:
                return send_preview_standard_file(
                    instance_id, extension, last_modified=self.last_modified
                )

        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Non-movie file was not found for: {instance_id}"
                )
            raise PreviewFileNotFoundException


class PreviewFileDownloadResource(BasePreviewFileResource):
    """
    Download a generic preview file as an attachment.
    """

    @jwt_required()
    @swag_from(SPECS["PreviewFileDownloadResource_get"])
    def get(self, instance_id):
        """
        Download preview file
        """
        self.is_allowed(instance_id)

        extension = self.preview_file["extension"]

        try:
            if extension == "png":
                return send_preview_picture_file(
                    "original",
                    instance_id,
                    as_attachment=True,
                    last_modified=self.last_modified,
                )
            elif extension == "pdf":
                mimetype = "application/pdf"
                return send_preview_standard_file(
                    instance_id,
                    extension,
                    mimetype=mimetype,
                    as_attachment=True,
                    last_modified=self.last_modified,
                )
            if extension == "mp4":
                return send_movie_file(
                    instance_id,
                    as_attachment=True,
                    last_modified=self.last_modified,
                    preview_file=self.preview_file,
                )
            else:
                return send_preview_standard_file(
                    instance_id,
                    extension,
                    as_attachment=True,
                    last_modified=self.last_modified,
                )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Standard file was not found for: {instance_id}"
                )
            raise PreviewFileNotFoundException


class AttachmentThumbnailResource(MethodView):

    def __init__(self):
        MethodView.__init__(self)
        self.attachment_file = None

    def is_allowed(self, attachment_id):
        self.attachment_file = attachment_files_service.get_attachment_file(
            attachment_id
        )
        if self.attachment_file["comment_id"] is not None:
            permissions_service.check_comment_attachment_access(
                self.attachment_file
            )
        elif self.attachment_file["chat_message_id"] is not None:
            message = chats_service.get_chat_message(
                self.attachment_file["chat_message_id"]
            )
            chat = chats_service.get_chat_by_id(message["chat_id"])
            permissions_service.check_chat_access(chat["object_id"])
        else:
            raise permissions.PermissionDenied
        return True

    @jwt_required()
    @swag_from(SPECS["AttachmentThumbnailResource_get"])
    def get(self, attachment_file_id):
        """
        Get attachment thumbnail
        """
        self.is_allowed(attachment_file_id)

        try:
            return send_picture_file(
                "thumbnails",
                attachment_file_id,
                last_modified=date_helpers.get_datetime_from_string(
                    self.attachment_file["updated_at"]
                ),
            )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Picture file was not found for attachment: {attachment_file_id}"
                )
            raise PreviewFileNotFoundException


class BasePreviewPictureResource(BasePreviewFileResource):
    """
    Base class to download a thumbnail.
    """

    def __init__(self, picture_type):
        BasePreviewFileResource.__init__(self)
        self.picture_type = picture_type

    @jwt_required()
    @swag_from(SPECS["BasePreviewPictureResource_get"])
    def get(self, instance_id):
        """
        Get preview thumbnail
        """
        self.is_allowed(instance_id)

        try:
            return send_preview_picture_file(
                self.picture_type,
                instance_id,
                last_modified=self.last_modified,
            )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Picture file was not found for: {instance_id}"
                )
            raise PreviewFileNotFoundException


class BasePreviewFileThumbnailResource(BasePreviewPictureResource):
    """
    Base class to download the thumbnail of a preview file.
    """

    def is_allowed(self, preview_file_id):
        self.preview_file = files_service.get_preview_file_for_access(
            preview_file_id
        )
        task = tasks_service.get_task(self.preview_file["task_id"])
        entity = entities_service.get_entity(task["entity_id"])
        permissions_service.resolve_project_role(task["project_id"])
        if (
            entity["preview_file_id"] != preview_file_id
            or not entity["is_shared"]
            or permissions.has_vendor_permissions()
        ):
            permissions_service.check_project_access(task["project_id"])
            permissions_service.check_entity_access(task["entity_id"])
        self.last_modified = date_helpers.get_datetime_from_string(
            self.preview_file["updated_at"]
        )


class PreviewFileThumbnailResource(BasePreviewFileThumbnailResource):

    def __init__(self):
        BasePreviewPictureResource.__init__(self, "thumbnails")


class PreviewFileTileResource(BasePreviewPictureResource):
    def __init__(self):
        BasePreviewPictureResource.__init__(self, "tiles")

    @jwt_required()
    @swag_from(SPECS["PreviewFileTileResource_get"])
    def get(self, instance_id):
        """
        Get the tile sheet of a movie preview
        """
        try:
            return super().get(instance_id)
        except PreviewFileNotFoundException:
            preview_maintenance_service.generate_tile_later(instance_id)
            raise


class PreviewFilePreviewResource(BasePreviewPictureResource):
    """
    Download the smaller version of the uploaded image.
    """

    def __init__(self):
        BasePreviewPictureResource.__init__(self, "previews")


class PreviewFileThumbnailSquareResource(BasePreviewFileThumbnailResource):
    def __init__(self):
        BasePreviewPictureResource.__init__(self, "thumbnails-square")


class PreviewFileOriginalResource(BasePreviewFileThumbnailResource):
    def __init__(self):
        BasePreviewPictureResource.__init__(self, "original")


class BaseThumbnailResource(MethodView):
    """
    Base class to post and get a thumbnail.
    """

    def __init__(
        self,
        data_type,
        get_model_func,
        update_model_func,
        size=thumbnail_utils.RECTANGLE_SIZE,
    ):
        MethodView.__init__(self)
        self.data_type = data_type
        self.get_model_func = get_model_func
        self.update_model_func = update_model_func
        self.size = size
        self.model = None
        self.last_modified = None

    def is_exist(self, instance_id):
        self.model = self.get_model_func(instance_id)

    def check_allowed_to_post(self, instance_id):
        permissions.check_admin_permissions()

    def check_allowed_to_get(self, instance_id):
        if not self.model["has_avatar"]:
            raise NotFound

    def prepare_creation(self, instance_id):
        self.model = self.update_model_func(instance_id, {"has_avatar": True})

    def emit_event(self, instance_id):
        model_name = self.data_type[:-1]
        events.emit(
            f"{model_name}:set-thumbnail",
            {f"{model_name}_id": instance_id},
        )

    @jwt_required()
    @swag_from(SPECS["BaseThumbnailResource_post"])
    def post(self, instance_id):
        """
        Create thumbnail
        """
        self.is_exist(instance_id)
        self.check_allowed_to_post(instance_id)

        if "file" not in request.files:
            raise WrongParameterException("File not provided.")

        tmp_folder = config.TMP_DIR
        uploaded_file = request.files["file"]
        thumbnail_path = thumbnail_utils.save_file(
            tmp_folder, instance_id, uploaded_file
        )
        preview_files_service.store_thumbnail(
            instance_id, thumbnail_path, self.size
        )

        # Mark the avatar as present only after the storage of the thumbnail.
        # Thus a missing or invalid file, or a storage failure, cannot leave
        # has_avatar set without a picture. Each read would then get a 404.
        self.prepare_creation(instance_id)
        preview_files_service.clear_variant_from_cache(
            instance_id, "thumbnails"
        )

        thumbnail_url_path = thumbnail_utils.url_path(
            self.data_type, instance_id
        )
        self.emit_event(instance_id)
        return {"thumbnail_path": thumbnail_url_path}, 201

    @jwt_required()
    @swag_from(SPECS["BaseThumbnailResource_get"])
    def get(self, instance_id):
        """
        Get thumbnail
        """
        self.is_exist(instance_id)
        self.check_allowed_to_get(instance_id)

        try:
            return send_picture_file(
                "thumbnails",
                instance_id,
                last_modified=date_helpers.get_datetime_from_string(
                    self.model["updated_at"]
                ),
            )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Thumbnail file was not found for: {instance_id}"
                )
            raise PreviewFileNotFoundException
        except IOError as e:
            current_app.logger.error(e)
            raise PreviewFileNotFoundException


class PersonThumbnailResource(BaseThumbnailResource):

    def __init__(self):
        BaseThumbnailResource.__init__(
            self,
            "persons",
            persons_service.get_person,
            persons_service.update_person,
            thumbnail_utils.BIG_SQUARE_SIZE,
        )

    def check_allowed_to_post(self, instance_id):
        permissions_service.check_person_access(instance_id)

    def prepare_creation(self, instance_id):
        self.model = self.update_model_func(
            instance_id, {"has_avatar": True}, bypass_protected_accounts=True
        )


class OrganisationThumbnailResource(BaseThumbnailResource):

    def __init__(self):
        BaseThumbnailResource.__init__(
            self,
            "organisations",
            organisation_service.get_organisation,
            organisation_service.update_organisation,
            thumbnail_utils.BIG_SQUARE_SIZE,
        )

    def is_exist(self, organisation_id):
        # The route serves the thumbnail stored under the given id: another id
        # would give the thumbnail of a preview file.
        self.model = organisation_service.get_organisation()
        if self.model["id"] != organisation_id:
            raise NotFound


class ProjectThumbnailResource(BaseThumbnailResource):
    def __init__(self):
        BaseThumbnailResource.__init__(
            self,
            "projects",
            projects_service.get_project,
            projects_service.update_project,
            thumbnail_utils.BIG_SQUARE_SIZE,
        )

    def check_allowed_to_get(self, instance_id):
        super().check_allowed_to_get(instance_id)
        permissions_service.check_project_access(instance_id)

    def check_allowed_to_post(self, instance_id):
        return permissions_service.check_manager_project_access(instance_id)


class ReadOnlyProjectThumbnailResource(ProjectThumbnailResource):
    """
    Serve the thumbnail of a project at its display URL. Uploads go to the
    path without extension. Thus this resource serves only reads, and only
    one place describes the upload permission. A POST gets a 405 with a
    pointer, and not a misleading 404 from the routing.
    """

    # flasgger accepts only a set here. A list makes /openapi.json crash.
    methods = {"GET", "POST"}

    @jwt_required()
    def post(self, instance_id):
        """
        Uploads are not allowed on the display url.
        """
        return {
            "error": True,
            "message": "Upload project thumbnails on the url without "
            "extension: /pictures/thumbnails/projects/<project_id>.",
        }, 405


class SetMainPreviewResource(MethodView, ArgsMixin):
    """
    Set the given preview as the main preview of the related entity. The
    entity uses this preview as its illustration.
    """

    @jwt_required()
    @swag_from(SPECS["SetMainPreviewResource_put"])
    def put(self, preview_file_id):
        """
        Set main preview
        """
        body = validation_utils.validate_request_body(PreviewFileUploadSchema)
        frame_number = body.frame_number
        preview_file = files_service.get_preview_file(preview_file_id)
        task = tasks_service.get_task(preview_file["task_id"])
        permissions_service.check_project_access(task["project_id"])
        permissions_service.check_entity_access(task["entity_id"])
        # Clients review content but must not change the illustration of an
        # entity.
        if permissions.has_client_permissions():
            raise permissions.PermissionDenied
        if frame_number is not None:
            if preview_file["extension"] != "mp4":
                raise WrongParameterException(
                    "Can't use a given frame on non movie preview"
                )
            preview_files_service.dispatch_frame_extraction(
                preview_file, frame_number, no_job=self.get_no_job()
            )
        entity = tasks_service.update_entity_preview(
            task["entity_id"],
            preview_file_id,
        )
        return entity


class UpdatePreviewPositionResource(MethodView, ArgsMixin):
    """
    Change the order of the previews of one revision.
    """

    @jwt_required()
    @swag_from(SPECS["UpdatePreviewPositionResource_put"])
    def put(self, preview_file_id):
        """
        Update preview position
        """
        body = validation_utils.validate_request_body(
            PreviewFilePositionSchema
        )
        preview_file = files_service.get_preview_file(preview_file_id)
        permissions_service.check_task_work_access(preview_file["task_id"])
        return preview_files_service.update_preview_file_position(
            preview_file_id, body.position
        )


class UpdatePreviewTrimResource(MethodView, ArgsMixin):
    """
    Set the in/out handles of a preview file. The extra previews of a
    revision have their own timeline, so they have their own trim. The main
    preview uses the trim of the shot.
    """

    @jwt_required()
    @swag_from(SPECS["UpdatePreviewTrimResource_put"])
    def put(self, preview_file_id):
        """
        Update preview trim
        """
        body = validation_utils.validate_request_body(PreviewFileTrimSchema)
        trim = {key: getattr(body, key) for key in body.model_fields_set}
        preview_file = files_service.get_preview_file(preview_file_id)
        task = tasks_service.get_task(preview_file["task_id"])
        entity = entities_service.get_entity(task["entity_id"])
        # Same rule as for the trim of the shot (saved in the shot data):
        # managers, the creator of the entity and supervisors without
        # departments.
        permissions_service.check_metadata_department_access(
            entity, {"data": trim}
        )
        return preview_files_service.update_preview_file_trim(
            preview_file_id, trim
        )


class UpdateAnnotationsResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["UpdateAnnotationsResource_put"])
    def put(self, preview_file_id):
        """
        Update preview annotations
        """
        preview_file = files_service.get_preview_file(preview_file_id)
        task = tasks_service.get_task(preview_file["task_id"])
        permissions_service.check_project_access(task["project_id"])
        is_manager = permissions.has_manager_permissions()
        is_client = permissions.has_client_permissions()
        is_supervisor_allowed = False
        if permissions.has_supervisor_permissions():
            user_departments = persons_service.get_current_user(
                relations=True
            )["departments"]
            if (
                user_departments == []
                or task_types_service.get_task_type(task["task_type_id"])[
                    "department_id"
                ]
                in user_departments
            ):
                is_supervisor_allowed = True

        if not (is_manager or is_client or is_supervisor_allowed):
            raise permissions.PermissionDenied

        body = validation_utils.validate_request_body(AnnotationsUpdateSchema)
        user = persons_service.get_current_user()
        return preview_annotations_service.update_preview_file_annotations(
            user["id"],
            task["project_id"],
            preview_file_id,
            additions=body.additions,
            updates=body.updates,
            deletions=body.deletions,
        )


class RunningPreviewFiles(MethodView, ArgsMixin):
    """
    Get all the preview files of open productions with the processing,
    broken or missing state.
    """

    @jwt_required()
    @swag_from(SPECS["RunningPreviewFiles_get"])
    def get(self):
        """
        Get running preview files
        """
        permissions.check_admin_permissions()
        args = self.get_args(
            [
                ("cursor_preview_file_id", None, False),
                ("limit", None, False, int),
            ],
        )
        cursor_preview_file_id = args["cursor_preview_file_id"]
        limit = args["limit"]

        if cursor_preview_file_id is not None and not fields.is_valid_id(
            cursor_preview_file_id
        ):
            raise WrongParameterException(
                "The cursor_preview_file_id parameter is not a valid id"
            )

        return preview_files_service.get_running_preview_files(
            cursor_preview_file_id=cursor_preview_file_id,
            limit=limit,
        )


class ExtractFrameFromPreview(MethodView):
    """
    Extract the current frame of the preview.
    """

    @jwt_required()
    @swag_from(SPECS["ExtractFrameFromPreview_get"])
    def get(self, preview_file_id):
        """
        Extract frame from preview
        """
        args = validation_utils.validate_request_body(ExtractFrameSchema)
        preview_file = files_service.get_preview_file(preview_file_id)
        task = tasks_service.get_task(preview_file["task_id"])
        permissions_service.check_manager_project_access(task["project_id"])
        extracted_frame_path = (
            preview_files_service.extract_frame_from_preview_file(
                preview_file, args.frame_number
            )
        )
        if extracted_frame_path is None:
            return {"error": "preview file binary is not available"}, 404
        try:
            return flask_send_file(
                extracted_frame_path,
                conditional=True,
                mimetype="image/png",
                as_attachment=False,
                download_name=os.path.basename(extracted_frame_path),
            )
        finally:
            os.remove(extracted_frame_path)


class ExtractAnnotatedFrameFromPreview(MethodView):
    """
    Extract a frame (movie) or the picture itself, with its matching
    annotation rendered on top.
    """

    @jwt_required()
    @swag_from(SPECS["ExtractAnnotatedFrameFromPreview_get"])
    def get(self, preview_file_id):
        """
        Extract annotated frame from preview
        """
        args = validation_utils.validate_request_body(
            ExtractAnnotatedFrameSchema
        )
        preview_file = files_service.get_preview_file(preview_file_id)
        task = tasks_service.get_task(preview_file["task_id"])
        permissions_service.check_manager_project_access(task["project_id"])
        extracted_frame_path = preview_annotations_service.extract_annotation_frame_from_preview_file(
            preview_file, args.frame_number
        )
        if extracted_frame_path is None:
            return {"error": "preview file binary is not available"}, 404
        try:
            return flask_send_file(
                extracted_frame_path,
                conditional=True,
                mimetype="image/png",
                as_attachment=False,
                download_name=os.path.basename(extracted_frame_path),
            )
        finally:
            os.remove(extracted_frame_path)


def _serve_annotated_frames_bundle(
    preview_file_id, build_bundle, mimetype, file_extension
):
    """
    Run the common flow of the two bulk download resources (zip and PDF):

    - check the permissions,
    - build the bundle with the service,
    - send it as an attachment named
      `{preview_base_name}_annotated_frames.{ext}`.
    """
    preview_file = files_service.get_preview_file(preview_file_id)
    task = tasks_service.get_task(preview_file["task_id"])
    permissions_service.check_manager_project_access(task["project_id"])
    bundle_path = build_bundle(preview_file)
    if bundle_path is None:
        return {"error": "preview file binary is not available"}, 404
    base_name = os.path.splitext(
        preview_files_service.get_preview_file_name(preview_file_id)
    )[0]
    download_name = f"{base_name}_annotated_frames.{file_extension}"
    try:
        return flask_send_file(
            bundle_path,
            conditional=True,
            mimetype=mimetype,
            as_attachment=True,
            download_name=download_name,
        )
    finally:
        os.remove(bundle_path)


class ExtractAllAnnotatedFramesFromPreview(MethodView):
    """
    Build a zip archive that contains all the annotated frames (movie) or
    all the annotated copies of the picture preview.
    """

    @jwt_required()
    @swag_from(SPECS["ExtractAllAnnotatedFramesFromPreview_get"])
    def get(self, preview_file_id):
        """
        Extract all annotated frames from preview as a zip
        """
        return _serve_annotated_frames_bundle(
            preview_file_id,
            preview_annotations_service.extract_all_annotation_frames_from_preview_file,
            mimetype="application/zip",
            file_extension="zip",
        )


class ExtractAllAnnotatedFramesAsPdfFromPreview(MethodView):
    """
    Build a multi-page PDF that contains all the annotated frames (movie)
    or all the annotated copies of the picture preview.
    """

    @jwt_required()
    @swag_from(SPECS["ExtractAllAnnotatedFramesAsPdfFromPreview_get"])
    def get(self, preview_file_id):
        """
        Extract all annotated frames from preview as a PDF
        """
        return _serve_annotated_frames_bundle(
            preview_file_id,
            preview_annotations_service.extract_all_annotation_frames_pdf_from_preview_file,
            mimetype="application/pdf",
            file_extension="pdf",
        )


class ExtractTileFromPreview(MethodView):
    """
    Extract a tile from a preview file.
    """

    @jwt_required()
    @swag_from(SPECS["ExtractTileFromPreview_get"])
    def get(self, preview_file_id):
        """
        Extract tile from preview
        """
        preview_file = files_service.get_preview_file(preview_file_id)
        permissions_service.check_task_access(preview_file["task_id"])
        extracted_tile_path = (
            preview_files_service.extract_tile_from_preview_file(preview_file)
        )
        if extracted_tile_path is None:
            return {"error": "preview file binary is not available"}, 404
        preview_files_service.store_tile(preview_file_id, extracted_tile_path)
        try:
            return flask_send_file(
                extracted_tile_path,
                conditional=True,
                mimetype="image/png",
                as_attachment=False,
                download_name=os.path.basename(extracted_tile_path),
            )
        finally:
            os.remove(extracted_tile_path)


class CreatePreviewBackgroundFileResource(MethodView):
    """
    Main resource to add a preview background file. It stores the file and
    generates a PNG thumbnail.
    """

    @jwt_required()
    @swag_from(SPECS["CreatePreviewBackgroundFileResource_post"])
    def post(self, instance_id):
        """
        Create preview background file
        """
        self.check_permissions(instance_id)

        preview_background_file = files_service.get_preview_background_file(
            instance_id
        )

        if "file" not in request.files:
            raise WrongParameterException("File not provided.")

        uploaded_file = request.files["file"]

        file_name_parts = uploaded_file.filename.split(".")
        extension = file_name_parts.pop().lower()
        original_file_name = ".".join(file_name_parts)

        if extension in ALLOWED_PREVIEW_BACKGROUND_EXTENSION:
            metadata = preview_files_service.save_preview_background_file(
                instance_id, uploaded_file, extension
            )
            preview_background_file = (
                files_service.update_preview_background_file(
                    instance_id,
                    {
                        "extension": extension,
                        "original_name": original_file_name,
                        "file_size": metadata["file_size"],
                    },
                )
            )
            files_service.clear_preview_background_file_cache(instance_id)
            if preview_background_file["is_default"]:
                files_service.reset_default_preview_background_files(
                    instance_id
                )
            self.emit_preview_background_file_event(preview_background_file)
            return preview_background_file, 201

        else:
            current_app.logger.info(
                f"Wrong file format, extension: {extension}"
            )
            deletion_service.remove_empty_preview_background_file(instance_id)
            raise WrongParameterException(
                f"Wrong file format, extension: {extension}"
            )

    def check_permissions(self, instance_id):
        """
        Make sure that the user has the permissions to add a preview
        background file.
        """
        return permissions.check_admin_permissions()

    def emit_preview_background_file_event(self, preview_background_file):
        """
        Emit an event for each new preview background file.
        """
        events.emit(
            "preview-background-file:update",
            {"preview_background_file_id": preview_background_file["id"]},
        )
        events.emit(
            "preview-background-file:add-file",
            {
                "preview_background_file_id": preview_background_file["id"],
                "extension": preview_background_file["extension"],
            },
        )


class PreviewBackgroundFileResource(MethodView):
    """
    Main resource to download a preview background file.
    """

    @jwt_required()
    @swag_from(SPECS["PreviewBackgroundFileResource_get"])
    def get(self, instance_id, extension):
        """
        Get preview background file
        """
        preview_background_file = files_service.get_preview_background_file(
            instance_id
        )

        extension = extension.lower()
        if preview_background_file["extension"] != extension:
            raise PreviewBackgroundFileNotFoundException

        try:
            return send_picture_file(
                "preview-backgrounds",
                instance_id,
                extension=extension,
                download_name=f"{preview_background_file['original_name']}.{extension}",
                last_modified=date_helpers.get_datetime_from_string(
                    preview_background_file["updated_at"]
                ),
            )
        except FileNotFound:
            if config.LOG_FILE_NOT_FOUND:
                current_app.logger.error(
                    f"Preview background file was not found for: {instance_id}"
                )
            raise PreviewBackgroundFileNotFoundException


class PreviewBackgroundFileThumbnailResource(BaseThumbnailResource):
    def __init__(self):
        BaseThumbnailResource.__init__(
            self,
            "preview-backgrounds",
            files_service.get_preview_background_file,
            files_service.update_preview_background_file,
        )

    def check_allowed_to_get(self, preview_background_file_id):
        return True

    @jwt_required()
    def post(self, instance_id):
        """
        Uploads are not allowed on the display url.
        """
        return {
            "error": True,
            "message": "Preview backgrounds are uploaded through "
            "/pictures/preview-background-files/<preview_background_file_id>.",
        }, 405
