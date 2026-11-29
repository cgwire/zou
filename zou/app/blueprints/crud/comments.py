from flask_jwt_extended import jwt_required

from zou.app.blueprints.crud.base import BaseModelResource, BaseModelsResource
from zou.app.exceptions import WrongParameterException
from zou.app.models.comment import Comment
from zou.app.services import (
    attachment_files_service,
    comments_service,
    deletion_service,
    news_service,
    notifications_service,
    permissions_service,
    persons_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils import events, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi/comments.yml")


class CommentsResource(BaseModelsResource):
    def __init__(self):
        BaseModelsResource.__init__(self, Comment)

    def get_relations_eager_load(self):
        return [
            Comment.previews,
            Comment.mentions,
            Comment.department_mentions,
            Comment.acknowledgements,
            Comment.attachment_files,
        ]

    @jwt_required()
    @swag_from(SPECS["CommentsResource_get"])
    def get(self):
        """
        Get comments
        """
        return super().get()

    @jwt_required()
    @swag_from(SPECS["CommentsResource_post"])
    def post(self):
        """
        Create comment
        """
        return super().post()

    def emit_create_event(self, instance_dict):
        # The generic event gives only the comment. The task panels of Kitsu
        # load the comment again from its task. A client ignores the events
        # that it cannot read.
        return events.emit(
            "comment:new",
            {
                "comment_id": instance_dict["id"],
                "task_id": instance_dict["object_id"],
                "person_id": instance_dict["person_id"],
                "for_client": instance_dict["for_client"],
                "is_draft": instance_dict["is_draft"],
            },
            project_id=instance_dict.get("project_id", None),
        )


class CommentResource(BaseModelResource):
    def __init__(self):
        BaseModelResource.__init__(self, Comment)
        # The update check reads the task from the stored comment.
        self.protected_fields += [
            "mentions",
            "department_mentions",
            "object_id",
        ]

    @jwt_required()
    @swag_from(SPECS["CommentResource_get"])
    def get(self, instance_id):
        """
        Get comment
        """
        return super().get(instance_id)

    @jwt_required()
    @swag_from(SPECS["CommentResource_put"])
    def put(self, instance_id):
        """
        Update comment
        """
        return super().put(instance_id)

    def get_serialized_instance(self, instance_id, relations=True):
        return comments_service.get_comment(instance_id, relations=relations)

    def clean_get_result(self, result):
        is_client = permissions.has_client_permissions()
        # Embed the author. Thus the client shows guest commenters with a name
        # and an avatar.
        if result.get("person_id"):
            result["person"] = persons_service.get_short_person(
                result["person_id"]
            )
        comments_service.embed_reply_authors([result])
        if (
            "attachment_files" in result
            and len(result["attachment_files"]) > 0
        ):
            result["attachment_files"] = (
                attachment_files_service.get_attachment_files_by_ids(
                    result["attachment_files"]
                )
            )

        with_previews = self.get_bool_parameter("with_previews", "false")
        if (
            with_previews
            and "previews" in result
            and isinstance(result["previews"], list)
        ):
            previews = result["previews"]
            if len(previews) > 0 and isinstance(previews[0], str):
                preview_map = comments_service.build_preview_map_for_comments(
                    [result["id"]], is_client
                )
                result["previews"] = preview_map.get(result["id"], [])

        return result

    def pre_update(self, instance_dict, data):
        self.task_status_change = False
        self.publishing = (
            instance_dict.get("is_draft", False)
            and data.get("is_draft", None) is False
        )
        if data.get("is_draft", False) and not instance_dict.get(
            "is_draft", False
        ):
            raise WrongParameterException(
                "A comment cannot go back to draft once published."
            )
        if (
            instance_dict.get("is_draft", False)
            and data.get("task_status_id", None) is not None
            and data["task_status_id"] != instance_dict["task_status_id"]
        ):
            raise WrongParameterException(
                "A draft comment cannot change the task status."
            )
        new_task_status_id = data.get("task_status_id", None)
        if new_task_status_id is not None and instance_dict[
            "task_status_id"
        ] != data.get("task_status_id", None):
            self.task_status_change = True
            self.previous_task_status_id = instance_dict["task_status_id"]
        # Compare by value: the edit form of Kitsu always sends the text again.
        self.text_changed = (
            data.get("text", instance_dict["text"]) != instance_dict["text"]
        )
        if self.text_changed:
            # Get the mentions of the text before the edit, the same way as the
            # mentions of the new text. The stored mentions follow the team at
            # each update.
            self.previous_mentions = comments_service.get_text_mentions(
                tasks_service.get_task(instance_dict["object_id"])[
                    "project_id"
                ],
                instance_dict["text"],
            )
        return data

    def post_update(self, instance_dict, data):
        comment = comments_service.reset_mentions(instance_dict)
        task_id = comment["object_id"]
        if self.task_status_change:
            # Do this before the task:update event of reset_task_data, because
            # the feeds load the news of the comment again on that event. The
            # news shows only the status of its comment.
            news_service.clear_comment_news_cache(
                comment["id"], tasks_service.get_task(task_id)["project_id"]
            )
            task = tasks_service.reset_task_data(task_id)
            events.emit(
                "task:status-changed",
                {
                    "task_id": task_id,
                    "new_task_status_id": comment["task_status_id"],
                    "previous_task_status_id": self.previous_task_status_id,
                    "person_id": comment["person_id"],
                },
                project_id=task["project_id"],
            )

        comments_service.clear_comment_cache(comment["id"])
        if (
            self.text_changed
            and not self.publishing
            and not comment.get("is_draft", False)
        ):
            notifications_service.reset_notifications_for_mentions(
                comment,
                persons_service.get_current_user()["id"],
                self.previous_mentions,
            )
        if self.publishing:
            # A draft notifies nobody: its release is the post moment, so
            # publishing runs the notifications and the news a comment of
            # the task gets on creation.
            task = tasks_service.get_task(task_id, relations=True)
            comments_service.repost_comment_to_hashtag_tasks(comment)
            comments_service.notify_comment_posted(task, comment, False)
            # The draft was no activity of the task: it becomes the last
            # comment now, unless a newer one already does.
            if (
                task["last_comment_date"] is None
                or task["last_comment_date"] <= comment["created_at"]
            ):
                tasks_service.update_task(
                    task["id"], {"last_comment_date": comment["created_at"]}
                )
        return comment

    def emit_update_event(self, instance_dict):
        # The generic event gives only the comment, with no production. Kitsu
        # finds the comment through its task. A client ignores the events that
        # it cannot read.
        task = tasks_service.get_task(instance_dict["object_id"])
        return events.emit(
            "comment:update",
            {
                "comment_id": instance_dict["id"],
                "task_id": instance_dict["object_id"],
                "person_id": instance_dict["person_id"],
                "for_client": instance_dict["for_client"],
                "is_draft": instance_dict["is_draft"],
            },
            project_id=task["project_id"],
        )

    def check_read_permissions(self, instance):
        return permissions_service.check_comment_access(
            instance["id"], comment=instance
        )

    def check_update_permissions(self, instance, data):
        if permissions.has_admin_permissions():
            return True
        else:
            task = tasks_service.get_task(
                instance["object_id"], relations=True
            )
            task_type = task_types_service.get_task_type(task["task_type_id"])
            current_user = persons_service.get_current_user(relations=True)
            if not permissions_service.check_belong_to_project(
                task["project_id"]
            ):
                raise permissions.PermissionDenied

            if permissions.has_manager_permissions():
                return True

            # The update returns the full comment and records its editor. Thus,
            # if the user cannot read a comment, the user cannot edit it.
            permissions_service.check_comment_access(
                instance["id"], comment=instance
            )

            change_pinned = (
                "pinned" in data.keys()
                and data["pinned"] != instance["pinned"]
            )
            change_checklist = (
                "checklist" in data.keys()
                and data["checklist"] != instance["checklist"]
            )
            change_for_client = "for_client" in data.keys() and data[
                "for_client"
            ] != instance.get("for_client", False)
            change_is_draft = "is_draft" in data.keys() and data[
                "is_draft"
            ] != instance.get("is_draft", False)
            if change_for_client or change_is_draft:
                # Only managers (see above) can change for_client and
                # is_draft.
                raise permissions.PermissionDenied
            is_supervisor = permissions.has_supervisor_permissions()
            is_supervisor_in_department = (
                current_user["departments"] == []
                or task_type["department_id"] in current_user["departments"]
            )
            is_assigned = current_user["id"] in task["assignees"]
            comment_from_current_user = (
                current_user["id"] == instance["person_id"]
            )

            if change_pinned and (
                not is_supervisor or not is_supervisor_in_department
            ):
                raise permissions.PermissionDenied

            if change_checklist and (
                not comment_from_current_user
                and (
                    (
                        is_supervisor
                        and not (is_supervisor_in_department or is_assigned)
                    )
                    or (not is_supervisor and not is_assigned)
                )
            ):
                raise permissions.PermissionDenied

            if (
                not comment_from_current_user
                and len(set(data.keys()) - set(["pinned", "checklist"])) > 0
            ):
                raise permissions.PermissionDenied

            if (
                "person_id" in data.keys()
                and data["person_id"] != current_user["id"]
            ):
                raise permissions.PermissionDenied

            if (
                "object_id" in data.keys()
                and data["object_id"] != instance["object_id"]
            ):
                raise permissions.PermissionDenied

            if "task_status_id" in data.keys():
                if (
                    str(data["task_status_id"]).lower()
                    != str(instance["task_status_id"]).lower()
                ):
                    # To write in a task and to control a task are different
                    # rights. A mentioned person can write a comment. But to
                    # change the status through a comment update, the user must
                    # have full action access to the task.
                    permissions_service.check_task_action_access(
                        instance["object_id"]
                    )
                project_id = tasks_service.get_task(instance["object_id"])[
                    "project_id"
                ]
                permissions_service.resolve_project_role(project_id)
                permissions_service.check_task_status_access(
                    data["task_status_id"], project_id
                )

            return True

    def pre_delete(self, comment):
        task = tasks_service.get_task(comment["object_id"])
        self.previous_task_status_id = task["task_status_id"]
        return comment

    def post_delete(self, comment):
        task = tasks_service.get_task(comment["object_id"])
        self.new_task_status_id = task["task_status_id"]
        if self.previous_task_status_id != self.new_task_status_id:
            events.emit(
                "task:status-changed",
                {
                    "task_id": task["id"],
                    "new_task_status_id": self.new_task_status_id,
                    "previous_task_status_id": self.previous_task_status_id,
                    "person_id": comment["person_id"],
                },
                project_id=task["project_id"],
            )
        return comment

    def update_data(self, data, instance_id):
        data = super().update_data(data, instance_id)
        data["editor_id"] = persons_service.get_current_user_raw().id
        return data

    @jwt_required()
    @swag_from(SPECS["CommentResource_delete"])
    def delete(self, instance_id):
        """
        Delete comment
        """
        comment = comments_service.get_comment(instance_id)
        task = tasks_service.get_task(comment["object_id"])
        permissions_service.resolve_project_role(task["project_id"])
        is_author = (
            comment["person_id"] == persons_service.get_current_user()["id"]
        )
        if permissions.has_manager_permissions() and not is_author:
            permissions_service.check_project_access(task["project_id"])
        else:
            permissions_service.check_person_access(comment["person_id"])
        self.pre_delete(comment)
        deletion_service.remove_comment(comment["id"])
        tasks_service.reset_task_data(comment["object_id"])
        comments_service.clear_comment_cache(comment["id"])
        self.post_delete(comment)
        return "", 204
