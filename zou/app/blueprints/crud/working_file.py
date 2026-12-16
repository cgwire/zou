from flask_jwt_extended import jwt_required

from zou.app.blueprints.crud.base import BaseModelResource, BaseModelsResource
from zou.app.exceptions import WrongParameterException
from zou.app.models.preview_file import VALIDATION_STATUSES
from zou.app.models.working_file import WorkingFile
from zou.app.services import (
    deletion_service,
    files_service,
    permissions_service,
    user_service,
)
from zou.app.utils import permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi/working_file.yml")


def check_validation_status(data):
    if "validation_status" in data and data["validation_status"] not in [
        status for status, _ in VALIDATION_STATUSES
    ]:
        raise WrongParameterException("Invalid validation_status")


class WorkingFilesResource(BaseModelsResource):
    def __init__(self):
        BaseModelsResource.__init__(self, WorkingFile)

    def get_relations_eager_load(self):
        return [WorkingFile.outputs]

    def check_read_permissions(self, options=None):
        """
        Let all roles but vendors list the working files.
        add_project_permission_filter keeps only the files of the projects of
        the team of the user.
        """
        permissions_service.block_access_to_vendor()
        return True

    @jwt_required()
    @swag_from(SPECS["WorkingFilesResource_get"])
    def get(self):
        """
        Get working files
        """
        return super().get()

    @jwt_required()
    @swag_from(SPECS["WorkingFilesResource_post"])
    def post(self):
        """
        Create working file
        """
        return super().post()

    def update_data(self, data):
        data = super().update_data(data)
        check_validation_status(data)
        return data

    def add_project_permission_filter(self, query):
        """
        Filter the query to keep only the files of the projects of the team of
        the user, but not of the projects where the user is a client or a
        vendor. Closed projects stay in the result.
        """
        if permissions.has_admin_permissions():
            return query
        else:
            return files_service.filter_working_files_by_projects(
                query,
                user_service.build_team_filter(),
                user_service.get_project_ids_with_roles("client", "vendor"),
            )


class WorkingFileResource(BaseModelResource):
    def __init__(self):
        BaseModelResource.__init__(self, WorkingFile)
        # A working file stays on its task and entity, because the update
        # checks the access to the stored ones. Output files keep their source,
        # because the update would move each output file, of all projects, with
        # no access check.
        self.protected_fields += ["task_id", "entity_id", "outputs"]

    def check_read_permissions(self, instance):
        permissions_service.check_task_access(instance["task_id"])
        return True

    def check_update_permissions(self, instance, data):
        permissions_service.check_task_work_access(instance["task_id"])
        return True

    @jwt_required()
    @swag_from(SPECS["WorkingFileResource_put"])
    def put(self, instance_id):
        """
        Update working file
        """
        return super().put(instance_id)

    @jwt_required()
    @swag_from(SPECS["WorkingFileResource_delete"])
    def delete(self, instance_id):
        """
        Delete working file
        """
        return super().delete(instance_id)

    @jwt_required()
    @swag_from(SPECS["WorkingFileResource_get"])
    def get(self, instance_id):
        """
        Get working file
        """
        try:
            working_file = files_service.get_working_file(instance_id)
            self.check_read_permissions(working_file)
            return self.clean_get_result(working_file)

        except ValueError:
            raise WrongParameterException("Invalid value.")

    def update_data(self, data, instance_id):
        data = super().update_data(data, instance_id)
        # Only a manager of the project can change the author. The update check
        # found the project role before.
        if not permissions.has_manager_permissions():
            data.pop("person_id", None)
        check_validation_status(data)
        return data

    def post_update(self, instance_dict, data):
        files_service.clear_working_file_cache(instance_dict["id"])
        return instance_dict

    def post_delete(self, instance_dict):
        deletion_service.remove_working_file_content(instance_dict["id"])
        return instance_dict
