from tests.base import ApiDBTestCase
from zou.app import db
from zou.app.models.attachment_file import AttachmentFile
from zou.app.models.comment import Comment
from zou.app.models.event import ApiEvent
from zou.app.services import (
    news_service,
    persons_service,
    projects_service,
    tasks_service,
)
from zou.app.utils import fields


class CommentTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_assigned_task()
        self.comments = []
        self.comments.append(self.generate_fixture_comment())
        self.comments.append(self.generate_fixture_comment())
        self.comments.append(self.generate_fixture_comment())

    def test_get_comments(self):
        comments = self.get("data/comments")
        self.assertEqual(len(comments), 3)

    def test_get_comment(self):
        comment = self.get_first("data/comments?relations=true")
        comment_again = self.get(f"data/comments/{comment['id']}")
        # The single-comment endpoint embeds the author so guest commenters
        # render with a name and avatar; the list endpoint does not.
        person = comment_again.pop("person")
        self.assertEqual(person["id"], comment["person_id"])
        self.assertEqual(comment, comment_again)
        self.get_404(f"data/comments/{fields.gen_uuid()}/")

    def test_create_comment(self):
        data = {
            "object_type": "shot",
            "object_id": self.task.id,
            "person_id": self.person.id,
            "text": "New comment",
        }
        self.comment = self.post("data/comments", data)
        self.assertIsNotNone(self.comment["id"])
        self.assertEqual(self.comment["checklist"], [])

        comments = self.get("data/comments")
        self.assertEqual(len(comments), 4)

    def test_update_comment(self):
        comment = self.get_first("data/comments")
        data = {"text": "Edited comment"}
        self.put(f"data/comments/{comment['id']}", data)
        comment_again = self.get(f"data/comments/{comment['id']}")
        self.assertEqual(data["text"], comment_again["text"])
        comment_id = fields.gen_uuid()
        self.put_404(f"data/comments/{comment_id}", data)

    def test_object_id_is_protected(self):
        comment = self.comments[0]
        path = f"data/comments/{comment['id']}"
        self.put(path, {"object_id": fields.gen_uuid(), "text": "Moved"})
        comment_again = self.get(path)
        self.assertEqual(comment_again["object_id"], comment["object_id"])
        self.assertEqual(comment_again["text"], "Moved")

    def test_an_update_leaves_the_linked_records_alone(self):
        owner, other = self.comments[0], self.comments[1]
        attachment = AttachmentFile.create(
            name="notes.txt", extension="txt", size=1, comment_id=owner["id"]
        )
        path = f"data/comments/{other['id']}"
        self.put(
            path,
            {
                "text": "Edited",
                "attachment_files": [str(attachment.id)],
                "acknowledgements": [str(self.person.id)],
                "replies": [{"person_id": str(self.person.id), "text": "Ok"}],
            },
        )
        comment = self.get(path)
        self.assertEqual(comment["text"], "Edited")
        self.assertEqual(comment["attachment_files"], [])
        self.assertEqual(comment["acknowledgements"], [])
        self.assertEqual(comment["replies"], [])
        self.assertEqual(
            str(AttachmentFile.get(attachment.id).comment_id), owner["id"]
        )

    def test_a_status_edit_reaches_the_memoized_news(self):
        """
        The feeds reload a news on the task:update of a status edit, through
        the memoized single-news route.
        """
        comment = self.comments[0]
        news = news_service.create_news_for_task_and_comment(
            self.task.serialize(), comment
        )
        project_id = str(self.task.project_id)
        news_service.get_news(project_id, news["id"])
        self.generate_fixture_task_status_wip()

        self.put(
            f"data/comments/{comment['id']}",
            {"task_status_id": str(self.task_status_wip.id)},
        )

        single_news = news_service.get_news(project_id, news["id"])["data"][0]
        self.assertEqual(
            single_news["task_status_id"], str(self.task_status_wip.id)
        )

    def test_update_comment_with_a_null_checklist(self):
        comment_id = self.comments[0]["id"]
        self.put(f"data/comments/{comment_id}", {"checklist": None})
        self.assertEqual(Comment.get(comment_id).checklist, [])

    def test_one_event_per_update_names_the_task_author_and_client_flag(self):
        # A client may read only some comments: from the author and the
        # client flag, Kitsu skips reloading the others. It reloads a
        # comment on each event, so an edit sends one.
        comment_id = self.comments[0]["id"]
        updates = self.capture_events("comment:update")

        self.put(f"data/comments/{comment_id}", {"for_client": True})
        self.put(f"data/comments/{comment_id}", {"for_client": False})

        event_ids = [update.pop("id") for update in updates]
        edit = {
            "comment_id": comment_id,
            "task_id": str(self.task.id),
            "person_id": str(self.person.id),
            "project_id": str(self.project.id),
        }
        self.assertEqual(
            updates,
            [
                {**edit, "for_client": True, "is_draft": False},
                {**edit, "for_client": False, "is_draft": False},
            ],
        )
        # The event log files each one under the production of the task.
        stored = ApiEvent.query.filter_by(name="comment:update").all()
        self.assertEqual(
            sorted((str(event.id), str(event.project_id)) for event in stored),
            sorted((event_id, str(self.project.id)) for event_id in event_ids),
        )

    def test_a_creation_names_the_task_the_author_and_the_client_flag(self):
        # The generic creation announced the comment only: Kitsu could not
        # reload it from its task, nor skip it for a client.
        added = self.capture_events("comment:new")

        comment = self.post(
            "data/comments",
            {
                "object_type": "Task",
                "object_id": str(self.task.id),
                "person_id": str(self.person.id),
                "text": "New comment",
                "for_client": True,
            },
        )

        self.assertEqual(
            [
                (
                    event["comment_id"],
                    event["task_id"],
                    event["person_id"],
                    event["for_client"],
                )
                for event in added
            ],
            [(comment["id"], str(self.task.id), str(self.person.id), True)],
        )

    def log_in_team_artist(self):
        # A team member who wrote none of the comments.
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project.id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()

    def test_unassigned_artist_cannot_change_a_checklist(self):
        checklist = [{"text": "Fix the hands", "checked": False}]
        comment_id = self.comments[0]["id"]
        Comment.get(comment_id).update({"checklist": checklist})
        self.log_in_team_artist()
        # Sent unchanged, the checklist goes through: the refusals below
        # come from the checklist rule, not from the project check.
        self.put(f"data/comments/{comment_id}", {"checklist": checklist})
        for change in (
            [{"text": "Fix the hands", "checked": True}],
            [],
        ):
            self.put(f"data/comments/{comment_id}", {"checklist": change}, 403)
        self.assertEqual(Comment.get(comment_id).checklist, checklist)

    def log_in_team_client(self):
        self.generate_fixture_user_client()
        projects_service.add_team_member(
            self.project.id, self.user_client["id"]
        )
        self.log_in_client()

    def test_client_cannot_change_a_checklist(self):
        comment_id = self.comments[0]["id"]
        # A comment the client reads, so the refusal below comes from the
        # checklist rule.
        Comment.get(comment_id).update({"for_client": True})
        self.log_in_team_client()
        self.put(f"data/comments/{comment_id}", {"checklist": []})
        self.put(
            f"data/comments/{comment_id}",
            {"checklist": [{"text": "Looks good", "checked": True}]},
            403,
        )

    def test_client_cannot_update_a_comment_it_cannot_read(self):
        comment_id = self.comments[0]["id"]
        self.log_in_team_client()
        # Even an empty change answered with the internal comment, and made
        # the client its editor.
        self.put(f"data/comments/{comment_id}", {}, 403)
        self.assertIsNone(Comment.get(comment_id).editor_id)

    def test_update_null_checklist_as_unassigned_artist(self):
        comment_id = self.comments[0]["id"]
        self.log_in_team_artist()
        self.put(f"data/comments/{comment_id}", {"checklist": []})
        # Older rows hold a null checklist, which the model no longer
        # writes.
        Comment.query.filter_by(id=comment_id).update({"checklist": None})
        db.session.commit()
        self.put(f"data/comments/{comment_id}", {"checklist": []}, 403)

    def test_assigned_artist_can_tick_a_checklist(self):
        comment_id = self.comments[0]["id"]
        Comment.get(comment_id).update(
            {"checklist": [{"text": "Fix the hands", "checked": False}]}
        )
        self.generate_fixture_user_cg_artist()
        tasks_service.assign_task(str(self.task.id), self.user_cg_artist["id"])
        self.log_in_team_artist()
        ticked = [{"text": "Fix the hands", "checked": True}]
        self.put(f"data/comments/{comment_id}", {"checklist": ticked})
        self.assertEqual(Comment.get(comment_id).checklist, ticked)

    def log_in_team_supervisor(self, department=None):
        supervisor = self.generate_fixture_user_supervisor()
        projects_service.add_team_member(self.project.id, supervisor["id"])
        if department is not None:
            persons_service.add_to_department(
                str(department.id), supervisor["id"]
            )
        self.log_in_supervisor()
        return supervisor

    def test_supervisor_of_the_task_department_pins_and_ticks(self):
        # The task type of the fixture task belongs to Modeling.
        path = f"data/comments/{self.comments[0]['id']}"
        self.log_in_team_supervisor(self.department)
        self.put(path, {"pinned": True})
        ticked = [{"text": "Fix the hands", "checked": True}]
        self.put(path, {"checklist": ticked})
        self.put(path, {"pinned": True, "text": "Rewritten"}, 403)
        self.put(path, {"for_client": True}, 403)
        comment = Comment.get(self.comments[0]["id"])
        self.assertTrue(comment.pinned)
        self.assertEqual(comment.checklist, ticked)
        self.assertEqual(comment.text, "first comment")
        self.assertFalse(comment.for_client)

    def test_supervisor_of_no_department_pins_a_comment(self):
        path = f"data/comments/{self.comments[0]['id']}"
        self.log_in_team_supervisor()
        self.put(path, {"pinned": True})
        self.assertTrue(Comment.get(self.comments[0]["id"]).pinned)

    def test_supervisor_of_another_department_neither_pins_nor_ticks(self):
        path = f"data/comments/{self.comments[0]['id']}"
        self.log_in_team_supervisor(self.department_animation)
        self.put(path, {"pinned": True}, 403)
        self.put(path, {"checklist": [{"text": "Fix", "checked": True}]}, 403)
        comment = Comment.get(self.comments[0]["id"])
        self.assertFalse(comment.pinned)
        self.assertEqual(comment.checklist, [])

    def test_assigned_supervisor_of_another_department_only_ticks(self):
        path = f"data/comments/{self.comments[0]['id']}"
        supervisor = self.generate_fixture_user_supervisor()
        tasks_service.assign_task(str(self.task.id), supervisor["id"])
        self.log_in_team_supervisor(self.department_animation)
        ticked = [{"text": "Fix the hands", "checked": True}]
        self.put(path, {"checklist": ticked})
        self.put(path, {"pinned": True}, 403)
        self.assertEqual(Comment.get(self.comments[0]["id"]).checklist, ticked)

    def test_assigned_artist_cannot_pin_a_comment(self):
        path = f"data/comments/{self.comments[0]['id']}"
        self.generate_fixture_user_cg_artist()
        tasks_service.assign_task(str(self.task.id), self.user_cg_artist["id"])
        self.log_in_team_artist()
        self.put(path, {"pinned": True}, 403)
        self.assertFalse(Comment.get(self.comments[0]["id"]).pinned)

    def test_author_edits_the_text_but_not_the_status_without_task_access(
        self,
    ):
        own_comment = self.generate_fixture_comment(
            person=self.generate_fixture_user_cg_artist()
        )
        self.generate_fixture_task_status_wip()
        path = f"data/comments/{own_comment['id']}"
        self.log_in_team_artist()
        self.put(path, {"text": "Rewritten"})
        # The artist is not assigned to the task: no task action access.
        self.put(path, {"task_status_id": str(self.task_status_wip.id)}, 403)
        comment = Comment.get(own_comment["id"])
        self.assertEqual(comment.text, "Rewritten")
        self.assertEqual(str(comment.task_status_id), str(self.task_status.id))

    def test_manager_of_the_team_edits_any_field(self):
        path = f"data/comments/{self.comments[0]['id']}"
        manager = self.generate_fixture_user_manager()
        projects_service.add_team_member(self.project.id, manager["id"])
        self.log_in_manager()
        self.put(path, {"for_client": True, "pinned": True, "text": "Ok"})
        comment = Comment.get(self.comments[0]["id"])
        self.assertTrue(comment.for_client)
        self.assertTrue(comment.pinned)
        self.assertEqual(comment.text, "Ok")

    def test_delete_comment(self):
        comments = self.get("data/comments")
        self.assertEqual(len(comments), 3)
        comment = comments[0]
        self.delete(f"data/comments/{comment['id']}")
        comments = self.get("data/comments")
        self.assertEqual(len(comments), 2)
        self.delete_404(f"data/comments/{fields.gen_uuid()}")

    def test_delete_own_comment_as_manager_out_of_the_team(self):
        manager = self.generate_fixture_user_manager()
        own_comment = self.generate_fixture_comment(person=manager)
        self.log_in_manager()
        self.delete(f"data/comments/{self.comments[0]['id']}", 403)
        self.delete(f"data/comments/{own_comment['id']}")

    def test_author_cannot_give_a_comment_to_another_person(self):
        own_comment = self.generate_fixture_comment(
            person=self.generate_fixture_user_cg_artist()
        )
        self.log_in_team_artist()
        path = f"data/comments/{own_comment['id']}"
        self.put(path, {"person_id": str(self.person.id)}, 403)
        self.assertEqual(
            str(Comment.get(own_comment["id"]).person_id),
            self.user_cg_artist["id"],
        )

    def test_author_cannot_share_a_comment_with_the_client(self):
        own_comment = self.generate_fixture_comment(
            person=self.generate_fixture_user_cg_artist()
        )
        self.log_in_team_artist()
        self.put(
            f"data/comments/{own_comment['id']}", {"for_client": True}, 403
        )
        self.assertFalse(Comment.get(own_comment["id"]).for_client)

    def test_artist_cannot_edit_the_text_of_another_author(self):
        comment_id = self.comments[0]["id"]
        self.log_in_team_artist()
        self.put(f"data/comments/{comment_id}", {"text": "Rewritten"}, 403)
        self.assertEqual(Comment.get(comment_id).text, "first comment")

    def test_manager_out_of_the_team_cannot_edit_a_comment(self):
        comment_id = self.comments[0]["id"]
        self.generate_fixture_user_manager()
        self.log_in_manager()
        self.put(f"data/comments/{comment_id}", {"text": "Rewritten"}, 403)
        self.assertEqual(Comment.get(comment_id).text, "first comment")

    def test_artist_cannot_delete_the_comment_of_another_author(self):
        comment_id = self.comments[0]["id"]
        self.log_in_team_artist()
        self.delete(f"data/comments/{comment_id}", 403)
        self.assertIsNotNone(Comment.get(comment_id))
