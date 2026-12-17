from flask_jwt_extended import jwt_required
from sqlalchemy import or_

from zou.app.blueprints.crud.base import BaseModelResource, BaseModelsResource
from zou.app.exceptions import WrongParameterException
from zou.app.models.playlist import Playlist
from zou.app.services import (
    cascade_deletion_service,
    permissions_service,
    persons_service,
    playlists_service,
    preview_files_service,
    user_service,
)
from zou.app.utils import events, fields, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi/playlist.yml")


def _check_for_entity(data):
    """
    Reject unknown for_entity values at the CRUD level.
    """
    if "for_entity" in data and data["for_entity"] is not None:
        if data["for_entity"] not in playlists_service.VALID_FOR_ENTITY_VALUES:
            raise WrongParameterException(
                f'for_entity must be one of {", ".join(playlists_service.VALID_FOR_ENTITY_VALUES)}'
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


class PlaylistsResource(BaseModelsResource):
    def __init__(self):
        BaseModelsResource.__init__(self, Playlist)

    def get_relations_eager_load(self):
        return [Playlist.build_jobs]

    def check_read_permissions(self, options=None):
        permissions_service.block_access_to_vendor()
        return True

    def add_project_permission_filter(self, query):
        if permissions.has_admin_permissions():
            return query
        # Each playlist uses the role of the user on its project. On projects
        # where the user is a client, the list has only the playlists shared
        # with clients, as in the playlists route of a production. On projects
        # where the user is a vendor, the list has no playlists, as the
        # playlist read refuses them there.
        project_roles = user_service.get_team_project_roles()
        client_project_ids = [
            project_id
            for project_id, role in project_roles.items()
            if role == "client"
        ]
        vendor_project_ids = [
            project_id
            for project_id, role in project_roles.items()
            if role == "vendor"
        ]
        if vendor_project_ids:
            query = query.filter(
                Playlist.project_id.not_in(vendor_project_ids)
            )
        if client_project_ids:
            query = query.filter(
                or_(
                    Playlist.for_client,
                    Playlist.project_id.not_in(client_project_ids),
                )
            )
        return query.filter(
            persons_service.build_team_exists_filter(Playlist.project_id)
        )

    @jwt_required()
    @swag_from(SPECS["PlaylistsResource_get"])
    def get(self):
        """
        Get playlists
        """
        return super().get()

    @jwt_required()
    @swag_from(SPECS["PlaylistsResource_post"])
    def post(self):
        """
        Create playlist
        """
        return super().post()

    def check_create_permissions(self, playlist):
        permissions_service.check_supervisor_project_access(
            playlist["project_id"]
        )

    def emit_create_event(self, instance_dict):
        return emit_playlist_event("playlist:new", instance_dict)

    def update_data(self, data):
        data = super().update_data(data)
        _check_for_entity(data)
        if "episode_id" in data and data["episode_id"] in ["all", "main"]:
            data["episode_id"] = None
        if "task_type_id" in data and not fields.is_valid_id(
            data["task_type_id"]
        ):
            data["task_type_id"] = None
        if isinstance(data.get("shots"), list):
            permissions_service.check_playlist_entities(
                data["shots"], {"project_id": data.get("project_id")}
            )
            preview_files_service.unpin_foreign_preview_files(data["shots"])
        data["created_by"] = persons_service.get_current_user()["id"]
        return data


class PlaylistResource(BaseModelResource):
    def __init__(self):
        BaseModelResource.__init__(self, Playlist)

    def check_read_permissions(self, playlist):
        permissions_service.check_playlist_read_access(playlist)

    @jwt_required()
    @swag_from(SPECS["PlaylistResource_get"])
    def get(self, instance_id):
        """
        Get playlist
        """
        return super().get(instance_id)

    @jwt_required()
    @swag_from(SPECS["PlaylistResource_put"])
    def put(self, instance_id):
        """
        Update playlist
        """
        return super().put(instance_id)

    @jwt_required()
    @swag_from(SPECS["PlaylistResource_delete"])
    def delete(self, instance_id):
        """
        Delete playlist
        """
        return super().delete(instance_id)

    def pre_delete(self, playlist):
        cascade_deletion_service.remove_playlist_dependents(playlist)

    def check_update_permissions(self, playlist, data):
        return permissions_service.check_playlist_update_access(playlist)

    def emit_update_event(self, instance_dict):
        return emit_playlist_event("playlist:update", instance_dict)

    def pre_update(self, instance_dict, data):
        _check_for_entity(data)
        if "shots" in data:
            # The API sends an entry with no preview without the key, and the
            # client saves it again that way. Keep the entry, with no preview.
            shots = [
                {
                    "entity_id": shot.get("entity_id") or shot.get("id"),
                    "preview_file_id": shot.get("preview_file_id"),
                }
                for shot in data["shots"]
                if isinstance(shot, dict)
                and (shot.get("entity_id") or shot.get("id"))
            ]
            permissions_service.check_playlist_entities(shots, instance_dict)
            data["shots"] = preview_files_service.unpin_foreign_preview_files(
                shots
            )
        return data

    def check_delete_permissions(self, playlist):
        return permissions_service.check_playlist_update_access(playlist)
