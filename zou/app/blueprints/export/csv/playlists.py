from flask.views import MethodView
from flask_jwt_extended import jwt_required
from slugify import slugify

from zou.app.exceptions import (
    EntityNotFoundException,
    PreviewFileNotFoundException,
)
from zou.app.services import (
    entities_service,
    files_service,
    permissions_service,
    persons_service,
    playlists_service,
    projects_service,
    shots_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils import csv_utils, date_helpers, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class PlaylistCsvExport(MethodView):
    @jwt_required()
    @swag_from(SPECS["PlaylistCsvExport_get"])
    def get(self, playlist_id):
        """
        Export playlist csv
        """
        permissions_service.block_access_to_vendor()
        playlist = playlists_service.get_playlist(playlist_id)
        permissions_service.check_playlist_access(
            playlist, supervisor_access=True
        )
        project = projects_service.get_project(playlist["project_id"])
        self.task_type_map = task_types_service.get_task_type_map()
        self.task_status_map = task_types_service.get_task_status_map()
        task_ids = []
        for shot in playlist["shots"]:
            preview_file = self.get_preview_file(shot)
            if preview_file is not None:
                task_ids.append(preview_file["task_id"])
        self.is_client = permissions.has_client_permissions()
        self.task_comment_map = tasks_service.get_last_comment_map(
            task_ids, for_client=self.is_client
        )
        episode = self.get_episode(playlist)

        csv_content = []
        headers = self.build_headers(playlist, project, episode)
        csv_content += headers
        for shot in playlist["shots"]:
            csv_content.append(self.build_row(shot))

        file_name = f"{project['name']} playlist {playlist['name']}"
        return csv_utils.build_csv_response(csv_content, slugify(file_name))

    def build_headers(self, playlist, project, episode=None):
        entity_type = "for assets"
        if playlist["for_entity"] == "shot":
            entity_type = "for shots"
        context_name = project["name"]
        if episode:
            context_name += f" - {episode['name']}"
        context_name += f" | {entity_type}"
        timezone = persons_service.get_current_user()["timezone"]
        created_at = date_helpers.get_date_string_with_timezone(
            playlist["created_at"], timezone
        )
        headers = [
            [
                "Playlist",
                context_name,
                playlist["name"],
                created_at,
                "",
                "",
                "",
            ],
            ["", "", "", "", "", "", ""],
            [
                "Entity name",
                "Nb Frames",
                "Task Type",
                "Retake count",
                "Revision",
                "Task Status",
                "Last comment author",
                "Last comment date",
                "Last comment",
            ],
        ]
        return headers

    def build_row(self, shot):
        try:
            entity = entities_service.get_entity(shot["entity_id"])
            name, _, _ = entities_service.get_full_entity_name(
                shot["entity_id"]
            )
        except EntityNotFoundException:
            entity = {}
            name = ""
        preview_file = self.get_preview_file(shot)
        if preview_file is None:
            return [name, entity.get("nb_frames", ""), *[""] * 7]
        task = tasks_service.get_task(preview_file["task_id"])
        task_type = self.task_type_map[task["task_type_id"]]
        task_status = self.task_status_map[task["task_status_id"]]
        comment = self.task_comment_map.get(task["id"], {})
        author = self.get_author(comment)
        date = self.get_date(comment)
        return [
            name,
            entity.get("nb_frames", ""),
            task_type["name"],
            "" if self.is_client else task["retake_count"],
            preview_file["revision"],
            task_status["name"],
            author,
            date,
            comment.get("text", ""),
        ]

    def get_preview_file(self, shot):
        """
        Return the preview file of a playlist entry. Return None if the entry
        has no preview file, or if the preview file does not exist anymore.
        """
        preview_file_id = shot.get("preview_file_id")
        if not preview_file_id:
            return None
        try:
            return files_service.get_preview_file(preview_file_id)
        except PreviewFileNotFoundException:
            return None

    def get_episode(self, playlist):
        episode = None
        if playlist["episode_id"] is not None:
            episode = shots_service.get_episode(playlist["episode_id"])
        return episode

    def get_author(self, comment):
        author = ""
        person_id = comment.get("person_id", None)
        if person_id is not None:
            person = persons_service.get_person(person_id)
            author = person["full_name"]
        return author

    def get_date(self, comment):
        comment_date = comment.get("date", None)
        if comment_date is not None:
            timezone = persons_service.get_current_user()["timezone"]
            return date_helpers.get_date_string_with_timezone(
                comment_date, timezone
            )
        else:
            return ""
