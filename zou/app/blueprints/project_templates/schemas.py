"""
Pydantic schemas that validate the request bodies of the project templates
blueprint.
"""

from typing import List, Optional

from pydantic import Field

from zou.app.blueprints.projects.schemas import ProjectTaskTypeSchema
from zou.app.utils.validation import BaseSchema


class AddTaskTypeSchema(ProjectTaskTypeSchema):
    """
    Body to attach a task type to a project template.
    """


class AddTaskStatusSchema(BaseSchema):
    """
    Body to attach a task status to a project template.
    """

    task_status_id: str = Field(
        ..., min_length=1, description="Task status UUID"
    )
    priority: Optional[int] = None
    roles_for_board: List[str] = Field(default_factory=list)
    is_client_allowed: Optional[bool] = None


class AssetTypeWorkflowSchema(BaseSchema):
    """
    Body to set the workflow of an asset type on a template. An empty list
    restores the studio workflow.
    """

    task_type_ids: List[str]


class TaskTypeTaskStatusesSchema(BaseSchema):
    """
    Body to set the task statuses available for a task type on a template. An
    empty list makes all the task statuses of the template available.
    """

    task_status_ids: List[str]


class AddAssetTypeSchema(BaseSchema):
    """
    Body to attach an asset type to a project template.
    """

    asset_type_id: str = Field(
        ..., min_length=1, description="Asset type UUID"
    )


class AddStatusAutomationSchema(BaseSchema):
    """
    Body to attach a status automation to a project template.
    """

    status_automation_id: str = Field(
        ..., min_length=1, description="Status automation UUID"
    )


class AddBackgroundSchema(BaseSchema):
    """
    Body to attach a preview background to a project template.
    """

    preview_background_file_id: str = Field(
        ..., min_length=1, description="Preview background file UUID"
    )


class ReorderTaskTypesSchema(BaseSchema):
    """
    Body of the route that reorders the task types: the IDs in their new order.
    """

    task_type_ids: List[str]


class ReorderTaskStatusesSchema(BaseSchema):
    """
    Body of the route that reorders the task statuses: the IDs in their new
    order.
    """

    task_status_ids: List[str]


class SetMetadataDescriptorsSchema(BaseSchema):
    """
    Body to replace the snapshot of the metadata descriptors on a template.
    """

    metadata_descriptors: Optional[list] = None


class SetDefaultBackgroundSchema(BaseSchema):
    """
    Body to set the default preview background of a template.
    """

    default_preview_background_file_id: Optional[str] = None


class CreateTemplateFromProjectSchema(BaseSchema):
    """
    Body to create a template from an existing project.
    """

    name: str = Field(..., min_length=1, description="Template name")
    description: Optional[str] = None
