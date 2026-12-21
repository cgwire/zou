from flask_jwt_extended import jwt_required

from zou.app.blueprints.crud.base import BaseModelResource, BaseModelsResource
from zou.app.exceptions import WrongParameterException
from zou.app.models.output_file import QUALITIES, OutputFile
from zou.app.models.preview_file import VALIDATION_STATUSES
from zou.app.services import (
    deletion_service,
    entities_service,
    files_service,
    permissions_service,
    user_service,
)
from zou.app.utils import events, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi/output_file.yml")


def check_quality(data):
    if data.get("quality") is not None and data["quality"] not in [
        quality for quality, _ in QUALITIES
    ]:
        raise WrongParameterException("Invalid quality")


def check_validation_status(data):
    if "validation_status" in data and data["validation_status"] not in [
        status for status, _ in VALIDATION_STATUSES
    ]:
        raise WrongParameterException("Invalid validation_status")


class OutputFilesResource(BaseModelsResource):
    def __init__(self):
        BaseModelsResource.__init__(self, OutputFile)

    @jwt_required()
    @swag_from(SPECS["OutputFilesResource_get"])
    def get(self):
        """
        Get output files
        """
        return super().get()

    def check_read_permissions(self, options=None):
        return True

    def update_data(self, data):
        data = super().update_data(data)
        check_quality(data)
        check_validation_status(data)
        return data

    def add_project_permission_filter(self, query):
        if permissions.has_admin_permissions():
            return query
        else:
            # A vendor cannot read output files on the projects where the user
            # is a vendor.
            return files_service.filter_output_files_by_projects(
                query,
                user_service.build_related_projects_filter(),
                user_service.get_project_ids_with_roles("vendor"),
            )

    def emit_create_event(self, instance_dict):
        entity = entities_service.get_entity(instance_dict["entity_id"])
        return events.emit(
            "output-file:new",
            {"output_file_id": instance_dict["id"]},
            project_id=entity["project_id"],
        )


class OutputFileResource(BaseModelResource):
    def __init__(self):
        BaseModelResource.__init__(self, OutputFile)
        # An output file stays on its entity and temporal entity, because the
        # update checks the access to the stored ones. Its instance and source
        # file also stay, because the update does not check the access to them.
        self.protected_fields += [
            "entity_id",
            "temporal_entity_id",
            "asset_instance_id",
            "source_file_id",
        ]

    def check_read_permissions(self, instance):
        entity = entities_service.get_entity(instance["entity_id"])
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_entity_access(entity["id"])
        return True

    def check_update_permissions(self, output_file, data):
        entity = entities_service.get_entity(output_file["entity_id"])
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.block_access_to_client()
        if permissions.has_manager_permissions():
            return True
        try:
            # An output file can have no task type: the rule of the
            # supervisor needs one.
            if not output_file["task_type_id"]:
                raise permissions.PermissionDenied
            permissions_service.check_supervisor_project_task_type_access(
                entity["project_id"], output_file["task_type_id"]
            )
        except permissions.PermissionDenied:
            permissions_service.check_working_on_entity(
                output_file["temporal_entity_id"] or output_file["entity_id"]
            )
        return True

    @jwt_required()
    @swag_from(SPECS["OutputFileResource_get"])
    def get(self, instance_id):
        """
        Get output file
        """
        try:
            output_file = files_service.get_output_file(instance_id)
            self.check_read_permissions(output_file)
            return self.clean_get_result(output_file)

        except ValueError:
            raise WrongParameterException("Invalid value.")

    @jwt_required()
    @swag_from(SPECS["OutputFileResource_put"])
    def put(self, instance_id):
        """
        Update output file
        """
        return super().put(instance_id)

    @jwt_required()
    @swag_from(SPECS["OutputFileResource_delete"])
    def delete(self, instance_id):
        """
        Delete output file
        """
        return super().delete(instance_id)

    def update_data(self, data, instance_id):
        data = super().update_data(data, instance_id)
        # Only a manager of the project can change the author. The update check
        # found the project role before.
        if not permissions.has_manager_permissions():
            data.pop("person_id", None)
        check_quality(data)
        check_validation_status(data)
        return data

    def post_update(self, instance_dict, data):
        files_service.clear_output_file_cache(instance_dict["id"])
        return instance_dict

    def post_delete(self, instance_dict):
        deletion_service.remove_output_file_content(instance_dict["id"])
        return instance_dict

    def emit_update_event(self, instance_dict):
        entity = entities_service.get_entity(instance_dict["entity_id"])
        return events.emit(
            "output-file:update",
            {"output_file_id": instance_dict["id"]},
            project_id=entity["project_id"],
        )

    def emit_delete_event(self, instance_dict):
        entity = entities_service.get_entity(instance_dict["entity_id"])
        return events.emit(
            "output-file:delete",
            {"output_file_id": instance_dict["id"]},
            project_id=entity["project_id"],
        )
