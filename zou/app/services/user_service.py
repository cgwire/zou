from collections import defaultdict

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import aliased, selectinload

from zou.app.exceptions import (
    ProjectNotFoundException,
)
from zou.app.models.entity import Entity
from zou.app.models.entity_type import EntityType
from zou.app.models.notification import Notification
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import Project, ProjectPersonLink
from zou.app.models.project_status import ProjectStatus
from zou.app.models.task import Task
from zou.app.models.task_type import TaskType
from zou.app.services import (
    closures_service,
    custom_actions_service,
    departments_service,
    entities_service,
    entity_types_service,
    files_service,
    metadata_descriptors_service,
    organisation_service,
    permissions_service,
    persons_service,
    plugins_service,
    projects_service,
    search_filters_service,
    status_automations_service,
    task_types_service,
)
from zou.app.utils import cache, fields, permissions


def clear_open_projects_cache():
    """
    Remove the memoized open project list from the cache.
    """
    cache.cache.delete_memoized(get_open_projects)


def build_team_filter():
    """
    Return the query filter that keeps only the models of the projects whose
    team includes the user.
    """
    current_user = persons_service.get_current_user_raw()
    return Project.team.contains(current_user)


def get_studio_projects():
    """
    Return the open projects whose team includes the user, without the ones
    where the user is a client or a vendor. A route that names no project
    finds no project role: it uses this list for the data that these roles do
    not read.
    """
    outsider_project_ids = get_project_ids_with_roles("client", "vendor")
    return [
        project
        for project in related_projects()
        if project["id"] not in outsider_project_ids
    ]


def build_related_projects_filter(projects=None):
    """
    Return the query filter that keeps the open projects whose team
    includes the user, or only the given projects.
    """
    if projects is None:
        projects = related_projects()
    project_ids = [project["id"] for project in projects]
    if len(project_ids) > 0:
        return Project.id.in_(project_ids)
    else:
        return Project.id.in_(["00000000-0000-0000-0000-000000000000"])


def get_client_team_person_ids():
    """
    Return the ids of the people in the teams of the open projects of the
    current user, who is a client. A client meets only these people.
    """
    return {
        str(person.id)
        for project in related_projects_raw(with_team=True)
        for person in project.team
    }


def get_persons_for_client():
    """
    Return the people that a client meets, as present_client dicts, sorted
    by name.
    """
    persons = {
        str(person.id): person.present_client()
        for project in related_projects_raw(with_team=True)
        for person in project.team
    }
    return sorted(persons.values(), key=lambda person: person["full_name"])


def related_projects():
    """
    Return the projects of the current user as dicts. These are the open
    projects whose team includes the user.
    """
    projects = related_projects_raw()
    return Project.serialize_list(projects)


def related_projects_raw(with_team=False):
    """
    Return the projects of the current user as models. These are the open
    projects whose team includes the user. With with_team, load their teams
    with one query, not one query per project.
    """
    current_user = persons_service.get_current_user()
    query = (
        Project.query.join(
            ProjectStatus, Project.project_status_id == ProjectStatus.id
        )
        .join(ProjectPersonLink, Project.id == ProjectPersonLink.project_id)
        .filter(ProjectPersonLink.person_id == current_user["id"])
        .filter(projects_service.build_open_project_filter())
        .distinct()
    )
    if with_team:
        query = query.options(selectinload(Project.team))
    return query.all()


def get_tasks_for_entity(entity_id):
    """
    Return all the tasks of the given entity that are assigned to the
    current user.
    """
    query = (
        Task.query.join(Project)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .filter(Task.entity_id == entity_id)
        .filter(persons_service.build_assignee_filter())
        .filter(projects_service.build_open_project_filter())
    )

    return fields.serialize_value(query.all())


def get_task_types_for_entity(entity_id):
    """
    Return all the task types of the tasks of the given entity that are
    assigned to the current user.
    """
    query = (
        TaskType.query.join(Task)
        .join(Project)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .filter(Task.entity_id == entity_id)
        .filter(persons_service.build_assignee_filter())
        .filter(projects_service.build_open_project_filter())
    )

    return fields.serialize_value(query.all())


def get_assets_for_asset_type(project_id, asset_type_id):
    """
    Return all the assets of the given asset type and project for which the
    user has a task.
    """
    query = (
        Entity.query.join(EntityType)
        .join(Project)
        .join(Task, Task.entity_id == Entity.id)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .filter(EntityType.id == asset_type_id)
        .filter(Project.id == project_id)
        .filter(persons_service.build_assignee_filter())
        .filter(projects_service.build_open_project_filter())
    )

    return mask_metadata_by_project(
        "Asset", Entity.serialize_list(query.all(), obj_type="Asset")
    )


