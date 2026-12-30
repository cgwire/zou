from flask import Blueprint

from zou.app.blueprints.crud.asset_instance import (
    AssetInstanceResource,
    AssetInstancesResource,
)
from zou.app.blueprints.crud.attachment_file import (
    AttachmentFileResource,
    AttachmentFilesResource,
)
from zou.app.blueprints.crud.budget import BudgetResource, BudgetsResource
from zou.app.blueprints.crud.budget_entry import (
    BudgetEntriesResource,
    BudgetEntryResource,
)
from zou.app.blueprints.crud.chat import ChatResource, ChatsResource
from zou.app.blueprints.crud.chat_message import (
    ChatMessageResource,
    ChatMessagesResource,
)
from zou.app.blueprints.crud.closure import (
    ClosureResource,
    ClosuresResource,
)
from zou.app.blueprints.crud.comments import CommentResource, CommentsResource
from zou.app.blueprints.crud.custom_action import (
    CustomActionResource,
    CustomActionsResource,
)
from zou.app.blueprints.crud.day_off import DayOffResource, DayOffsResource
from zou.app.blueprints.crud.department import (
    DepartmentResource,
    DepartmentsResource,
)
from zou.app.blueprints.crud.entity import EntitiesResource, EntityResource
from zou.app.blueprints.crud.entity_link import (
    EntityLinkResource,
    EntityLinksResource,
)
from zou.app.blueprints.crud.entity_type import (
    EntityTypeResource,
    EntityTypesResource,
)
from zou.app.blueprints.crud.event import EventResource, EventsResource
from zou.app.blueprints.crud.file_status import (
    FileStatusesResource,
    FileStatusResource,
)
from zou.app.blueprints.crud.hardware_item import (
    HardwareItemResource,
    HardwareItemsResource,
)
from zou.app.blueprints.crud.metadata_descriptor import (
    MetadataDescriptorResource,
    MetadataDescriptorsResource,
)
from zou.app.blueprints.crud.milestone import (
    MilestoneResource,
    MilestonesResource,
)
from zou.app.blueprints.crud.news import NewsResource, NewssResource
from zou.app.blueprints.crud.notification import (
    NotificationResource,
    NotificationsResource,
)
from zou.app.blueprints.crud.organisation import (
    OrganisationResource,
    OrganisationsResource,
)
from zou.app.blueprints.crud.output_file import (
    OutputFileResource,
    OutputFilesResource,
)
from zou.app.blueprints.crud.output_type import (
    OutputTypeResource,
    OutputTypesResource,
)
from zou.app.blueprints.crud.person import PersonResource, PersonsResource
from zou.app.blueprints.crud.playlist import (
    PlaylistResource,
    PlaylistsResource,
)
from zou.app.blueprints.crud.plugin import PluginResource, PluginsResource
from zou.app.blueprints.crud.preview_background_file import (
    PreviewBackgroundFileResource,
    PreviewBackgroundFilesResource,
)
from zou.app.blueprints.crud.preview_file import (
    PreviewFileResource,
    PreviewFilesResource,
)
from zou.app.blueprints.crud.production_schedule_version import (
    ProductionScheduleVersionResource,
    ProductionScheduleVersionsResource,
    ProductionScheduleVersionTaskLinkResource,
    ProductionScheduleVersionTaskLinksResource,
)
from zou.app.blueprints.crud.project import (
    ProjectResource,
    ProjectsResource,
    ProjectTaskStatusLinksReorderResource,
    ProjectTaskStatusLinksResource,
    ProjectTaskTypeLinksReorderResource,
    ProjectTaskTypeLinksResource,
)
from zou.app.blueprints.crud.project_status import (
    ProjectStatusResource,
    ProjectStatussResource,
)
from zou.app.blueprints.crud.project_template import (
    ProjectTemplateResource,
    ProjectTemplatesResource,
)
from zou.app.blueprints.crud.salary_scale import (
    SalaryScaleResource,
    SalaryScalesResource,
)
from zou.app.blueprints.crud.schedule_item import (
    ScheduleItemResource,
    ScheduleItemsResource,
)
from zou.app.blueprints.crud.schedule_segment import (
    ScheduleSegmentResource,
    ScheduleSegmentsResource,
)
from zou.app.blueprints.crud.search_filter import (
    SearchFilterResource,
    SearchFiltersResource,
)
from zou.app.blueprints.crud.search_filter_group import (
    SearchFilterGroupResource,
    SearchFilterGroupsResource,
)
from zou.app.blueprints.crud.software import (
    SoftwareResource,
    SoftwaresResource,
)
from zou.app.blueprints.crud.status_automation import (
    StatusAutomationResource,
    StatusAutomationsResource,
)
from zou.app.blueprints.crud.studio import StudioResource, StudiosResource
from zou.app.blueprints.crud.subscription import (
    SubscriptionResource,
    SubscriptionsResource,
)
from zou.app.blueprints.crud.task import TaskResource, TasksResource
from zou.app.blueprints.crud.task_status import (
    TaskStatusesResource,
    TaskStatusResource,
)
from zou.app.blueprints.crud.task_type import (
    TaskTypeResource,
    TaskTypesReorderResource,
    TaskTypesResource,
)
from zou.app.blueprints.crud.time_spent import (
    TimeSpentResource,
    TimeSpentsResource,
)
from zou.app.blueprints.crud.working_file import (
    WorkingFileResource,
    WorkingFilesResource,
)
from zou.app.utils.api import configure_api_from_blueprint

