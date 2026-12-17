from flask import request
from flask.views import MethodView

from zou.app.blueprints.export.csv.base import EntityCsvExportMixin
from zou.app.services import assets_service, permissions_service
from zou.app.utils import permissions, query
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class AssetsCsvExport(EntityCsvExportMixin, MethodView):
    entity_type = "Asset"
    entity_headers = ["Project", "Type", "Name", "Description", "Time Spent"]

    @swag_from(SPECS["AssetsCsvExport_get"])
    def get(self, project_id):
        """
        Export assets csv
        """
        return super().get(project_id)

    def get_data(self, project):
        criterions = query.get_query_criterions_from_request(request)
        query.check_criterion_id_format(criterions, ["id", "episode_id"])
        criterions["project_id"] = project["id"]
        permissions_service.scope_criterions_to_role(criterions)
        results = assets_service.get_assets_and_tasks(
            criterions, for_client=permissions.has_client_permissions()
        )
        return sorted(
            results,
            key=lambda asset: (asset["asset_type_name"], asset["name"]),
        )

    def build_entity_columns(self, result):
        return [
            result["project_name"],
            result["asset_type_name"],
            result["name"],
            result["description"],
            self.get_time_spent(result),
        ]
