from flask import request
from flask.views import MethodView
from flask_jwt_extended import jwt_required

from zou.app.blueprints.project_templates.schemas import (
    AddAssetTypeSchema,
    AddBackgroundSchema,
    AddStatusAutomationSchema,
    AddTaskStatusSchema,
    AddTaskTypeSchema,
    AssetTypeWorkflowSchema,
    CreateTemplateFromProjectSchema,
    ReorderTaskStatusesSchema,
    ReorderTaskTypesSchema,
    SetDefaultBackgroundSchema,
    SetMetadataDescriptorsSchema,
    TaskTypeTaskStatusesSchema,
)
from zou.app.exceptions import (
    ProjectNotFoundException,
    ProjectTemplateNotFoundException,
    WrongParameterException,
)
from zou.app.services import project_templates_service
from zou.app.utils import permissions, validation
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")

# ---------------------------------------------------------------------------
# Link management
# ---------------------------------------------------------------------------


class ProjectTemplateTaskTypesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskTypesResource_get"])
    def get(self, project_template_id):
        """
        List task types attached to a project template.
        """
        permissions.check_manager_permissions()
        try:
            return project_templates_service.get_template_task_types(
                project_template_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404

    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskTypesResource_post"])
    def post(self, project_template_id):
        """
        Attach a task type to a project template.
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(AddTaskTypeSchema)
        try:
            link = project_templates_service.add_task_type_to_template(
                project_template_id,
                data.task_type_id,
                data.priority,
                bitrates=data.bitrates(),
                is_client_visible=data.is_client_visible,
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return link, 201


class ProjectTemplateTaskTypeResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskTypeResource_delete"])
    def delete(self, project_template_id, task_type_id):
        """
        Detach a task type from a project template.
        """
        permissions.check_admin_permissions()
        try:
            project_templates_service.remove_task_type_from_template(
                project_template_id, task_type_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        return "", 204


class ProjectTemplateTaskTypeTaskStatusesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskTypeTaskStatusesResource_put"])
    def put(self, project_template_id, task_type_id):
        """
        Set the task statuses available for a task type of a project template.
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(TaskTypeTaskStatusesSchema)
        try:
            return (
                project_templates_service.set_template_task_type_task_statuses(
                    project_template_id, task_type_id, data.task_status_ids
                )
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400


class ProjectTemplateTaskStatusesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskStatusesResource_get"])
    def get(self, project_template_id):
        """
        List task statuses attached to a project template.
        """
        permissions.check_manager_permissions()
        try:
            return project_templates_service.get_template_task_statuses(
                project_template_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404

    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskStatusesResource_post"])
    def post(self, project_template_id):
        """
        Attach a task status to a project template.
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(AddTaskStatusSchema)
        try:
            link = project_templates_service.add_task_status_to_template(
                project_template_id,
                data.task_status_id,
                data.priority,
                data.roles_for_board or None,
                is_client_allowed=(
                    data.is_client_allowed
                    if "is_client_allowed" in data.model_fields_set
                    else project_templates_service.UNSET
                ),
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return link, 201


class ProjectTemplateTaskStatusResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskStatusResource_delete"])
    def delete(self, project_template_id, task_status_id):
        """
        Detach a task status from a project template.
        """
        permissions.check_admin_permissions()
        try:
            project_templates_service.remove_task_status_from_template(
                project_template_id, task_status_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        return "", 204


class ProjectTemplateAssetTypesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateAssetTypesResource_get"])
    def get(self, project_template_id):
        """
        List asset types attached to a project template.
        """
        permissions.check_manager_permissions()
        try:
            return project_templates_service.get_template_asset_types(
                project_template_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404

    @jwt_required()
    @swag_from(SPECS["ProjectTemplateAssetTypesResource_post"])
    def post(self, project_template_id):
        """
        Attach an asset type to a project template.
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(AddAssetTypeSchema)
        try:
            entry = project_templates_service.add_asset_type_to_template(
                project_template_id, data.asset_type_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return entry, 201


class ProjectTemplateAssetTypeWorkflowResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateAssetTypeWorkflowResource_put"])
    def put(self, project_template_id, asset_type_id):
        """
        Set the workflow of an asset type for a project template.
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(AssetTypeWorkflowSchema)
        try:
            return project_templates_service.set_template_asset_type_workflow(
                project_template_id, asset_type_id, data.task_type_ids
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400


class ProjectTemplateAssetTypeResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateAssetTypeResource_delete"])
    def delete(self, project_template_id, asset_type_id):
        """
        Detach an asset type from a project template.
        """
        permissions.check_admin_permissions()
        try:
            project_templates_service.remove_asset_type_from_template(
                project_template_id, asset_type_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        return "", 204


class ProjectTemplateStatusAutomationsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateStatusAutomationsResource_get"])
    def get(self, project_template_id):
        """
        List status automations attached to a project template.
        """
        permissions.check_manager_permissions()
        try:
            return project_templates_service.get_template_status_automations(
                project_template_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404

    @jwt_required()
    @swag_from(SPECS["ProjectTemplateStatusAutomationsResource_post"])
    def post(self, project_template_id):
        """
        Attach a status automation to a project template.
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(AddStatusAutomationSchema)
        try:
            entry = (
                project_templates_service.add_status_automation_to_template(
                    project_template_id, data.status_automation_id
                )
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return entry, 201


class ProjectTemplateStatusAutomationResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateStatusAutomationResource_delete"])
    def delete(self, project_template_id, status_automation_id):
        """
        Detach a status automation from a project template.
        """
        permissions.check_admin_permissions()
        try:
            project_templates_service.remove_status_automation_from_template(
                project_template_id, status_automation_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        return "", 204


class ProjectTemplateBackgroundsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateBackgroundsResource_get"])
    def get(self, project_template_id):
        """
        List preview background files attached to a project template.
        """
        permissions.check_manager_permissions()
        try:
            return project_templates_service.get_template_preview_background_files(
                project_template_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404

    @jwt_required()
    @swag_from(SPECS["ProjectTemplateBackgroundsResource_post"])
    def post(self, project_template_id):
        """
        Attach a preview background file to a project template.
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(AddBackgroundSchema)
        try:
            entry = project_templates_service.add_preview_background_file_to_template(
                project_template_id, data.preview_background_file_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return entry, 201


class ProjectTemplateBackgroundResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateBackgroundResource_delete"])
    def delete(self, project_template_id, preview_background_file_id):
        """
        Detach a preview background file from a project template.
        """
        permissions.check_admin_permissions()
        try:
            project_templates_service.remove_preview_background_file_from_template(
                project_template_id, preview_background_file_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        return "", 204


class ProjectTemplateDefaultBackgroundResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateDefaultBackgroundResource_put"])
    def put(self, project_template_id):
        """
        Set the default preview background file for a project template.
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(SetDefaultBackgroundSchema)
        try:
            template = project_templates_service.set_template_default_preview_background_file(
                project_template_id, data.default_preview_background_file_id
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return template, 200


class ProjectTemplateMetadataDescriptorsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateMetadataDescriptorsResource_put"])
    def put(self, project_template_id):
        """
        Replace the JSONB metadata descriptors snapshot on a project
        """
        permissions.check_admin_permissions()
        body = request.get_json(silent=True)
        if isinstance(body, list):
            # Old format: the body is a bare JSON array of descriptors.
            descriptors = body
        else:
            descriptors = validation.validate_request_body(
                SetMetadataDescriptorsSchema
            ).metadata_descriptors
        try:
            template = (
                project_templates_service.set_template_metadata_descriptors(
                    project_template_id, descriptors
                )
            )
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return template, 200


# ---------------------------------------------------------------------------
# Snapshot / apply
# ---------------------------------------------------------------------------


class ProjectTemplateFromProjectResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateFromProjectResource_post"])
    def post(self, project_id):
        """
        Create a new project template from an existing project's
        """
        permissions.check_admin_permissions()
        data = validation.validate_request_body(
            CreateTemplateFromProjectSchema
        )
        try:
            template = project_templates_service.create_template_from_project(
                project_id,
                data.name,
                description=data.description,
            )
        except ProjectNotFoundException:
            return {"message": "Project not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return template, 201


class ApplyProjectTemplateResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ApplyProjectTemplateResource_post"])
    def post(self, project_id, project_template_id):
        """
        Apply a project template to an existing project. Admin only.
        """
        permissions.check_admin_permissions()
        try:
            project = project_templates_service.apply_template_to_project(
                project_id, project_template_id
            )
        except ProjectNotFoundException:
            return {"message": "Project not found"}, 404
        except ProjectTemplateNotFoundException:
            return {"message": "Project template not found"}, 404
        except WrongParameterException as exception:
            return {"message": str(exception)}, 400
        return project, 200


class ProjectTemplateTaskTypesReorderResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskTypesReorderResource_post"])
    def post(self, project_template_id):
        """
        Reorder template task types
        """
        permissions.check_admin_permissions()
        body = validation.validate_request_body(ReorderTaskTypesSchema)
        return project_templates_service.set_template_task_type_priorities(
            project_template_id, body.task_type_ids
        )


class ProjectTemplateTaskStatusesReorderResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectTemplateTaskStatusesReorderResource_post"])
    def post(self, project_template_id):
        """
        Reorder template task statuses
        """
        permissions.check_admin_permissions()
        body = validation.validate_request_body(ReorderTaskStatusesSchema)
        return project_templates_service.set_template_task_status_priorities(
            project_template_id, body.task_status_ids
        )
