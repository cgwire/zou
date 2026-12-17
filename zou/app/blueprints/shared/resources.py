from flask import g, request
from flask.views import MethodView
from flask_fs.errors import FileNotFound

from zou.app.blueprints.file_responses import (
    ALLOWED_FILE_EXTENSION,
    ALLOWED_PICTURE_EXTENSION,
    send_attachment_file,
    send_movie_file,
    send_picture_file,
    send_playlist_zip,
    send_preview_picture_file,
    send_preview_standard_file,
)
from zou.app.blueprints.shared.decorators import (
    require_valid_playlist_share_link,
)
from zou.app.blueprints.shared.schemas import (
    CreateGuestCommentSchema,
    CreateGuestSchema,
    EditGuestCommentSchema,
    GuestActionSchema,
    UpdateGuestAnnotationsSchema,
)
from zou.app.exceptions import (
    AttachmentFileNotFoundException,
    PersonNotFoundException,
    PlaylistShareLinkNotFoundException,
    PreviewFileNotFoundException,
    TaskStatusNotFoundException,
    WrongParameterException,
)
from zou.app.services import (
    comments_service,
    files_service,
    persons_service,
    playlist_sharing_service,
    playlists_service,
    preview_annotations_service,
    projects_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils import date_helpers, permissions, validation
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")

# The share page of Kitsu shows these files from the originals route and from
# the download route. A movie has its own route to play.
DISPLAYED_EXTENSIONS = ALLOWED_PICTURE_EXTENSION | {
    "diff",
    "gif",
    "glb",
    "gltf",
    "md",
    "mp3",
    "pdf",
    "wav",
}


def check_file_allowed(extension):
    """
    If the share link does not allow the downloads, refuse each file that
    the page does not show.
    """
    if (
        not g.playlist_share_link["can_download"]
        and extension not in DISPLAYED_EXTENSIONS
    ):
        raise permissions.PermissionDenied


class SharedPlaylistResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistResource_get"])
    def get(self, token):
        """
        Get shared playlist
        """
        playlist = playlist_sharing_service.get_share_link_playlist(
            g.playlist_share_link
        )
        return playlist_sharing_service.enrich_shots_with_entity_info(playlist)


class SharedPlaylistGuestResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistGuestResource_post"])
    def post(self, token):
        """
        Create or retrieve guest for shared playlist
        """
        # A guest exists only to write.
        if not g.playlist_share_link.get("can_comment", True):
            return {"error": "Comments are disabled for this link"}, 403

        body = validation.validate_request_body(CreateGuestSchema)

        # If the body gives a guest_id, use that guest again, but only if
        # this share link created it. A guest UUID that leaked from another
        # link must not give access here.
        if body.guest_id is not None:
            try:
                guest = playlist_sharing_service.get_guest_for_share_link(
                    str(body.guest_id), g.playlist_share_link
                )
                return guest
            except (
                PersonNotFoundException,
                PlaylistShareLinkNotFoundException,
            ):
                # If the guest is unknown or comes from another link,
                # create a new guest.
                pass

        guest = playlist_sharing_service.create_guest(
            token, body.first_name, body.last_name
        )
        playlist_sharing_service.bind_guest_to_browser(guest["id"])
        return guest, 201


class SharedPlaylistCommentsResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistCommentsResource_get"])
    def get(self, token):
        """
        List shared playlist comments
        """
        share_link = g.playlist_share_link
        playlist = playlists_service.get_playlist_with_preview_file_revisions(
            share_link["playlist_id"]
        )
        task_ids = {
            shot.get("preview_file_task_id")
            for shot in playlist.get("shots", [])
            if shot.get("preview_file_task_id")
        }
        comments = []
        for task_id in task_ids:
            comments.extend(
                playlist_sharing_service.get_shared_task_comments(task_id)
            )
        return comments

    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistCommentsResource_post"])
    def post(self, token):
        """
        Post comment on shared playlist
        """
        share_link = g.playlist_share_link
        if not share_link.get("can_comment", True):
            return {"error": "Comments are disabled for this link"}, 403

        body = validation.validate_request_body(CreateGuestCommentSchema)
        guest_id = str(body.guest_id)
        task_id = str(body.task_id)
        task_status_id = str(body.task_status_id)

        try:
            playlist_sharing_service.get_guest_for_share_link(
                guest_id, g.playlist_share_link
            )
        except (PersonNotFoundException, PlaylistShareLinkNotFoundException):
            return {"error": "Guest not part of this shared playlist"}, 403

        playlist = playlist_sharing_service.get_shared_playlist(token)
        if not _is_task_in_playlist(playlist, task_id):
            return {"error": "Task not part of this shared playlist"}, 403

        try:
            task_status = task_types_service.get_task_status(task_status_id)
        except TaskStatusNotFoundException:
            return {"error": "Task status not found"}, 400
        project_id = playlist["project_id"]
        if not projects_service.is_task_status_client_allowed(
            project_id, task_status
        ):
            return {"error": "Task status not allowed for guests"}, 400

        comment = comments_service.create_comment(
            person_id=guest_id,
            task_id=task_id,
            task_status_id=task_status_id,
            text=body.text or "",
            checklist=body.checklist or [],
            # A hashtag would post on tasks outside the shared playlist.
            with_hashtags=False,
        )
        return comment, 201


class SharedPlaylistCommentResource(MethodView):
    """
    Edit or delete one comment that a guest wrote.
    """

    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistCommentResource_put"])
    def put(self, token, comment_id):
        """
        Edit guest-owned comment
        """
        share_link = g.playlist_share_link
        if not share_link.get("can_comment", True):
            return {"error": "Comments are disabled for this link"}, 403

        body = validation.validate_request_body(EditGuestCommentSchema)
        # Make the dict that the service expects, without the unset fields.
        # Then the `if "text" in data` and `if "checklist" in data` branches
        # of the service do not replace the existing value with None.
        update_data = {"guest_id": str(body.guest_id)}
        if body.text is not None:
            update_data["text"] = body.text
        if body.checklist is not None:
            update_data["checklist"] = body.checklist
        if body.task_status_id is not None:
            update_data["task_status_id"] = str(body.task_status_id)
        try:
            return playlist_sharing_service.update_guest_comment(
                comment_id, str(body.guest_id), update_data, token
            )
        except playlist_sharing_service.GuestCommentForbidden:
            return {"error": "Forbidden"}, 403
        except playlist_sharing_service.GuestCommentNotFound:
            return {"error": "Comment not found"}, 404

    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistCommentResource_delete"])
    def delete(self, token, comment_id):
        """
        Delete guest-owned comment
        """
        share_link = g.playlist_share_link
        if not share_link.get("can_comment", True):
            return {"error": "Comments are disabled for this link"}, 403

        body = validation.validate_request_body(GuestActionSchema)
        try:
            playlist_sharing_service.delete_guest_comment(
                comment_id, str(body.guest_id), token
            )
            return "", 204
        except playlist_sharing_service.GuestCommentForbidden:
            return {"error": "Forbidden"}, 403
        except playlist_sharing_service.GuestCommentNotFound:
            return {"error": "Comment not found"}, 404


class SharedPlaylistCommentAttachmentsResource(MethodView):
    """
    Add an attachment file to a comment that a guest owns.
    """

    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistCommentAttachmentsResource_post"])
    def post(self, token, comment_id):
        """
        Attach files to a guest-owned comment
        """
        share_link = g.playlist_share_link
        if not share_link.get("can_comment", True):
            return {"error": "Comments are disabled for this link"}, 403

        # Before the form is read: the server stores the body while it reads.
        request.max_content_length = (
            playlist_sharing_service.MAX_ATTACHMENTS_PER_GUEST_COMMENT
            * playlist_sharing_service.MAX_GUEST_ATTACHMENT_SIZE
        )
        guest_id = request.form.get("guest_id") or (
            request.args.get("guest_id")
        )
        try:
            comment = playlist_sharing_service.add_guest_comment_attachments(
                comment_id, guest_id, request.files, token
            )
            return comment, 201
        except playlist_sharing_service.GuestCommentForbidden:
            return {"error": "Forbidden"}, 403
        except playlist_sharing_service.GuestCommentNotFound:
            return {"error": "Comment not found"}, 404


class SharedPlaylistCommentAttachmentResource(MethodView):
    """
    Delete one attachment from a comment that a guest owns.
    """

    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistCommentAttachmentResource_delete"])
    def delete(self, token, comment_id, attachment_file_id):
        """
        Delete an attachment from a guest-owned comment
        """
        share_link = g.playlist_share_link
        if not share_link.get("can_comment", True):
            return {"error": "Comments are disabled for this link"}, 403

        body = validation.validate_request_body(GuestActionSchema)
        try:
            playlist_sharing_service.remove_guest_comment_attachment(
                comment_id, str(body.guest_id), attachment_file_id, token
            )
            return "", 204
        except playlist_sharing_service.GuestCommentForbidden:
            return {"error": "Forbidden"}, 403
        except playlist_sharing_service.GuestCommentNotFound:
            return {"error": "Comment not found"}, 404


class SharedPlaylistAttachmentFileResource(MethodView):
    """
    Download an attachment that belongs to a visible shared comment.
    """

    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistAttachmentFileResource_get"])
    def get(self, token, attachment_file_id, file_name):
        """
        Download attachment file
        """
        try:
            return send_attachment_file(
                playlist_sharing_service.get_shared_attachment(
                    token, attachment_file_id
                )
            )
        except playlist_sharing_service.GuestCommentNotFound:
            return {"error": "Attachment not found"}, 404
        except FileNotFound:
            raise AttachmentFileNotFoundException


class SharedPlaylistAnnotationsResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistAnnotationsResource_put"])
    def put(self, token):
        """
        Update guest annotations for a preview file
        """
        share_link = g.playlist_share_link
        if not share_link.get("can_comment", True):
            return {"error": "Annotations are disabled"}, 403

        body = validation.validate_request_body(UpdateGuestAnnotationsSchema)
        guest_id = str(body.guest_id)
        preview_file_id = str(body.preview_file_id)
        additions = body.additions or []
        updates = body.updates or []
        deletions = body.deletions or []

        try:
            playlist_sharing_service.get_guest_for_share_link(
                guest_id, share_link
            )
        except (PersonNotFoundException, PlaylistShareLinkNotFoundException):
            return {"error": "Guest not part of this shared playlist"}, 403

        if not playlist_sharing_service.is_preview_file_in_shared_playlist(
            token, preview_file_id
        ):
            raise permissions.PermissionDenied

        preview_file = files_service.get_preview_file(preview_file_id)
        task = tasks_service.get_task(preview_file["task_id"])
        return preview_annotations_service.update_preview_file_annotations(
            guest_id,
            task["project_id"],
            preview_file_id,
            additions=additions,
            updates=updates,
            deletions=deletions,
            only_own_objects=True,
        )


def _is_task_in_playlist(playlist, task_id):
    """
    Tell whether the given task ID is the preview task of a shot of the
    playlist. The guest routes use it to limit the guest changes (comments,
    status changes) to the playlist of the share token.
    """
    tid = str(task_id)
    for shot in playlist.get("shots", []) or []:
        if str(shot.get("preview_file_task_id") or "") == tid:
            return True
    return False


class SharedPlaylistPreviewFileResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistPreviewFileResource_get"])
    def get(self, token, preview_file_id):
        """
        Get shared preview file metadata
        """
        if not playlist_sharing_service.is_preview_file_in_shared_playlist(
            token, preview_file_id
        ):
            raise permissions.PermissionDenied
        return files_service.get_preview_file(preview_file_id)


class SharedPlaylistPreviewFileMovieResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistPreviewFileMovieResource_get"])
    def get(self, token, preview_file_id):
        """
        Get shared original movie preview
        """
        if not playlist_sharing_service.is_preview_file_in_shared_playlist(
            token, preview_file_id
        ):
            raise permissions.PermissionDenied
        try:
            return send_movie_file(preview_file_id)
        except FileNotFound:
            raise PreviewFileNotFoundException


class SharedPlaylistPreviewFileThumbnailResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistPreviewFileThumbnailResource_get"])
    def get(self, token, preview_file_id):
        """
        Get shared preview thumbnail
        """
        if not playlist_sharing_service.is_preview_file_in_shared_playlist(
            token, preview_file_id
        ):
            raise permissions.PermissionDenied
        try:
            return send_preview_picture_file("thumbnails", preview_file_id)
        except FileNotFound:
            raise PreviewFileNotFoundException


class SharedPlaylistPersonThumbnailResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistPersonThumbnailResource_get"])
    def get(self, token, person_id):
        """
        Get shared person avatar
        """
        if not playlist_sharing_service.is_person_shown_by_share_link(
            g.playlist_share_link, person_id
        ):
            raise PersonNotFoundException
        person = persons_service.get_person(person_id)
        if not person["has_avatar"]:
            raise PersonNotFoundException
        try:
            return send_picture_file(
                "thumbnails",
                person_id,
                last_modified=date_helpers.get_datetime_from_string(
                    person["updated_at"]
                ),
            )
        except FileNotFound:
            raise PreviewFileNotFoundException


class SharedPlaylistPreviewFileOriginalResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistPreviewFileOriginalResource_get"])
    def get(self, token, preview_file_id):
        """
        Get shared original picture preview
        """
        if not playlist_sharing_service.is_preview_file_in_shared_playlist(
            token, preview_file_id
        ):
            raise permissions.PermissionDenied
        try:
            return send_preview_picture_file("original", preview_file_id)
        except FileNotFound:
            raise PreviewFileNotFoundException


class SharedPlaylistPreviewFileExtensionResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistPreviewFileExtensionResource_get"])
    def get(self, token, preview_file_id, extension):
        """
        Get shared original picture preview for any extension
        """
        if not playlist_sharing_service.is_preview_file_in_shared_playlist(
            token, preview_file_id
        ):
            raise permissions.PermissionDenied
        extension = extension.lower()
        if extension not in ALLOWED_PICTURE_EXTENSION | ALLOWED_FILE_EXTENSION:
            raise WrongParameterException(
                f"Extension not allowed: {extension}"
            )
        if extension != "png":
            # The stored file is the same for each extension of the URL:
            # check the one of the preview file.
            preview_file = files_service.get_preview_file(preview_file_id)
            check_file_allowed(preview_file["extension"])
        try:
            if extension == "png":
                return send_preview_picture_file("original", preview_file_id)
            elif extension == "pdf":
                return send_preview_standard_file(
                    preview_file_id, extension, mimetype="application/pdf"
                )
            else:
                return send_preview_standard_file(preview_file_id, extension)
        except FileNotFound:
            raise PreviewFileNotFoundException


class SharedPlaylistPreviewFileTileResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistPreviewFileTileResource_get"])
    def get(self, token, preview_file_id):
        """
        Get shared movie tile strip
        """
        if not playlist_sharing_service.is_preview_file_in_shared_playlist(
            token, preview_file_id
        ):
            raise permissions.PermissionDenied
        try:
            return send_preview_picture_file("tiles", preview_file_id)
        except FileNotFound:
            raise PreviewFileNotFoundException


class SharedPlaylistPreviewFileDownloadResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistPreviewFileDownloadResource_get"])
    def get(self, token, preview_file_id):
        """
        Download shared preview file
        """
        if not playlist_sharing_service.is_preview_file_in_shared_playlist(
            token, preview_file_id
        ):
            raise permissions.PermissionDenied
        preview_file = files_service.get_preview_file(preview_file_id)
        extension = preview_file["extension"]
        check_file_allowed(extension)
        try:
            if extension == "png":
                return send_preview_picture_file(
                    "original", preview_file_id, as_attachment=True
                )
            elif extension == "pdf":
                return send_preview_standard_file(
                    preview_file_id,
                    extension,
                    mimetype="application/pdf",
                    as_attachment=True,
                )
            elif extension == "mp4":
                return send_movie_file(preview_file_id, as_attachment=True)
            else:
                return send_preview_standard_file(
                    preview_file_id, extension, as_attachment=True
                )
        except FileNotFound:
            raise PreviewFileNotFoundException


class SharedPlaylistZipDownloadResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistZipDownloadResource_get"])
    def get(self, token):
        """
        Download shared playlist zip
        """
        if not g.playlist_share_link["can_download"]:
            raise permissions.PermissionDenied
        return send_playlist_zip(
            playlists_service.get_playlist(
                g.playlist_share_link["playlist_id"]
            )
        )


class SharedPlaylistContextResource(MethodView):
    @require_valid_playlist_share_link()
    @swag_from(SPECS["SharedPlaylistContextResource_get"])
    def get(self, token):
        """
        Get shared playlist context
        """
        return playlist_sharing_service.get_share_link_context(
            g.playlist_share_link
        )