def get_asset_types_for_project(project_id):
    """
    Return all the asset types that have an asset with a task assigned to
    the current user. The assets are in the given project.
    """
    query = (
        EntityType.query.join(Entity, Entity.entity_type_id == EntityType.id)
        .join(Task, Task.entity_id == Entity.id)
        .join(Project)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .filter(Project.id == project_id)
        .filter(persons_service.build_assignee_filter())
        .filter(projects_service.build_open_project_filter())
        .filter(entity_types_service.build_asset_type_filter())
    )

    return EntityType.serialize_list(query.all(), obj_type="AssetType")


def get_sequences_for_project(project_id):
    """
    Return all the sequences of the given project in which the current user
    has a task assigned to a shot.
    """
    shot_type = entity_types_service.get_shot_type()
    sequence_type = entity_types_service.get_sequence_type()

    Shot = aliased(Entity, name="shot")
    query = (
        Entity.query.join(Shot, Shot.parent_id == Entity.id)
        .join(Task, Task.entity_id == Shot.id)
        .join(EntityType, EntityType.id == Entity.entity_type_id)
        .join(Project, Project.id == Entity.project_id)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .filter(Shot.entity_type_id == shot_type["id"])
        .filter(Entity.entity_type_id == sequence_type["id"])
        .filter(Project.id == project_id)
        .filter(persons_service.build_assignee_filter())
        .filter(projects_service.build_open_project_filter())
    )

    return mask_metadata_by_project(
        "Sequence", Entity.serialize_list(query.all(), obj_type="Sequence")
    )


def get_project_episodes(project_id):
    """
    Return all the episodes of the given project in which the current user
    has a task assigned to a shot.
    """
    shot_type = entity_types_service.get_shot_type()
    sequence_type = entity_types_service.get_sequence_type()
    episode_type = entity_types_service.get_episode_type()

    Shot = aliased(Entity, name="shot")
    Sequence = aliased(Entity, name="sequence")
    query = (
        Entity.query.join(Sequence, Sequence.parent_id == Entity.id)
        .join(Shot, Shot.parent_id == Sequence.id)
        .join(Task, Task.entity_id == Shot.id)
        .join(Project, Project.id == Entity.project_id)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .filter(Shot.entity_type_id == shot_type["id"])
        .filter(Sequence.entity_type_id == sequence_type["id"])
        .filter(Entity.entity_type_id == episode_type["id"])
        .filter(Project.id == project_id)
        .filter(persons_service.build_assignee_filter())
        .filter(projects_service.build_open_project_filter())
    )

    return mask_metadata_by_project(
        "Episode", Entity.serialize_list(query.all(), obj_type="Episode")
    )


def get_shots_for_sequence(sequence_id):
    """
    Return all the shots of the given sequence for which the user has an
    assigned task.
    """
    shot_type = entity_types_service.get_shot_type()
    query = (
        Entity.query.join(Task)
        .join(Project)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .join(EntityType)
        .filter(Entity.entity_type_id == shot_type["id"])
        .filter(Entity.parent_id == sequence_id)
        .filter(persons_service.build_assignee_filter())
        .filter(projects_service.build_open_project_filter())
    )

    return mask_metadata_by_project(
        "Shot", Entity.serialize_list(query.all(), obj_type="Shot")
    )


def get_scenes_for_sequence(sequence_id):
    """
    Return all the layout scenes of the given sequence for which the user
    has an assigned task.
    """
    scene_type = entity_types_service.get_scene_type()
    query = (
        Entity.query.join(Task)
        .join(Project)
        .join(ProjectStatus, Project.project_status_id == ProjectStatus.id)
        .join(EntityType)
        .filter(Entity.entity_type_id == scene_type["id"])
        .filter(Entity.parent_id == sequence_id)
        .filter(persons_service.build_assignee_filter())
        .filter(projects_service.build_open_project_filter())
    )

    return mask_metadata_by_project(
        "Scene", Entity.serialize_list(query.all(), obj_type="Scene")
    )