routes = [
    ("/data/persons", PersonsResource),
    ("/data/persons/<instance_id>", PersonResource),
    ("/data/projects", ProjectsResource),
    ("/data/projects/<instance_id>", ProjectResource),
    ("/data/project-status", ProjectStatussResource),
    ("/data/project-status/<instance_id>", ProjectStatusResource),
    ("/data/project-templates", ProjectTemplatesResource),
    ("/data/project-templates/<instance_id>", ProjectTemplateResource),
    ("/data/entity-types", EntityTypesResource),
    ("/data/entity-types/<instance_id>", EntityTypeResource),
    ("/data/entities", EntitiesResource),
    ("/data/entities/<instance_id>", EntityResource),
    ("/data/task-types", TaskTypesResource),
    ("/actions/task-types/reorder", TaskTypesReorderResource),
    ("/data/task-types/<instance_id>", TaskTypeResource),
    ("/data/task-type-links", ProjectTaskTypeLinksResource),
    (
        "/actions/projects/<project_id>/task-type-links/reorder",
        ProjectTaskTypeLinksReorderResource,
    ),
    ("/data/task-status", TaskStatusesResource),
    ("/data/task-status/<instance_id>", TaskStatusResource),
    ("/data/task-status-links", ProjectTaskStatusLinksResource),
    (
        "/actions/projects/<project_id>/task-status-links/reorder",
        ProjectTaskStatusLinksReorderResource,
    ),
    ("/data/tasks", TasksResource),
    ("/data/tasks/<instance_id>", TaskResource),
    ("/data/departments", DepartmentsResource),
    ("/data/departments/<instance_id>", DepartmentResource),
    ("/data/organisations", OrganisationsResource),
    ("/data/organisations/<instance_id>", OrganisationResource),
    ("/data/file-status", FileStatusesResource),
    ("/data/file-status/<instance_id>", FileStatusResource),
    ("/data/softwares", SoftwaresResource),
    ("/data/softwares/<instance_id>", SoftwareResource),
    ("/data/hardware-items", HardwareItemsResource),
    ("/data/hardware-items/<instance_id>", HardwareItemResource),
    ("/data/output-files", OutputFilesResource),
    ("/data/output-files/<instance_id>", OutputFileResource),
    ("/data/output-types", OutputTypesResource),
    ("/data/output-types/<instance_id>", OutputTypeResource),
    ("/data/preview-files", PreviewFilesResource),
    ("/data/preview-files/<instance_id>", PreviewFileResource),
    ("/data/working-files", WorkingFilesResource),
    ("/data/working-files/<instance_id>", WorkingFileResource),
    ("/data/attachment-files", AttachmentFilesResource),
    ("/data/attachment-files/<instance_id>", AttachmentFileResource),
    ("/data/comments", CommentsResource),
    ("/data/comments/<instance_id>", CommentResource),
    ("/data/time-spents", TimeSpentsResource),
    ("/data/time-spents/<instance_id>", TimeSpentResource),
    ("/data/day-offs", DayOffsResource),
    ("/data/day-offs/<instance_id>", DayOffResource),
    ("/data/custom-actions", CustomActionsResource),
    ("/data/custom-actions/<instance_id>", CustomActionResource),
    ("/data/status-automations", StatusAutomationsResource),
    ("/data/status-automations/<instance_id>", StatusAutomationResource),
    ("/data/asset-instances", AssetInstancesResource),
    ("/data/asset-instances/<instance_id>", AssetInstanceResource),
    ("/data/playlists", PlaylistsResource),
    ("/data/playlists/<instance_id>", PlaylistResource),
    ("/data/events", EventsResource),
    ("/data/events/<instance_id>", EventResource),
    ("/data/notifications", NotificationsResource),
    ("/data/notifications/<instance_id>", NotificationResource),
    ("/data/search-filters", SearchFiltersResource),
    ("/data/search-filters/<instance_id>", SearchFilterResource),
    ("/data/search-filter-groups", SearchFilterGroupsResource),
    ("/data/search-filter-groups/<instance_id>", SearchFilterGroupResource),
    ("/data/schedule-items", ScheduleItemsResource),
    ("/data/schedule-items/<instance_id>", ScheduleItemResource),
    ("/data/schedule-segments", ScheduleSegmentsResource),
    ("/data/schedule-segments/<instance_id>", ScheduleSegmentResource),
    ("/data/news", NewssResource),
    ("/data/news/<instance_id>", NewsResource),
    ("/data/milestones", MilestonesResource),
    ("/data/milestones/<instance_id>", MilestoneResource),
    ("/data/metadata-descriptors", MetadataDescriptorsResource),
    ("/data/metadata-descriptors/<instance_id>", MetadataDescriptorResource),
    ("/data/subscriptions", SubscriptionsResource),
    ("/data/subscriptions/<instance_id>", SubscriptionResource),
    ("/data/entity-links", EntityLinksResource),
    ("/data/entity-links/<instance_id>", EntityLinkResource),
    ("/data/chats", ChatsResource),
    ("/data/chats/<instance_id>", ChatResource),
    ("/data/chat-messages", ChatMessagesResource),
    ("/data/chat-messages/<instance_id>", ChatMessageResource),
    ("/data/preview-background-files", PreviewBackgroundFilesResource),
    (
        "/data/preview-background-files/<instance_id>",
        PreviewBackgroundFileResource,
    ),
    ("/data/studios", StudiosResource),
    ("/data/studios/<instance_id>", StudioResource),
    ("/data/closures", ClosuresResource),
    ("/data/closures/<instance_id>", ClosureResource),
    ("/data/salary-scales", SalaryScalesResource),
    ("/data/salary-scales/<instance_id>", SalaryScaleResource),
    ("/data/budgets", BudgetsResource),
    ("/data/budgets/<instance_id>", BudgetResource),
    ("/data/budget-entries", BudgetEntriesResource),
    ("/data/budget-entries/<instance_id>", BudgetEntryResource),
    ("/data/plugins/<instance_id>", PluginResource),
    ("/data/plugins", PluginsResource),
    ("/data/production-schedule-versions", ProductionScheduleVersionsResource),
    (
        "/data/production-schedule-versions/<instance_id>",
        ProductionScheduleVersionResource,
    ),
    (
        "/data/production-schedule-version-task-links/<instance_id>",
        ProductionScheduleVersionTaskLinkResource,
    ),
    (
        "/data/production-schedule-version-task-links",
        ProductionScheduleVersionTaskLinksResource,
    ),
]

blueprint = Blueprint("/data", "data")
api = configure_api_from_blueprint(blueprint, routes)
