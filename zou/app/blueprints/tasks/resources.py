from flask import request
from flask.views import MethodView
from flask_jwt_extended import jwt_required

from zou.app.blueprints.tasks.schemas import (
    AssignPersonSchema,
    AssignTasksSchema,
    CommentPreviewSchema,
    SetTasksMainPreviewSchema,
    SetTasksPrioritySchema,
    TimeSpentSchema,
    UnassignTasksSchema,
)
from zou.app.exceptions import (
    CommentNotFoundException,
    PersonNotFoundException,
    TaskNotFoundException,
    WrongDateFormatException,
    WrongParameterException,
)
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    assets_service,
    comments_service,
    concepts_service,
    deletion_service,
    edits_service,
    entities_service,
    entity_types_service,
    files_service,
    notifications_service,
    permissions_service,
    persons_service,
    preview_files_service,
    projects_service,
    schedule_service,
    shots_service,
    subscriptions_service,
    task_types_service,
    tasks_service,
    time_spents_service,
    todos_service,
    user_service,
)
from zou.app.utils import (
    date_helpers,
    http_cache,
    permissions,
    query,
    validation,
)
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class AddPreviewResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["AddPreviewResource_post"])
    def post(self, task_id, comment_id):
        """
        Add task preview
        """
        body = validation.validate_request_body(CommentPreviewSchema)

        permissions_service.check_task_work_access(task_id)
        comment = comments_service.get_task_comment(task_id, comment_id)
        # What a client writes stays hidden from an artist and from a vendor.
        # They do not add a revision to it either.
        permissions_service.check_comment_access(comment_id, comment=comment)

        person = persons_service.get_current_user()
        preview_file = comments_service.add_preview_file_to_comment(
            comment_id, person["id"], task_id, body.revision
        )
        return preview_file, 201


class AddExtraPreviewResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["AddExtraPreviewResource_post"])
    def post(self, task_id, comment_id, preview_file_id):
        """
        Add preview to comment
        """
        permissions_service.check_task_work_access(task_id)
        related_preview_file = comments_service.get_comment_preview_file(
            task_id, comment_id, preview_file_id
        )
        # What a client writes stays hidden from an artist and from a vendor.
        # They do not add a preview to it either.
        permissions_service.check_comment_access(comment_id)

        person = persons_service.get_current_user()
        preview_file = comments_service.add_preview_file_to_comment(
            comment_id, person["id"], task_id, related_preview_file["revision"]
        )
        return preview_file, 201

    @jwt_required()
    @swag_from(SPECS["AddExtraPreviewResource_delete"])
    def delete(self, task_id, comment_id, preview_file_id):
        """
        Delete preview from comment
        """
        self.check_id_parameter(task_id)
        self.check_id_parameter(comment_id)
        self.check_id_parameter(preview_file_id)
        task = tasks_service.get_task(task_id)
        permissions_service.check_task_work_access(task_id)
        comments_service.get_comment_preview_file(
            task_id, comment_id, preview_file_id
        )
        # A client cannot get to a comment hidden from it, for example an
        # internal revision.
        permissions_service.check_comment_access(comment_id)
        force = self.get_force()
        if force:
            # Force purges the stored files immediately. The preview file route
            # gives this right only to the managers.
            permissions_service.check_manager_project_access(
                task["project_id"]
            )
        deletion_service.remove_preview_file_by_id(
            preview_file_id, force=force
        )
        return "", 204


class TaskPreviewsResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["TaskPreviewsResource_get"])
    def get(self, task_id):
        """
        Get task previews
        """
        permissions_service.check_task_access(task_id)
        return permissions_service.keep_previews_a_client_sees(
            files_service.get_preview_files_for_task(task_id)
        )


class TaskCommentsResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["TaskCommentsResource_get"])
    def get(self, task_id):
        """
        Get task comments
        """
        permissions_service.check_task_access(task_id)
        is_client = permissions.has_client_permissions()
        is_manager = permissions.has_manager_permissions()
        is_supervisor = permissions.has_supervisor_permissions()
        return comments_service.get_comments(
            task_id, is_client, is_manager or is_supervisor
        )


class TaskCommentResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["TaskCommentResource_get"])
    def get(self, task_id, comment_id):
        """
        Get comment
        """
        comment = comments_service.get_comment(comment_id)
        if comment["object_id"] != task_id:
            raise CommentNotFoundException
        permissions_service.check_comment_access(
            comment["id"], comment=comment
        )
        if not (
            permissions.has_client_permissions()
            or permissions.has_at_least_supervisor_permissions()
        ):
            comments_service.remove_client_replies(
                [comment], tasks_service.get_task(task_id)["project_id"]
            )
        return comment

    @jwt_required()
    @swag_from(SPECS["TaskCommentResource_delete"])
    def delete(self, task_id, comment_id):
        """
        Delete comment
        """
        comment = comments_service.get_comment(comment_id)
        if comment["object_id"] != task_id:
            raise CommentNotFoundException
        task = tasks_service.get_task(comment["object_id"])
        permissions_service.resolve_project_role(task["project_id"])
        if permissions.has_manager_permissions():
            permissions_service.check_project_access(task["project_id"])
        else:
            permissions_service.check_person_access(comment["person_id"])
        comments_service.remove_task_comment(
            comment_id, comment["object_id"], comment["person_id"]
        )
        return "", 204


def get_person_tasks_projects(person_id):
    """
    Return the projects where the current user can list the tasks of the given
    person. An admin gets the open projects. The other roles get their own open
    projects, without the ones where they are a client, or a vendor if the
    person is not themselves. Clients and vendors get none. A vendor can only
    ask about themselves. If the person is a bot, raise PermissionDenied.
    """
    permissions_service.check_person_is_not_bot(person_id)
    current_user = persons_service.get_current_user()
    if (
        person_id != current_user["id"]
        and permissions.has_vendor_permissions()
    ):
        raise permissions.PermissionDenied
    if permissions.has_vendor_permissions():
        person = persons_service.get_person(person_id)
        if person["role"] == "vendor":
            return []
    elif permissions.has_client_permissions():
        return []
    if permissions.has_admin_permissions():
        return projects_service.open_projects()
    if person_id != current_user["id"]:
        return user_service.get_studio_projects()
    client_project_ids = user_service.get_project_ids_with_roles("client")
    return [
        project
        for project in user_service.related_projects()
        if project["id"] not in client_project_ids
    ]


class PersonTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["PersonTasksResource_get"])
    def get(self, person_id):
        """
        Get person open tasks
        """
        projects = get_person_tasks_projects(person_id)
        if not projects:
            return []
        return todos_service.get_person_tasks(person_id, projects)


class PersonRelatedTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["PersonRelatedTasksResource_get"])
    def get(self, person_id, task_type_id):
        """
        Get person tasks for type
        """
        projects = get_person_tasks_projects(person_id)
        if not projects:
            return []
        return todos_service.get_person_related_tasks(
            person_id, task_type_id, projects
        )


class PersonDoneTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["PersonDoneTasksResource_get"])
    def get(self, person_id):
        """
        Get person done tasks
        """
        projects = get_person_tasks_projects(person_id)
        if not projects:
            return []
        return todos_service.get_person_done_tasks(person_id, projects)


def get_entities_from_request(project_id, get_entity, get_entities):
    """
    Return the entities of the project that the ID list of the request body
    gives. Skip the IDs of other projects silently. If the body gives no ID,
    return the result of `get_entities` for the query criterions of the
    request, limited to the project.
    """
    entity_ids = validation.validate_id_list(required=False)
    if isinstance(entity_ids, list) and len(entity_ids) > 0:
        entities = [get_entity(entity_id) for entity_id in entity_ids]
        return [
            entity for entity in entities if entity["project_id"] == project_id
        ]
    criterions = query.get_query_criterions_from_request(request)
    criterions["project_id"] = project_id
    return get_entities(criterions)


class CreateShotTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["CreateShotTasksResource_post"])
    def post(self, project_id, task_type_id):
        """
        Create shot tasks
        """
        permissions_service.check_manager_project_access(project_id)
        task_type = task_types_service.get_task_type(task_type_id)

        shots = get_entities_from_request(
            project_id, shots_service.get_shot, shots_service.get_shots
        )

        tasks = tasks_service.create_tasks(task_type, shots)
        return tasks, 201


class CreateConceptTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["CreateConceptTasksResource_post"])
    def post(self, project_id, task_type_id):
        """
        Create concept tasks
        """
        permissions_service.check_project_access(project_id)
        if (
            permissions.has_vendor_permissions()
            or permissions.has_client_permissions()
        ):
            raise permissions.PermissionDenied
        task_type = task_types_service.get_task_type(task_type_id)

        concepts = get_entities_from_request(
            project_id,
            concepts_service.get_concept,
            concepts_service.get_concepts,
        )

        for concept in concepts:
            permissions_service.check_entity_access(concept["id"])

        tasks = tasks_service.create_tasks(task_type, concepts)
        return tasks, 201


class CreateEntityTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["CreateEntityTasksResource_post"])
    def post(self, project_id, entity_type, task_type_id):
        """
        Create entity tasks
        """
        permissions_service.check_manager_project_access(project_id)
        task_type = task_types_service.get_task_type(task_type_id)
        entity_type_dict = (
            entity_types_service.get_entity_type_by_name_or_not_found(
                entity_type.capitalize()
            )
        )

        entities = get_entities_from_request(
            project_id,
            entities_service.get_entity,
            lambda criterions: entities_service.get_entities_for_project(
                project_id,
                entity_type_dict["id"],
                episode_id=criterions.get("episode_id", None),
            ),
        )

        if entity_types_service.is_asset_type(entity_type_dict):
            entities = projects_service.filter_assets_in_workflow(
                project_id, task_type_id, entities
            )
        tasks = tasks_service.create_tasks(task_type, entities)
        return tasks, 201


class CreateAssetTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["CreateAssetTasksResource_post"])
    def post(self, project_id, task_type_id):
        """
        Create asset tasks
        """
        permissions_service.check_manager_project_access(project_id)
        task_type = task_types_service.get_task_type(task_type_id)

        assets = get_entities_from_request(
            project_id, assets_service.get_asset, assets_service.get_assets
        )

        assets = projects_service.filter_assets_in_workflow(
            project_id, task_type_id, assets
        )
        tasks = tasks_service.create_tasks(task_type, assets)
        return tasks, 201


class CreateEditTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["CreateEditTasksResource_post"])
    def post(self, project_id, task_type_id):
        """
        Create edit tasks
        """
        permissions_service.check_manager_project_access(project_id)
        task_type = task_types_service.get_task_type(task_type_id)

        edits = get_entities_from_request(
            project_id, edits_service.get_edit, edits_service.get_edits
        )

        tasks = tasks_service.create_tasks(task_type, edits)
        return tasks, 201


class ClearAssignationResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["ClearAssignationResource_put"])
    def put(self):
        """
        Clear task assignations
        """
        body = validation.validate_request_body(UnassignTasksSchema)

        tasks = []
        for task_id in body.task_ids:
            try:
                permissions_service.check_task_department_access_for_unassign(
                    task_id, body.person_id
                )
                tasks_service.clear_assignation(
                    task_id, person_id=body.person_id
                )
                tasks.append(task_id)
            except permissions.PermissionDenied:
                pass
            except TaskNotFoundException:
                pass

        return tasks


class SetTasksPriorityResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["SetTasksPriorityResource_put"])
    def put(self):
        """
        Set tasks priority
        """
        body = validation.validate_request_body(SetTasksPrioritySchema)

        data = {"priority": body.priority}
        tasks = []
        for task_id in body.task_ids:
            try:
                task = tasks_service.get_task(task_id)
                permissions_service.check_supervisor_task_access(task, data)
                tasks.append(tasks_service.update_task(task_id, dict(data)))
            except permissions.PermissionDenied:
                pass
            except TaskNotFoundException:
                pass

        return tasks


class TasksAssignResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["TasksAssignResource_put"])
    def put(self, person_id):
        """
        Assign tasks to person
        """
        body = validation.validate_request_body(AssignTasksSchema)

        tasks = []
        current_user = persons_service.get_current_user()
        for task_id in body.task_ids:
            try:
                project_id = tasks_service.get_task(task_id)["project_id"]
                permissions_service.check_person_is_not_bot(
                    person_id, project_id
                )
                permissions_service.check_task_department_access(
                    task_id, person_id
                )
                task = tasks_service.assign_task(
                    task_id, person_id, current_user["id"]
                )
                notifications_service.create_assignation_notification(
                    task_id, person_id
                )
                tasks.append(task)
            except TaskNotFoundException:
                pass
            except permissions.PermissionDenied:
                pass
            except PersonNotFoundException:
                return {"error": "Assignee doesn't exist in database."}, 400
        for project_id in {task["project_id"] for task in tasks}:
            projects_service.add_team_member(project_id, person_id)

        return tasks


class TaskAssignResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["TaskAssignResource_put"])
    def put(self, task_id):
        """
        Assign task to person
        """
        body = validation.validate_request_body(AssignPersonSchema)
        person_id = body.person_id
        current_user = persons_service.get_current_user()
        try:
            project_id = tasks_service.get_task(task_id)["project_id"]
            permissions_service.check_person_is_not_bot(person_id, project_id)
            permissions_service.check_task_department_access(
                task_id, person_id
            )
            task = tasks_service.assign_task(
                task_id, person_id, current_user["id"]
            )
            notifications_service.create_assignation_notification(
                task_id, person_id
            )
            projects_service.add_team_member(task["project_id"], person_id)
        except PersonNotFoundException:
            return {"error": "Assignee doesn't exist in database."}, 400

        return task


class TaskFullResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["TaskFullResource_get"])
    def get(self, task_id):
        """
        Get task full
        """
        # Resolve the role on the project. The role changes the shape of the
        # persons.
        permissions_service.check_task_access(task_id)
        task = tasks_service.get_full_task(
            task_id,
            persons_service.get_current_user()["id"],
            # A manager here can also be an artist who manages this project
            # only. The contract, the phone, and the salary stay with the
            # admins.
            minimal_persons=not permissions.has_admin_permissions(),
            with_emails=permissions.has_manager_permissions(),
        )
        task["entity"] = permissions_service.mask_entity_metadata(
            entities_service.get_for_entity_from_task(task), task["entity"]
        )
        for entity_type in ("Sequence", "Episode"):
            key = entity_type.lower()
            if key in task:
                task[key] = permissions_service.mask_entity_metadata(
                    entity_type, task[key]
                )
        if permissions.has_client_permissions():
            task = entities_service.blank_task_for_client(task)
            task["persons"] = []
            task.pop("assigner", None)
        return task


class TaskForEntityResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["TaskForEntityResource_get"])
    def get(self, entity_id, task_type_id):
        """
        Get tasks for entity and type
        """
        entity = entities_service.get_entity(entity_id)
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_entity_access(entity_id)
        return entities_service.blank_tasks_for_current_user(
            tasks_service.get_tasks_for_entity_and_task_type(
                entity_id, task_type_id
            ),
            entity["project_id"],
        )


class SetTimeSpentResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["SetTimeSpentResource_post"])
    def post(self, task_id, date, person_id):
        """
        Set time spent
        """
        project_id = tasks_service.get_task(task_id)["project_id"]
        permissions_service.check_person_is_not_bot(person_id, project_id)
        body = validation.validate_request_body(TimeSpentSchema)
        try:
            permissions_service.check_time_spent_access(task_id, person_id)
            time_spent = time_spents_service.create_or_update_time_spent(
                task_id,
                person_id,
                date_helpers.get_date_from_string(date),
                body.duration,
            )
            return time_spent, 201
        except ValueError:
            raise WrongParameterException("Invalid date format.")
        except WrongDateFormatException:
            raise WrongParameterException("Wrong date format.")

    @jwt_required()
    @swag_from(SPECS["SetTimeSpentResource_delete"])
    def delete(self, task_id, date, person_id):
        """
        Delete time spent
        """
        project_id = tasks_service.get_task(task_id)["project_id"]
        permissions_service.check_person_is_not_bot(person_id, project_id)
        try:
            permissions_service.check_time_spent_access(task_id, person_id)
            time_spent = time_spents_service.delete_time_spent(
                task_id,
                person_id,
                date_helpers.get_date_from_string(date),
            )
            return time_spent, 200
        except ValueError:
            raise WrongParameterException("Invalid date format.")
        except WrongDateFormatException:
            raise WrongParameterException("Wrong date format.")


class AddTimeSpentResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["AddTimeSpentResource_post"])
    def post(self, task_id, date, person_id):
        """
        Add time spent
        """
        project_id = tasks_service.get_task(task_id)["project_id"]
        permissions_service.check_person_is_not_bot(person_id, project_id)
        body = validation.validate_request_body(TimeSpentSchema)
        try:
            permissions_service.check_time_spent_access(task_id, person_id)
            time_spent = time_spents_service.create_or_update_time_spent(
                task_id,
                person_id,
                date_helpers.get_date_from_string(date),
                body.duration,
                add=True,
            )
            return time_spent, 201
        except ValueError:
            raise WrongParameterException("Invalid date format.")
        except WrongDateFormatException:
            raise WrongParameterException("Wrong date format.")


class GetTimeSpentResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["GetTimeSpentResource_get"])
    def get(self, task_id):
        """
        Get task time spent
        """
        permissions_service.check_task_access(task_id)
        permissions_service.block_access_to_client()
        return time_spents_service.get_time_spents_for_task(task_id)


class GetTimeSpentDateResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["GetTimeSpentDateResource_get"])
    def get(self, task_id, date):
        """
        Get task time spent for date
        """
        try:
            permissions_service.check_task_access(task_id)
            permissions_service.block_access_to_client()
            return time_spents_service.get_time_spents_for_task(task_id, date)
        except WrongDateFormatException:
            raise WrongParameterException("Wrong date format.")


class DeleteAllTasksForTaskTypeResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["DeleteAllTasksForTaskTypeResource_delete"])
    def delete(self, project_id, task_type_id):
        """
        Delete tasks for type
        """
        permissions_service.check_manager_project_access(project_id)
        projects_service.get_project(project_id)
        task_types_service.get_task_type(task_type_id)
        deletion_service.remove_tasks_for_project_and_task_type(
            project_id, task_type_id
        )
        return "", 204


class DeleteTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["DeleteTasksResource_post"])
    def post(self, project_id):
        """
        Delete tasks batch
        """
        permissions_service.check_manager_project_access(project_id)
        task_ids = validation.validate_id_list()
        task_ids = deletion_service.remove_tasks(project_id, task_ids)
        return task_ids, 200


class ProjectSubscriptionsResource(MethodView):

    @jwt_required()
    @permissions.require_admin
    @swag_from(SPECS["ProjectSubscriptionsResource_get"])
    def get(self, project_id):
        """
        Get project subscriptions
        """
        projects_service.get_project(project_id)
        return subscriptions_service.get_subscriptions_for_project(project_id)


class ProjectNotificationsResource(MethodView, ArgsMixin):

    @jwt_required()
    @permissions.require_admin
    @swag_from(SPECS["ProjectNotificationsResource_get"])
    def get(self, project_id):
        """
        Get project notifications
        """
        projects_service.get_project(project_id)
        return notifications_service.get_notifications_for_project(
            project_id, **self.get_paging()
        )


class ProjectTasksResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["ProjectTasksResource_get"])
    def get(self, project_id):
        """
        Get project tasks
        """
        projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        # The validator hashes all the inputs that change the response: the
        # Zou version, the freshness signal of the tasks, the caller, and its
        # effective role. Thus, after a role change or an account switch in the
        # same browser, a payload made for another person never validates.
        # With an episode, the signal also covers the entities and the
        # project, which the episode filter reads.
        current_user = persons_service.get_current_user()
        episode_id = self.get_episode_id()
        is_client = permissions.has_client_permissions()
        etag = http_cache.build_etag(
            tasks_service.get_project_tasks_fingerprint(
                project_id,
                # The row of the project also changes with the task types that
                # are hidden from the clients.
                episode_filter=episode_id is not None or is_client,
            ),
            current_user["id"],
            permissions.get_effective_role(),
        )
        if http_cache.is_fresh(etag):
            return http_cache.not_modified(etag)
        task_type_id = self.get_task_type_id()
        tasks = todos_service.get_tasks_for_project(
            project_id,
            task_type_id=task_type_id,
            episode_id=episode_id,
            only_assigned=permissions.has_vendor_permissions(),
            for_client=is_client,
            **self.get_paging(),
        )
        if isinstance(tasks, dict):
            tasks["data"] = entities_service.blank_tasks_for_current_user(
                tasks["data"], project_id
            )
        else:
            tasks = entities_service.blank_tasks_for_current_user(
                tasks, project_id
            )
        return http_cache.json_response(tasks, etag)


class ProjectCommentsResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["ProjectCommentsResource_get"])
    def get(self, project_id):
        """
        Get project comments
        """
        projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        if (
            permissions.has_vendor_permissions()
            or permissions.has_client_permissions()
        ):
            raise permissions.PermissionDenied
        return comments_service.get_comments_for_project(
            project_id,
            with_clients=permissions.has_at_least_supervisor_permissions(),
            with_drafts=permissions.has_at_least_supervisor_permissions(),
            **self.get_paging(),
        )


class ProjectPreviewFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @permissions.require_admin
    @swag_from(SPECS["ProjectPreviewFilesResource_get"])
    def get(self, project_id):
        """
        Get project preview files
        """
        projects_service.get_project(project_id)
        return files_service.get_preview_files_for_project(
            project_id, **self.get_paging()
        )


class SetTaskMainPreviewResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SetTaskMainPreviewResource_put"])
    def put(self, task_id):
        """
        Set main preview from task
        """
        task = tasks_service.get_task(task_id)
        permissions_service.check_project_access(task["project_id"])
        permissions_service.check_entity_access(task["entity_id"])
        # Clients review the content, but they must not change the illustration
        # of an entity.
        if permissions.has_client_permissions():
            raise permissions.PermissionDenied
        preview_file = preview_files_service.get_last_preview_file_for_task(
            task_id
        )
        if preview_file is None:
            raise WrongParameterException(
                "This task has no preview file to set as the main preview."
            )
        return tasks_service.update_entity_preview(
            task["entity_id"], preview_file["id"]
        )


class SetTasksMainPreviewResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SetTasksMainPreviewResource_put"])
    def put(self):
        """
        Set main preview from several tasks
        """
        body = validation.validate_request_body(SetTasksMainPreviewSchema)
        entities = []
        for task_id in body.task_ids:
            task = tasks_service.get_task(task_id)
            permissions_service.check_project_access(task["project_id"])
            permissions_service.check_entity_access(task["entity_id"])
            # Clients review the content, but they must not change the
            # illustration of an entity. The test comes after
            # check_project_access, which resolves the project role. Before
            # that call, the test reads the global role, and a client on this
            # production gets through. The route of one task uses the same
            # order.
            if permissions.has_client_permissions():
                raise permissions.PermissionDenied
            preview_file = (
                preview_files_service.get_last_preview_file_for_task(task_id)
            )
            if preview_file is not None:
                entities.append(
                    tasks_service.update_entity_preview(
                        task["entity_id"], preview_file["id"]
                    )
                )
        return entities


def check_team_schedule_access(open_project_ids):
    """
    Let a supervisor or a manager into the team schedule, and an artist who
    is a supervisor or a manager on one of the given open projects of their
    teams. Clients and vendors stay out.
    """
    if permissions.has_at_least_supervisor_permissions():
        return
    if persons_service.get_current_user()["role"] != "user":
        raise permissions.PermissionDenied
    supervised_project_ids = user_service.get_project_ids_with_roles(
        "supervisor", "manager"
    )
    if not set(supervised_project_ids) & set(open_project_ids):
        raise permissions.PermissionDenied


class PersonsTasksDatesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["PersonsTasksDatesResource_get"])
    def get(self):
        """
        Get persons tasks dates
        """
        project_id = self.get_project_id()
        project_ids = None
        busy_project_ids = None
        if not permissions.has_admin_permissions():
            # Supervisors and managers get to the team schedule page, and so
            # do the artists who are one of them on an open project. They see
            # only the projects of their teams. If the call names a project,
            # the route resolves the role on that project before the check.
            if project_id is not None:
                if not permissions_service.check_belong_to_project(project_id):
                    raise permissions.PermissionDenied
                permissions.check_at_least_supervisor_permissions()
            else:
                project_ids = user_service.get_open_project_ids()
                check_team_schedule_access(project_ids)
                # The other open productions come back as anonymous busy
                # periods: only pairs of dates. Thus, the schedule can show
                # that a person is busy, but it does not show the production or
                # the task.
                own_project_ids = set(project_ids)
                busy_project_ids = [
                    open_project_id
                    for open_project_id in projects_service.open_project_ids()
                    if open_project_id not in own_project_ids
                ]
        return schedule_service.get_persons_tasks_dates(
            project_id=project_id,
            project_ids=project_ids,
            busy_project_ids=busy_project_ids,
        )


def check_open_tasks_filter_args(resource, args):
    """
    Reject the malformed filter values of the open tasks with a 400. Thus, they
    do not reach the SQL layer as invalid UUID or date binds.
    """
    for field in (
        "project_id",
        "task_type_id",
        "task_status_id",
        "studio_id",
        "department_id",
    ):
        if args[field] is not None:
            resource.check_id_parameter(args[field])
    if args["person_id"] not in (None, "unassigned"):
        for person_id in args["person_id"].split(","):
            resource.check_id_parameter(person_id)
    resource.parse_date_parameter(args["start_date"], "start_date")
    resource.parse_date_parameter(args["due_date"], "due_date")


def check_open_tasks_access(project_id):
    """
    Refuse the open tasks pool to clients and vendors. If the call names a
    project, the access check of that project runs first. Thus, the check reads
    the role on that project.
    """
    if project_id is not None:
        permissions_service.check_project_access(project_id)
    permissions_service.block_access_to_client()
    permissions_service.block_access_to_vendor()


class OpenTasksResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["OpenTasksResource_get"])
    def get(self):
        """
        Get open tasks
        """
        args = self.get_args(
            [
                ("task_type_id", None, False, str),
                ("project_id", None, False, str),
                ("person_id", None, False, str),
                ("task_status_id", None, False, str),
                ("studio_id", None, False, str),
                ("department_id", None, False, str),
                ("start_date", None, False, str),
                ("due_date", None, False, str),
                ("priority", None, False, int),
                ("page", None, False, int),
                ("limit", 100, False, int),
            ]
        )
        check_open_tasks_filter_args(self, args)
        check_open_tasks_access(args["project_id"])
        return todos_service.get_open_tasks(
            tasks_service.OpenTasksFilters.from_args(args),
            page=args["page"],
            limit=args["limit"],
        )


class OpenTasksStatsResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["OpenTasksStatsResource_get"])
    def get(self):
        """
        Get open tasks stats
        """
        check_open_tasks_access(None)
        return todos_service.get_open_tasks_stats()


class OpenTasksBurndownResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["OpenTasksBurndownResource_get"])
    def get(self):
        """
        Get open tasks burndown
        """
        args = self.get_args(
            [
                ("task_type_id", None, False, str),
                ("project_id", None, False, str),
                ("person_id", None, False, str),
                ("task_status_id", None, False, str),
                ("studio_id", None, False, str),
                ("department_id", None, False, str),
                ("start_date", None, False, str),
                ("due_date", None, False, str),
                ("priority", None, False, int),
            ]
        )
        check_open_tasks_filter_args(self, args)
        check_open_tasks_access(args["project_id"])
        return todos_service.get_open_tasks_burndown(
            tasks_service.OpenTasksFilters.from_args(args)
        )