def get_open_projects(name=None):
    """
    Return all the open projects whose team includes the current user. The
    metadata descriptors of each project are limited by the role of the user
    on it. An admin gets all the open projects.
    """
    query = Project.query.join(
        ProjectStatus, Project.project_status_id == ProjectStatus.id
    ).filter(projects_service.build_open_project_filter())

    if name is not None:
        query = query.filter(Project.name == name)

    if not permissions.has_admin_permissions():
        current_user = persons_service.get_current_user()
        query = query.join(
            ProjectPersonLink, Project.id == ProjectPersonLink.project_id
        )
        query = query.filter(ProjectPersonLink.person_id == current_user["id"])

    return serialize_projects(query)


def serialize_projects(query):
    """
    Serialize the projects of the given query with their extra data. The
    metadata descriptors of each project are limited by the role of the user
    on it.
    """
    projects = projects_service.with_project_relations(query).all()
    return projects_service.serialize_projects_with_extra_data(
        projects,
        get_descriptor_visibilities([project.id for project in projects]),
    )


def get_descriptor_visibilities(project_ids):
    """
    Return the (project_ids, for_client, vendor_departments) triples that
    limit the metadata descriptors of the given projects for the current
    user. Group them by the role of the user on each project. A list finds
    no project role. Thus, a role check reads the global role for all the
    projects. Read the role of each team link instead. An admin keeps the
    global role, as in the project access check.
    """
    current_user = persons_service.get_current_user()
    project_roles = {}
    if not permissions.has_admin_permissions():
        project_roles = get_project_roles()

    project_ids_by_role = defaultdict(list)
    for project_id in project_ids:
        role = project_roles.get(str(project_id))
        if role in (None, "admin"):
            # An admin role on a team link is invalid data. The role checks
            # also read it as the global role.
            role = current_user["role"]
        project_ids_by_role[role].append(project_id)
    descriptor_visibilities = []
    for role, role_project_ids in project_ids_by_role.items():
        for_client, vendor_departments = (
            permissions_service.get_descriptor_visibility(role)
        )
        descriptor_visibilities.append(
            (role_project_ids, for_client, vendor_departments)
        )
    return descriptor_visibilities


def mask_metadata_by_project(entity_type, entities):
    """
    Hide, in place, the metadata that the current user must not see in a list
    of entities of any project. Use the role of the user on each project.
    """
    entities_by_project = defaultdict(list)
    for entity in entities:
        entities_by_project[entity["project_id"]].append(entity)
    for project_ids, *visibility in get_descriptor_visibilities(
        list(entities_by_project)
    ):
        for project_id in project_ids:
            metadata_descriptors_service.remove_hidden_metadata(
                entity_type, visibility, entities_by_project[project_id]
            )
    return entities


def get_open_project_ids():
    """
    Return all the open project ids whose team includes the current user.
    For an admin, return all the open project ids.
    """
    return [project["id"] for project in get_open_projects()]


def get_managed_open_project_ids():
    """
    Return the open project ids that the current user manages. A person
    with the manager role can be a client or a vendor on one project. For
    an admin, return all the open project ids.
    """
    project_ids = get_open_project_ids()
    if permissions.has_admin_permissions():
        return project_ids
    managed_ids = set(get_project_ids_with_roles("manager"))
    return [
        project_id for project_id in project_ids if project_id in managed_ids
    ]


def get_projects(name=None):
    """
    Return all the projects whose team includes the current user.
    """
    return serialize_projects(get_projects_query(name))


def get_projects_query(name=None):
    """
    Return the query of the projects whose team includes the current user.
    """
    current_user = persons_service.get_current_user()
    query = (
        Project.query.join(
            ProjectStatus, Project.project_status_id == ProjectStatus.id
        )
        .join(ProjectPersonLink, Project.id == ProjectPersonLink.project_id)
        .filter(ProjectPersonLink.person_id == current_user["id"])
    )

    if name is not None:
        query = query.filter(func.lower(Project.name) == name.lower())

    return query


def get_project_by_name(project_name):
    """
    Return the project of the current user that has the given name. The
    comparison ignores the case. If no project matches, raise an exception.
    """
    projects = get_projects(name=project_name)
    if not projects:
        raise ProjectNotFoundException()
    return projects[0]


def get_unread_notifications_count():
    """
    Return the number of unread notifications.
    """
    current_user = persons_service.get_current_user()
    return Notification.query.filter_by(
        person_id=current_user["id"], read=False
    ).count()


def get_project_roles():
    """
    Return a dict that maps project ids to the explicit role of the current
    user on them. The dict does not include the projects where the user has
    their global role.
    """
    current_user = persons_service.get_current_user()
    return {
        str(link.project_id): getattr(link.role, "code", link.role)
        for link in ProjectPersonLink.query.filter(
            ProjectPersonLink.person_id == current_user["id"],
            ProjectPersonLink.role.isnot(None),
        )
    }


