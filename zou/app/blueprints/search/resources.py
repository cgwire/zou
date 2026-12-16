from flask.views import MethodView
from flask_jwt_extended import jwt_required

from zou.app.blueprints.search.schemas import SearchSchema
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    index_service,
    permissions_service,
    projects_service,
    user_service,
)
from zou.app.utils import permissions, validation
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class SearchResource(MethodView, ArgsMixin):
    def scope_to_role(self, entity_type, entities):
        """
        Limit a search result to the data that the role of the user on each
        project can read. Keep the entities that a vendor has a task on, and
        remove the metadata that only other departments or the studio can
        read.

        The listings apply these two rules already. The index does not know
        them, so it gives the whole production to all users who can access
        the project.
        """
        vendor_project_ids = user_service.get_project_ids_with_roles("vendor")
        assigned = permissions_service.keep_assigned_entities(
            [
                entity
                for entity in entities
                if entity["project_id"] in vendor_project_ids
            ]
        )
        return user_service.mask_metadata_by_project(
            entity_type,
            [
                entity
                for entity in entities
                if entity["project_id"] not in vendor_project_ids
                or entity in assigned
            ],
        )

    @jwt_required()
    @swag_from(SPECS["SearchResource_post"])
    def post(self):
        """
        Search entities
        """
        body = validation.validate_request_body(SearchSchema)
        query = body.query
        limit = body.limit
        offset = body.offset
        project_id = str(body.project_id) if body.project_id else None
        index_names = body.index_names
        results = {}
        if len(query) < 3:
            return results

        if permissions.has_admin_permissions():
            project_ids = projects_service.open_project_ids()
        else:
            project_ids = user_service.get_open_project_ids()

        if project_id is not None and len(project_id) > 0:
            # An admin can search in a closed project too.
            if (
                project_id in project_ids
                or permissions.has_admin_permissions()
            ):
                project_ids = [project_id]
            else:
                project_ids = []

        if "persons" in index_names:
            if permissions.has_client_permissions():
                # The index cannot limit the persons to the teams that a
                # client meets, and the context of the client already
                # holds those persons.
                results["persons"] = []
            else:
                results["persons"] = index_service.search_persons(
                    query,
                    limit=limit,
                    offset=offset,
                    minimal=not permissions.has_admin_permissions(),
                )
        if "assets" in index_names:
            results["assets"] = self.scope_to_role(
                "Asset",
                index_service.search_assets(
                    query, project_ids, limit=limit, offset=offset
                ),
            )
        if "shots" in index_names:
            results["shots"] = self.scope_to_role(
                "Shot",
                index_service.search_shots(
                    query, project_ids, limit=limit, offset=offset
                ),
            )

        return results
