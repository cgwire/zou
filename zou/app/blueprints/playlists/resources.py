import os

import slugify
from flask import (
    after_this_request,
    request,
    send_file as flask_send_file,
)
from flask.views import MethodView
from flask_jwt_extended import jwt_required
from rq.exceptions import DuplicateJobError

from zou.app import config
from zou.app.blueprints.playlists.schemas import (
    AddEntitiesToPlaylistSchema,
    AddEntityToPlaylistSchema,
    CreatePlaylistShareLinkSchema,
    InviteShareLinkSchema,
    NotifyClientsPlaylistSchema,
    TempPlaylistCreateSchema,
)
from zou.app.exceptions import (
    BuildJobNotFoundException,
    PlaylistShareLinkNotFoundException,
)
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    entities_service,
    notifications_service,
    permissions_service,
    persons_service,
    playlist_builds_service,
    playlist_sharing_service,
    playlists_service,
    preview_files_service,
    projects_service,
    shots_service,
)
from zou.app.stores import queue_store
from zou.app.utils import permissions, validation
from zou.app.utils.openapi import load_specs, swag_from
from zou.utils.movie import EncodingParameters

SPECS = load_specs(__file__, "openapi.yml")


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


class ProjectPlaylistsResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["ProjectPlaylistsResource_get"])
    def get(self, project_id):
        """
        Get project playlists
        """
        permissions_service.check_project_access(project_id)
        permissions_service.block_access_to_vendor()
        page = self.get_page()
        sort_by = self.get_sort_by()
        task_type_id = self.get_text_parameter("task_type_id")
        return playlists_service.all_playlists_for_project(
            project_id,
            for_client=permissions.has_client_permissions(),
            page=page,
            sort_by=sort_by,
            task_type_id=task_type_id,
        )


class EpisodePlaylistsResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["EpisodePlaylistsResource_get"])
    def get(self, project_id, episode_id):
        """
        Get episode playlists
        """
        permissions_service.check_project_access(project_id)
        permissions_service.block_access_to_vendor()
        page = self.get_page()
        sort_by = self.get_sort_by()
        task_type_id = self.get_text_parameter("task_type_id")
        for_entity = self.get_text_parameter("for_entity")
        if episode_id not in ["main", "all"]:
            shots_service.get_episode(episode_id)
        return playlists_service.all_playlists_for_episode(
            project_id,
            episode_id,
            for_client=permissions.has_client_permissions(),
            page=page,
            sort_by=sort_by,
            task_type_id=task_type_id,
            for_entity=for_entity,
        )


class ProjectPlaylistResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["ProjectPlaylistResource_get"])
    def get(self, project_id, playlist_id):
        """
        Get playlist
        """
        permissions_service.check_project_access(project_id)
        # The check refuses the request before the lookup of the ID. Thus a
        # vendor cannot know which playlist IDs belong to the production.
        permissions_service.block_access_to_vendor()
        playlist = playlists_service.get_project_playlist(
            project_id, playlist_id
        )
        permissions_service.check_playlist_read_access(playlist)
        # The web client loads annotations on demand, so remove the large
        # annotation blobs from this payload.
        playlist = playlists_service.get_playlist_with_preview_file_revisions(
            playlist_id, with_annotations=False
        )
        if permissions.has_client_permissions():
            return playlists_service.remove_hidden_task_types(playlist)
        return playlist


class EntityPreviewsResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["EntityPreviewsResource_get"])
    def get(self, entity_id):
        """
        Get entity previews
        """
        entity = entities_service.get_entity(entity_id)
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_entity_access(entity_id)
        return playlists_service.get_entity_previews_by_task_type(
            entity_id, for_client=permissions.has_client_permissions()
        )


class PlaylistAddEntityResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["PlaylistAddEntityResource_post"])
    def post(self, playlist_id):
        """
        Add entity to playlist
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_playlist_update_access(playlist)

        body = validation.validate_request_body(AddEntityToPlaylistSchema)
        permissions_service.check_playlist_entities(
            [{"entity_id": body.entity_id}], playlist
        )
        [entity] = preview_files_service.unpin_foreign_preview_files(
            [
                {
                    "entity_id": str(body.entity_id),
                    "preview_file_id": (
                        str(body.preview_file_id)
                        if body.preview_file_id
                        else None
                    ),
                }
            ]
        )
        updated_playlist = playlists_service.add_entity_to_playlist(
            playlist_id, entity["entity_id"], entity["preview_file_id"]
        )
        return updated_playlist


class PlaylistAddEntitiesResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["PlaylistAddEntitiesResource_post"])
    def post(self, playlist_id):
        """
        Add entities to playlist
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_playlist_update_access(playlist)

        body = validation.validate_request_body(AddEntitiesToPlaylistSchema)
        permissions_service.check_playlist_entities(
            [{"entity_id": entity.entity_id} for entity in body.entities],
            playlist,
        )
        # If a preview belongs to another entity, use the latest preview of
        # this entity.
        entities = preview_files_service.unpin_foreign_preview_files(
            [
                {
                    "entity_id": entity.entity_id,
                    "preview_file_id": entity.preview_file_id,
                }
                for entity in body.entities
            ]
        )
        return playlists_service.add_entities_to_playlist(
            playlist_id, entities
        )


class PlaylistDownloadResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["PlaylistDownloadResource_get"])
    def get(self, playlist_id, build_job_id):
        """
        Download playlist build
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_playlist_access(
            playlist, supervisor_access=True
        )
        build_job = playlist_builds_service.get_build_job(build_job_id)
        if str(build_job["playlist_id"]) != str(playlist_id):
            raise BuildJobNotFoundException

        if build_job["status"] != "succeeded":
            return {"error": True, "message": "Build is not finished"}, 400

        project = projects_service.get_project(playlist["project_id"])
        movie_file_path = (
            playlist_builds_service.get_stored_playlist_movie_path(
                build_job_id
            )
        )
        context_name = (
            playlist_builds_service.get_playlist_download_context_name(
                project, playlist
            )
        )
        download_name = (
            f"{slugify.slugify(build_job['created_at'], separator='').replace('t', '_')}"
            f"_{context_name}_"
            f"{slugify.slugify(playlist['name'], separator='_')}.mp4"
        )
        return flask_send_file(
            movie_file_path,
            conditional=True,
            mimetype="video/mp4",
            as_attachment=True,
            download_name=download_name,
        )


class BuildPlaylistMovieResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["BuildPlaylistMovieResource_get"])
    def get(self, playlist_id):
        """
        Build playlist movie
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_manager_project_access(
            playlist["project_id"]
        )

        project = projects_service.get_project(playlist["project_id"])
        width, height = preview_files_service.get_preview_file_dimensions(
            project
        )
        fps = preview_files_service.get_preview_file_fps(project)
        params = EncodingParameters(width=width, height=height, fps=fps)

        shots = [
            {"preview_file_id": x.get("preview_file_id")}
            for x in playlist["shots"] or []
        ]
        if not playlists_service.playlist_previews(shots, only_movies=True):
            return {
                "error": True,
                "message": "No movie preview to build in this playlist",
            }, 400

        remote = config.ENABLE_JOB_QUEUE and config.ENABLE_JOB_QUEUE_REMOTE
        # The remote worker cannot access the local files of the web app.
        if remote and config.FS_BACKEND not in ["s3", "swift"]:
            return {
                "error": True,
                "message": "Remote job queue requires s3 or swift backend",
            }, 400

        job = playlist_builds_service.start_build_job(playlist)
        if config.ENABLE_JOB_QUEUE:
            current_user = persons_service.get_current_user()
            try:
                queue_store.job_queue.enqueue(
                    playlist_builds_service.build_playlist_job,
                    args=(
                        playlist,
                        job,
                        shots,
                        params,
                        current_user["id"],
                        False,
                        remote,
                    ),
                    job_timeout=config.JOB_QUEUE_TIMEOUT,
                    unique=True,
                    job_id=f"build_playlist_{playlist['id']}",
                    result_ttl=60,
                    failure_ttl=60,
                    on_failure=playlist_builds_service.end_build_on_job_failure,
                )
            except DuplicateJobError:
                playlist_builds_service.remove_build_job(playlist, job["id"])
                return {
                    "error": True,
                    "message": "A build is already in progress for this playlist",
                }, 409
            except Exception:
                playlist_builds_service.remove_build_job(playlist, job["id"])
                raise
            return job
        else:
            job = playlist_builds_service.build_playlist_movie_file(
                playlist, job, shots, params, remote=False
            )
            return job


class PlaylistZipDownloadResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["PlaylistZipDownloadResource_get"])
    def get(self, playlist_id):
        """
        Download playlist zip
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_playlist_access(
            playlist, supervisor_access=True
        )
        return send_playlist_zip(playlist)


class BuildJobResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["BuildJobResource_get"])
    def get(self, playlist_id, build_job_id):
        """
        Get build job
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_playlist_access(playlist)
        build_job = playlist_builds_service.get_build_job(build_job_id)
        if str(build_job["playlist_id"]) != str(playlist_id):
            raise BuildJobNotFoundException
        return build_job

    @jwt_required()
    @swag_from(SPECS["BuildJobResource_delete"])
    def delete(self, playlist_id, build_job_id):
        """
        Delete build job
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_manager_project_access(
            playlist["project_id"]
        )
        build_job = playlist_builds_service.get_build_job(build_job_id)
        if str(build_job["playlist_id"]) != str(playlist_id):
            raise BuildJobNotFoundException
        playlist_builds_service.remove_build_job(playlist, build_job_id)
        return "", 204


class ProjectBuildJobsResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["ProjectBuildJobsResource_get"])
    def get(self, project_id):
        """
        Get project build jobs
        """
        permissions.check_admin_permissions()
        projects_service.get_project(project_id)
        return playlist_builds_service.get_build_jobs_for_project(project_id)


class ProjectAllPlaylistsResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["ProjectAllPlaylistsResource_get"])
    def get(self, project_id):
        """
        Get all project playlists
        """
        permissions.check_admin_permissions()
        projects_service.get_project(project_id)
        page = self.get_page()
        return playlists_service.get_playlists_for_project(project_id, page)


class TempPlaylistResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["TempPlaylistResource_post"])
    def post(self, project_id):
        """
        Generate temp playlist
        """
        permissions_service.check_project_access(project_id)
        body = validation.validate_request_body(TempPlaylistCreateSchema)
        task_ids = [str(t) for t in body.task_ids] + [
            task_id
            for task_id in map(
                playlists_service.get_playlist_task_id_for_entity,
                map(str, body.entity_ids),
            )
            if task_id
        ]
        # The route that gets one preview file answers a vendor only for the
        # tasks assigned to them, so the web client could not load the other
        # annotations. The role is the one on the production of each task.
        annotated_task_ids = set()
        for task_id in task_ids:
            permissions_service.check_task_access(task_id)
            if permissions.has_vendor_permissions():
                annotated_task_ids.add(task_id)
        sort = self.get_bool_parameter("sort")
        return (
            playlists_service.generate_temp_playlist(
                task_ids, sort=sort, annotated_task_ids=annotated_task_ids
            )
            or []
        )


class NotifyClientsResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["NotifyClientsResource_post"])
    def post(self, playlist_id):
        """
        Notify clients playlist ready
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_manager_project_access(
            playlist["project_id"]
        )
        body = validation.validate_request_body(
            NotifyClientsPlaylistSchema,
            data=request.get_json(silent=True) or {},
        )
        studio_id = str(body.studio_id) if body.studio_id else None
        department_id = str(body.department_id) if body.department_id else None
        notifications_service.notify_clients_playlist_ready(
            playlist, studio_id, department_id
        )
        return {"status": "success"}


class PlaylistShareLinksResource(MethodView):
    """
    Manage the share links of a playlist (manager or higher).
    """

    @jwt_required()
    @swag_from(SPECS["PlaylistShareLinksResource_get"])
    def get(self, playlist_id):
        """
        List the share links of a playlist
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_manager_project_access(
            playlist["project_id"]
        )
        return playlist_sharing_service.get_share_links_for_playlist(
            playlist_id
        )

    @jwt_required()
    @swag_from(SPECS["PlaylistShareLinksResource_post"])
    def post(self, playlist_id):
        """
        Create a share link for a playlist
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_manager_project_access(
            playlist["project_id"]
        )
        person = persons_service.get_current_user()
        body = validation.validate_request_body(CreatePlaylistShareLinkSchema)
        share_link = playlist_sharing_service.create_share_link(
            playlist_id,
            person["id"],
            expiration_date=body.expiration_date,
            can_comment=body.can_comment,
            can_download=body.can_download,
            password=body.password,
        )
        return share_link, 201


class PlaylistShareLinkResource(MethodView):
    """
    Revoke a specific share link (manager or higher).
    """

    @jwt_required()
    @swag_from(SPECS["PlaylistShareLinkResource_delete"])
    def delete(self, playlist_id, token):
        """
        Revoke a share link
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_manager_project_access(
            playlist["project_id"]
        )
        share_link = playlist_sharing_service.get_share_link_by_token_raw(
            token
        )
        # The playlist_id of the path must match the playlist_id of the share
        # link. Else, a manager who knows a token can revoke it through any
        # playlist URL that they DO have access to.
        if str(share_link.playlist_id) != str(playlist_id):
            raise PlaylistShareLinkNotFoundException
        return playlist_sharing_service.revoke_share_link(token)


class PlaylistShareLinkInviteResource(MethodView):
    """
    Send a share link by email to one or more recipients (manager or
    higher).

    The recipients can be email addresses in free form, existing Person
    IDs (for example, clients of the project), or both. The server changes
    each person ID into the email of that person. The endpoint does not
    wait for a result, and it keeps no database record of the invitation.
    """

    @jwt_required()
    @swag_from(SPECS["PlaylistShareLinkInviteResource_post"])
    def post(self, playlist_id, token):
        """
        Invite reviewers to a shared playlist
        """
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_manager_project_access(
            playlist["project_id"]
        )
        share_link = playlist_sharing_service.get_share_link_by_token_raw(
            token
        )
        if str(share_link.playlist_id) != str(playlist_id):
            raise PlaylistShareLinkNotFoundException

        body = validation.validate_request_body(InviteShareLinkSchema)
        person = persons_service.get_current_user()
        from zou.app.utils.auth import EmailNotValidException

        try:
            sent = playlist_sharing_service.send_share_invitations(
                playlist_id,
                token,
                person["id"],
                emails=body.emails or [],
                person_ids=[str(pid) for pid in (body.person_ids or [])],
                message=body.message,
            )
        except EmailNotValidException as exc:
            return {"error": str(exc)}, 400
        return {"sent": sent}
