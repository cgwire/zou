from flask import request
from flask.views import MethodView

from zou.app.blueprints.export.csv.base import EntityCsvExportMixin
from zou.app.services import shots_service, permissions_service
from zou.app.utils import permissions, query
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class ShotsCsvExport(EntityCsvExportMixin, MethodView):
    entity_type = "Shot"
    entity_headers = [
        "Project",
        "Episode",
        "Sequence",
        "Name",
        "Description",
        "Time Spent",
        "Frames",
        "Frame In",
        "Frame Out",
        "FPS",
    ]

    @swag_from(SPECS["ShotsCsvExport_get"])
    def get(self, project_id):
        """
        Export shots csv
        """
        return super().get(project_id)

    def get_data(self, project):
        criterions = query.get_query_criterions_from_request(request)
        query.check_criterion_id_format(criterions, ["id", "episode_id"])
        criterions["project_id"] = project["id"]
        permissions_service.scope_criterions_to_role(criterions)
        results = shots_service.get_shots_and_tasks(
            criterions, for_client=permissions.has_client_permissions()
        )
        return sorted(
            results,
            key=lambda shot: (
                shot["episode_name"],
                shot["sequence_name"],
                shot["name"],
            ),
        )

    def build_entity_columns(self, result):
        return [
            result["project_name"],
            result["episode_name"],
            result["sequence_name"],
            result["name"],
            result["description"],
            self.get_time_spent(result),
            result["nb_frames"],
            result.get("data", {}).get("frame_in", ""),
            result.get("data", {}).get("frame_out", ""),
            result.get("data", {}).get("fps", ""),
        ]