def get_team_project_roles():
    """
    Return a dict that maps the id of each project of the teams of the
    current user to the role of the user there. This is the role of their
    team link. If the link has no role, it is their global role. A list
    finds no project role. Thus, a role check reads the global role for
    all the rows. Read the role on the project of each row instead. An
    admin keeps the global role, as in the project access check, and gets
    an empty dict.
    """
    if permissions.has_admin_permissions():
        return {}
    current_user = persons_service.get_current_user()
    project_roles = {}
    for link in ProjectPersonLink.query.filter(
        ProjectPersonLink.person_id == current_user["id"]
    ):
        role = getattr(link.role, "code", link.role)
        if role in (None, "admin"):
            # An admin role on a team link is invalid data. The role checks
            # also read it as the global role.
            role = current_user["role"]
        project_roles[str(link.project_id)] = role
    return project_roles


def get_project_ids_with_roles(*roles):
    """
    Return the ids of the projects of the teams of the current user where
    the role of the user is one of the given roles. Read the role for each
    project, as get_team_project_roles does.
    """
    return [
        project_id
        for project_id, role in get_team_project_roles().items()
        if role in roles
    ]


def build_related_preview_files_filter():
    """
    Return the filter that keeps the preview files that the current user can
    read, for a query joined to their task and project. Use the role of the
    user on each project: a vendor reads the previews of their tasks, and a
    client reads no rejected preview and no preview of a hidden task type.
    """
    return and_(
        build_related_projects_filter(),
        or_(
            Task.project_id.not_in(get_project_ids_with_roles("vendor")),
            persons_service.build_assignee_exists_filter(),
        ),
        or_(
            Task.project_id.not_in(get_project_ids_with_roles("client")),
            and_(
                PreviewFile.validation_status != "rejected",
                entities_service.build_client_visible_task_filter(),
            ),
        ),
    )


def build_supervision_scope_filter(roles, department_ids):
    """
    Return the task filter that the manager and supervisor roles of the
    given team roles give on the work of other people:
    - all the tasks of a managed project
    - the tasks of the given departments on a supervised project.
    The department limit applies for each project. Thus, a supervisor of
    one project reads all the departments of the projects that they
    manage. A supervisor without a department reads all the departments of
    the projects that they supervise.
    """
    supervised = Task.project_id.in_(
        [pid for pid, role in roles.items() if role == "supervisor"]
    )
    if department_ids:
        supervised = and_(
            supervised, TaskType.department_id.in_(department_ids)
        )
    return or_(
        Task.project_id.in_(
            [pid for pid, role in roles.items() if role == "manager"]
        ),
        supervised,
    )


def get_context():
    """
    Build all the data that the client needs at login in one payload:
    - projects
    - task types
    - statuses
    - departments
    - studios
    - closures
    - persons
    - custom actions
    - the filters of the user.
    All the data is for the current user. Only an admin gets the salaries.
    """
    if permissions.has_client_permissions():
        persons = get_persons_for_client()
    elif permissions.has_manager_permissions():
        persons = persons_service.get_persons()
        if not permissions.has_admin_permissions():
            persons = [
                {
                    key: value
                    for key, value in person.items()
                    if key != "daily_salary"
                }
                for person in persons
            ]
    else:
        persons = persons_service.get_persons(minimal=True)

    context = {
        "asset_types": entity_types_service.get_asset_types(),
        "custom_actions": custom_actions_service.get_custom_actions(),
        "status_automations": status_automations_service.get_status_automations(),
        "departments": departments_service.get_departments(),
        "studios": task_types_service.get_studios(),
        "closures": closures_service.get_closures(),
        "notification_count": get_unread_notifications_count(),
        "persons": persons,
        "project_status": projects_service.get_project_statuses(),
        "project_roles": get_project_roles(),
        "projects": get_open_projects(),
        "task_types": task_types_service.get_task_types(),
        "task_status": task_types_service.get_task_statuses(),
        "search_filters": search_filters_service.get_filters(),
        "search_filter_groups": search_filters_service.get_filter_groups(),
        "preview_background_files": files_service.get_preview_background_files(),
        "plugins": plugins_service.get_plugins(),
    }

    if permissions.has_admin_permissions():
        context["user_limit"] = organisation_service.get_user_limit()
    return context
