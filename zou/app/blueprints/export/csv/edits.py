from flask.views import MethodView

from zou.app.blueprints.export.csv.base import EntityCsvExportMixin
from zou.app.services import edits_service, permissions_service
from zou.app.utils import permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class EditsCsvExport(EntityCsvExportMixin, MethodView):
    entity_type = "Edit"
    entity_headers = [
        "Project",
        "Episode",
        "Name",
        "Description",
        "Time Spent",
    ]

    @swag_from(SPECS["EditsCsvExport_get"])
    def get(self, project_id):
        """
        Export edits csv
        """
        return super().get(project_id)

    def get_data(self, project):
        results = edits_service.get_edits_and_tasks(
            permissions_service.scope_criterions_to_role(
                {"project_id": project["id"]}
            ),
            for_client=permissions.has_client_permissions(),
        )
        return sorted(
            results,
            key=lambda edit: (edit["episode_name"], edit["name"]),
        )

    def build_entity_columns(self, result):
        return [
            result["project_name"],
            result["episode_name"],
            result["name"],
            result["description"],
            self.get_time_spent(result),
        ]
