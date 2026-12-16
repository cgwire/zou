import json
import os

from tests.blueprints.comments.base import (
    ClientCommentTestCase,
    CommentTestCase,
)
from zou.app.models.attachment_file import AttachmentFile
from zou.app.models.comment import Comment
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import Project, ProjectTaskStatusLink
from zou.app.models.task import Task
from zou.app.models.task_status import TaskStatus
from zou.app.services import (
    comments_service,
    projects_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils import fields


class CommentRoutesTestCase(CommentTestCase):
    """
    Posting a comment, in batch or one at a time, and the author each
    read embeds.
    """

    def test_comment_task(self):
        result = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "A new comment",
            },
        )
        self.assertEqual(result["text"], "A new comment")
        self.assertEqual(result["task_status_id"], str(self.task_status.id))
        comments = comments_service.get_comments(str(self.task.id))
        texts = [c["text"] for c in comments]
        self.assertIn("A new comment", texts)

    def test_comment_task_empty_text(self):
        result = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {"task_status_id": str(self.task_status.id)},
        )
        self.assertIsNotNone(result["id"])

    def test_comment_task_null_links_and_checklist(self):
        result = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "No links here",
                "links": None,
                "checklist": None,
            },
        )
        self.assertIsNotNone(result["id"])
        self.assertEqual(result["links"], [])
        self.assertEqual(result["checklist"], [])

    def test_comment_task_keeps_the_open_keys_of_a_checklist_item(self):
        item = {"text": "Fix", "checked": False, "frame": 3, "revision": 1}
        result = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "checklist": [item],
                "links": ["https://example.com"],
            },
        )
        self.assertEqual(result["checklist"], [item])
        self.assertEqual(result["links"], ["https://example.com"])

    def test_comment_task_refuses_a_checklist_or_links_of_a_bad_shape(self):
        for field, value in (("checklist", ["Fix"]), ("links", [5])):
            with self.subTest(field=field):
                self.post(
                    f"/actions/tasks/{self.task.id}/comment",
                    {"task_status_id": str(self.task_status.id), field: value},
                    400,
                )

    def an_artist_of_the_team(self):
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(self.project.id, artist["id"])
        tasks_service.assign_task(str(self.task.id), artist["id"])
        self.log_in_cg_artist()
        return artist

    def a_status_closed_to_artists(self):
        status = self.generate_fixture_task_status_wip()
        status.update({"is_artist_allowed": False})
        task_types_service.clear_task_status_cache(str(status.id))
        return str(status.id)

    def test_comment_many_refuses_a_malformed_body(self):
        path = f"/actions/projects/{self.project.id}/tasks/comment-many"
        self.post(path, {"object_id": str(self.task.id)}, 400)
        self.post(
            path,
            [
                {
                    "object_id": "not-a-uuid",
                    "task_status_id": str(self.task_status.id),
                    "comment": "note",
                }
            ],
            400,
        )

    def test_batch_comment_tasks_refuses_a_status_closed_to_artists(self):
        """
        is_artist_allowed is read off the role the caller holds on the
        production, which only the access check resolves. On this route the
        status check used to run before that check, so the first comment of
        the batch was measured against the global role and went through.
        """
        closed = self.a_status_closed_to_artists()
        self.an_artist_of_the_team()

        self.post(
            "/actions/tasks/batch-comment",
            {
                "comments": [
                    {
                        "task_id": str(self.task.id),
                        "task_status_id": closed,
                        "text": "refused",
                    }
                ]
            },
            403,
        )
        texts = [
            c["text"] for c in comments_service.get_comments(self.task.id)
        ]
        self.assertNotIn("refused", texts)

    def test_batch_comment_task_refuses_a_status_closed_to_artists(self):
        """
        The single task route resolves the production before the loop, so
        it always applied the restriction. Kept next to its twin: the two
        serve the same data and must keep the same policy.
        """
        closed = self.a_status_closed_to_artists()
        self.an_artist_of_the_team()

        self.post(
            f"/actions/tasks/{self.task.id}/batch-comment",
            {"comments": [{"task_status_id": closed, "text": "refused"}]},
            403,
        )
        texts = [
            c["text"] for c in comments_service.get_comments(self.task.id)
        ]
        self.assertNotIn("refused", texts)

    def test_a_client_cannot_add_previews_to_a_batch(self):
        projects_service.add_team_member(
            self.project.id, self.user_client["id"]
        )
        self.task_status.update({"is_client_allowed": True})
        task_types_service.clear_task_status_cache(str(self.task_status.id))
        self.log_in_client()
        comment = {
            "task_id": str(self.task.id),
            "task_status_id": str(self.task_status.id),
            "text": "From the client",
        }
        fixture = self.get_fixture_file_path("thumbnails/th01.png")
        for path in [
            "/actions/tasks/batch-comment",
            f"/actions/tasks/{self.task.id}/batch-comment",
        ]:
            for kind, code in [("preview", 403), ("attachment", 201)]:
                with open(fixture, "rb") as image:
                    response = self.app.post(
                        path,
                        data={
                            "comments": json.dumps([comment]),
                            f"{kind}_file-0": (image, "th01.png"),
                        },
                        headers=self.base_headers,
                    )
                self.assertEqual(response.status_code, code, (path, kind))
        self.assertEqual(PreviewFile.query.count(), 0)

    def test_comment_many_tasks(self):
        result = self.post(
            f"/actions/projects/{self.project.id}/tasks/comment-many",
            [
                {
                    "object_id": str(self.task.id),
                    "task_status_id": str(self.task_status.id),
                    "comment": "Batch comment",
                }
            ],
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["text"], "Batch comment")
        comments = comments_service.get_comments(str(self.task.id))
        texts = [c["text"] for c in comments]
        self.assertIn("Batch comment", texts)

    def test_comment_many_refuses_a_task_of_another_project(self):
        # Managing the production of the URL gave no right on the task of
        # another production the body names.
        other_project = self.generate_fixture_project_standard()
        manager = self.generate_fixture_user_manager()
        projects_service.add_team_member(other_project.id, manager["id"])
        self.log_in_manager()
        self.post(
            f"/actions/projects/{other_project.id}/tasks/comment-many",
            [self._batch_entry(self.task, "refused")],
            400,
        )
        self.assertNotIn("refused", self._texts(self.task))

    def test_comment_many_refuses_an_assignee_out_of_the_team(self):
        artist = self.generate_fixture_user_cg_artist()
        tasks_service.assign_task(str(self.task.id), artist["id"])
        self.log_in_cg_artist()
        self.post(
            f"/actions/projects/{self.project.id}/tasks/comment-many",
            [self._batch_entry(self.task, "refused")],
            403,
        )
        self.assertNotIn("refused", self._texts(self.task))

    def _batch_entry(self, task, text):
        return {
            "object_id": str(task.id),
            "task_status_id": str(self.task_status.id),
            "comment": text,
        }

    def _comment_many(self, entries):
        return self.post(
            f"/actions/projects/{self.project.id}/tasks/comment-many",
            entries,
        )

    def _texts(self, task):
        return [c["text"] for c in comments_service.get_comments(task.id)]

    def test_comment_many_leaves_its_own_tasks_to_their_comment(self):
        # The hashtag of the first comment names the second task, which
        # already gets the same text from the batch.
        modeling_task = self.make_sibling_task()

        self._comment_many(
            [
                self._batch_entry(task, "Ready #modeling")
                for task in [self.task, modeling_task]
            ]
        )

        self.assertEqual(self._texts(modeling_task), ["Ready #modeling"])

    def test_comment_many_reposts_a_text_its_task_does_not_get(self):
        modeling_task = self.make_sibling_task()

        self._comment_many(
            [
                self._batch_entry(self.task, "Camera too low #modeling"),
                self._batch_entry(modeling_task, "Arm pops at frame 12"),
            ]
        )

        self.assertCountEqual(
            self._texts(modeling_task),
            [
                "Arm pops at frame 12",
                "Camera too low #modeling\n\n____\nFrom Shaders task",
            ],
        )

    def test_comment_many_reposts_on_the_task_of_a_skipped_entry(self):
        modeling_task = self.make_sibling_task()

        self._comment_many(
            [
                self._batch_entry(self.task, "Ready #modeling"),
                # Without a status, the route skips this entry.
                {
                    "object_id": str(modeling_task.id),
                    "comment": "Ready #modeling",
                },
            ]
        )

        self.assertEqual(
            self._texts(modeling_task),
            ["Ready #modeling\n\n____\nFrom Shaders task"],
        )

    def test_comment_many_reposts_once_on_a_task_outside_the_batch(self):
        modeling_task = self.make_sibling_task()
        concept_task = Task.create(
            name="Concept task",
            project_id=self.project.id,
            task_type_id=self.task_type_concept.id,
            task_status_id=self.task_status.id,
            entity_id=self.asset.id,
            assigner_id=self.assigner.id,
        )

        self._comment_many(
            [
                self._batch_entry(task, "Ready #all")
                for task in [self.task, modeling_task]
            ]
        )

        self.assertEqual(
            len(comments_service.get_comments(concept_task.id)), 1
        )
        self.assertEqual(
            len(comments_service.get_comments(modeling_task.id)), 1
        )
        # The first comment of the fixture, then the one of the batch.
        self.assertEqual(len(comments_service.get_comments(self.task.id)), 2)

    def test_a_batch_with_previews_posts_each_text_once(self):
        tasks = [self.task, self.make_sibling_task()]
        self.post(
            "/actions/tasks/batch-comment",
            {
                "comments": [
                    {
                        "task_id": str(task.id),
                        "task_status_id": str(self.task_status.id),
                        "text": "Ready #all",
                    }
                    for task in tasks
                ]
            },
        )
        # The first task also has the comment of the fixture.
        self.assertEqual(
            [len(comments_service.get_comments(task.id)) for task in tasks],
            [2, 1],
        )

    def test_get_comment_embeds_author(self):
        comment = self.get(f"/data/comments/{self.comment['id']}")
        self.assertEqual(comment["person"]["id"], comment["person_id"])
        self.assertEqual(comment["person"]["full_name"], "John Did")
        self.assertEqual(comment["person"]["role"], "admin")
        self.assertIn("has_avatar", comment["person"])

    def test_get_comment_embeds_reply_author(self):
        comments_service.reply_comment(
            self.comment["id"], "My reply", person_id=str(self.user["id"])
        )
        comment = self.get(f"/data/comments/{self.comment['id']}")
        reply = comment["replies"][0]
        self.assertEqual(reply["person"]["id"], reply["person_id"])
        self.assertEqual(reply["person"]["full_name"], "John Did")

    def test_an_artist_does_not_read_the_reply_of_a_client(self):
        projects_service.add_team_member(
            self.project.id, self.user_client["id"]
        )
        comment_id = self.comment["id"]
        Comment.get(comment_id).update({"for_client": True})
        comments_service.clear_comment_cache(comment_id)
        reply_path = f"/data/tasks/{self.task.id}/comments/{comment_id}/reply"
        self.post(reply_path, {"text": "From the studio"}, 200)
        self.log_in_client()
        self.upload_file(
            reply_path,
            self.get_fixture_file_path("thumbnails/th01.png"),
            code=200,
            extra_fields={"text": "From the client"},
        )

        def read_replies():
            listed = self.get(f"/data/tasks/{self.task.id}/comments")
            comments = [
                next(c for c in listed if c["id"] == comment_id),
                self.get(f"/data/comments/{comment_id}"),
                self.get(f"/data/tasks/{self.task.id}/comments/{comment_id}"),
            ]
            self.assertEqual(
                [len(c["attachment_files"]) for c in comments[:2]],
                [len(comments[0]["replies"]) - 1] * 2,
            )
            return [
                [reply["text"] for reply in comment["replies"]]
                for comment in comments
            ]

        both = ["From the studio", "From the client"]
        self.assertEqual(read_replies(), [both] * 3)
        self.log_in_admin()
        self.assertEqual(read_replies(), [both] * 3)
        self.an_artist_of_the_team()
        self.assertEqual(read_replies(), [["From the studio"]] * 3)

    def test_an_artist_reads_the_reply_of_a_deleted_person(self):
        comment = Comment.get(self.comment["id"])
        comment.update(
            {
                "replies": [
                    {
                        "id": str(fields.gen_uuid()),
                        "text": "From a former member",
                        "person_id": str(fields.gen_uuid()),
                    }
                ]
            }
        )
        comments_service.clear_comment_cache(self.comment["id"])
        self.an_artist_of_the_team()
        listed = self.get(f"/data/tasks/{self.task.id}/comments")
        self.assertEqual(len(listed[0]["replies"]), 1)

    def test_reply_comment(self):
        reply = self.post(
            f"/data/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/reply",
            {"text": "My reply"},
            200,
        )
        self.assertEqual(reply["person"]["id"], reply["person_id"])
        self.assertEqual(reply["person"]["full_name"], "John Did")
        comment = comments_service.get_comment(self.comment["id"])
        replies = comment.get("replies", [])
        reply_texts = [r["text"] for r in replies]
        self.assertIn("My reply", reply_texts)

    def test_delete_reply_comment(self):
        reply = comments_service.reply_comment(
            self.comment["id"],
            "Reply to delete",
            person_id=str(self.user["id"]),
        )
        reply_id = reply["id"]
        self.delete(
            f"/data/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/reply/{reply_id}",
            200,
        )
        comment = comments_service.get_comment(self.comment["id"])
        reply_ids = [r["id"] for r in comment.get("replies", [])]
        self.assertNotIn(reply_id, reply_ids)

    def test_artist_cannot_delete_the_reply_of_another(self):
        reply = comments_service.reply_comment(
            self.comment["id"], "Not yours", person_id=str(self.user["id"])
        )
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project.id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        self.delete(
            f"/data/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/reply/{reply['id']}",
            403,
        )
        comment = comments_service.get_comment(self.comment["id"])
        self.assertIn(reply["id"], [r["id"] for r in comment["replies"]])

    def test_ack_and_reply_deletion_take_the_comment_task(self):
        other_task = self.make_sibling_task()
        reply = comments_service.reply_comment(
            self.comment["id"], "Reply", person_id=str(self.user["id"])
        )
        wrong = f"/data/tasks/{other_task.id}/comments/{self.comment['id']}"
        self.post(f"{wrong}/ack", {}, 404)
        self.delete(f"{wrong}/reply/{reply['id']}", 404)

    def test_an_author_out_of_the_team_replies_no_more(self):
        self.generate_fixture_user_cg_artist()
        comment = comments_service.new_comment(
            self.task.id,
            self.task_status.id,
            self.user_cg_artist["id"],
            "mine",
        )
        path = f"/data/tasks/{self.task.id}/comments/{comment['id']}/reply"
        self.log_in_cg_artist()
        self.post(path, {"text": "Still here"}, 403)
        projects_service.add_team_member(
            self.project.id, self.user_cg_artist["id"]
        )
        self.post(path, {"text": "Still here"}, 200)


class ClientVisibleCommentTestCase(ClientCommentTestCase):
    """
    What a client is shown of a comment: its author, its editor and the
    authors of its replies, studio members included, while a comment not
    flagged for_client does not reach them at all.
    """

    def a_status_overridden_for_the_production(self, studio, production):
        """
        A status the studio sets to given client permission, overridden by
        the production link.
        """
        task_status = TaskStatus.create(
            name=f"Status {studio} {production}",
            short_name=f"s{studio:d}{production}",
            color="#000000",
            is_client_allowed=studio,
        )
        ProjectTaskStatusLink.create(
            project_id=self.project.id,
            task_status_id=task_status.id,
            is_client_allowed=production,
        )
        return str(task_status.id)

    def client_comments_with(self, task_status_id, code=201):
        return self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {"task_status_id": task_status_id, "comment": "Client note"},
            code,
        )

    def test_production_forbids_a_status_the_studio_allows(self):
        self.put_the_client_in_the_team()
        task_status_id = self.a_status_overridden_for_the_production(
            True, False
        )
        self.log_in_client()
        self.client_comments_with(task_status_id, 403)

    def test_production_allows_a_status_the_studio_forbids(self):
        self.put_the_client_in_the_team()
        task_status_id = self.a_status_overridden_for_the_production(
            False, True
        )
        self.log_in_client()
        self.client_comments_with(task_status_id)

    def test_no_override_falls_back_to_the_studio_value(self):
        self.put_the_client_in_the_team()
        forbidden = self.a_status_overridden_for_the_production(False, None)
        allowed = self.a_status_overridden_for_the_production(True, None)
        self.log_in_client()
        self.client_comments_with(forbidden, 403)
        self.client_comments_with(allowed)

    def test_comment_author_shown_to_client(self):
        """
        The single-comment endpoint embeds a studio author for a client too.
        """
        self.put_the_client_in_the_team()
        comment = self.comment_for_client()

        self.log_in_client()
        result = self.get(f"/data/comments/{comment['id']}")
        self.assertEqual(result["text"], "Visible to client")
        self.assertEqual(result["person"]["id"], str(self.user["id"]))

    def test_internal_comment_forbidden_for_client(self):
        """
        A client must not reach an internal studio comment (not for_client)
        on the single-comment endpoint. check_comment_access is the sole gate
        now that clean_get_result no longer blanks the text.
        """
        self.put_the_client_in_the_team()
        comment = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "Internal only",
            },
        )

        self.log_in_client()
        self.get(f"/data/comments/{comment['id']}", 403)

    def test_editor_shown_to_client(self):
        """
        The single-comment endpoint keeps a studio editor for a client.
        """
        self.put_the_client_in_the_team()
        comment = self.comment_for_client()
        comment_model = Comment.get(comment["id"])
        comment_model.editor_id = self.person.id
        comment_model.save()

        self.log_in_client()
        result = self.get(f"/data/comments/{comment['id']}")
        self.assertEqual(result["editor_id"], str(self.person.id))


class ClientThreadReplyTestCase(CommentTestCase):
    """
    Who answers in a thread the client sees: the client is shown the name
    and avatar of each replier, so only the production managers answer
    there for the studio, whoever wrote the comment. The clients keep
    their own rules.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_user_cg_artist()
        self.generate_fixture_user_manager()
        self.generate_fixture_user_supervisor()
        project_id = str(self.project.id)
        for person in (
            self.user_cg_artist,
            self.user_manager,
            self.user_supervisor,
        ):
            projects_service.add_team_member(project_id, person["id"])
        projects_service.add_team_member(project_id, self.user_client["id"])
        tasks_service.assign_task(str(self.task.id), self.user_cg_artist["id"])

    def new_comment(self, person_id, for_client=False):
        comment = comments_service.new_comment(
            self.task.id, self.task_status.id, person_id, "A note"
        )
        if for_client:
            Comment.get(comment["id"]).update({"for_client": True})
            comments_service.clear_comment_cache(comment["id"])
        return comment

    def reply(self, comment, code):
        return self.post(
            f"/data/tasks/{self.task.id}/comments/{comment['id']}/reply",
            {"text": "An answer"},
            code,
        )

    def test_artist_cannot_reply_to_a_client(self):
        comment = self.new_comment(self.user_client["id"])
        self.log_in_cg_artist()
        self.reply(comment, 403)

    def test_client_cannot_reply_to_an_internal_comment(self):
        comment = self.new_comment(self.user["id"])
        self.log_in_client()
        self.reply(comment, 403)

    def test_manager_replies_in_a_client_thread(self):
        self.log_in_manager()
        self.reply(self.new_comment(self.user["id"], for_client=True), 200)
        self.reply(self.new_comment(self.user_client["id"]), 200)

    def test_artist_cannot_reply_to_their_comment_for_the_client(self):
        internal = self.new_comment(self.user_cg_artist["id"])
        for_client = self.new_comment(
            self.user_cg_artist["id"], for_client=True
        )
        self.log_in_cg_artist()
        self.reply(internal, 200)
        self.reply(for_client, 403)

    def test_supervisor_cannot_reply_to_a_comment_for_the_client(self):
        internal = self.new_comment(self.user["id"])
        for_client = self.new_comment(self.user["id"], for_client=True)
        self.log_in_supervisor()
        self.reply(internal, 200)
        self.reply(for_client, 403)

    def test_demoted_manager_cannot_reply_in_their_client_thread(self):
        projects_service.update_team_member_role(
            str(self.project.id), self.user_manager["id"], "user"
        )
        comment = self.new_comment(self.user_manager["id"], for_client=True)
        self.log_in_manager()
        # The author goes through no access check, and still answers as
        # the role they hold on the production.
        self.reply(comment, 403)

    def test_client_replies_in_a_client_thread(self):
        self.log_in_client()
        self.reply(self.new_comment(self.user["id"], for_client=True), 200)
        self.reply(self.new_comment(self.user_client["id"]), 200)


class MoveCommentTestCase(CommentTestCase):
    """
    Moving a comment from one task to another. Both tasks must belong
    to the same entity and the caller must manage the production.
    """

    def test_move_comment_between_tasks(self):
        sibling = self.make_sibling_task()
        original_created_at = self.comment["created_at"]
        original_status_id = self.comment["task_status_id"]
        result = self.post(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/move",
            {"target_task_id": str(sibling.id)},
            200,
        )
        self.assertEqual(result["object_id"], str(sibling.id))
        self.assertEqual(result["created_at"], original_created_at)
        self.assertEqual(result["task_status_id"], original_status_id)

        source_comments = comments_service.get_comments(str(self.task.id))
        target_comments = comments_service.get_comments(str(sibling.id))
        self.assertNotIn(
            self.comment["id"], [c["id"] for c in source_comments]
        )
        self.assertIn(self.comment["id"], [c["id"] for c in target_comments])

    def test_move_comment_rejects_cross_entity(self):
        self.generate_fixture_asset(name="Tree2")
        other_asset_id = self.asset.id
        other_task = Task.create(
            name="Other entity task",
            project_id=self.project.id,
            task_type_id=self.task_type.id,
            task_status_id=self.task_status.id,
            entity_id=other_asset_id,
            assignees=[self.person],
            assigner_id=self.assigner.id,
        )
        self.post(
            f"/actions/tasks/{self.task_id}"
            f"/comments/{self.comment['id']}/move",
            {"target_task_id": str(other_task.id)},
            400,
        )

    def test_move_comment_rejects_mismatched_source_task(self):
        sibling = self.make_sibling_task()
        self.post(
            f"/actions/tasks/{sibling.id}"
            f"/comments/{self.comment['id']}/move",
            {"target_task_id": str(sibling.id)},
            400,
        )

    def test_move_comment_rejects_non_manager(self):
        self.generate_fixture_user_cg_artist()
        sibling = self.make_sibling_task()
        self.log_in_cg_artist()
        self.post(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/move",
            {"target_task_id": str(sibling.id)},
            403,
        )

    def test_move_comment_rejects_a_manager_demoted_on_the_project(self):
        # The global role check ran before the project role was resolved.
        manager = self.generate_fixture_user_manager()
        projects_service.add_team_member(self.project.id, manager["id"])
        projects_service.update_team_member_role(
            str(self.project.id), manager["id"], "user"
        )
        sibling = self.make_sibling_task()
        self.log_in_manager()
        self.post(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/move",
            {"target_task_id": str(sibling.id)},
            403,
        )
        self.assertEqual(
            comments_service.get_comment(self.comment["id"])["object_id"],
            str(self.task.id),
        )


class CommentAttachmentTestCase(CommentTestCase):
    """
    The files hanging from a comment, and the checks that keep one
    comment from reaching another's attachments.
    """

    def attach_a_file(self):
        """
        One file hung off the comment of setUp, returned as the route
        serialises it.
        """
        return self.upload_file(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/add-attachment",
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
        )[0]

    def test_an_internal_attachment_stays_out_of_the_client_reach(self):
        attachment = self.attach_a_file()
        projects_service.add_team_member(
            self.project.id, self.user_client["id"]
        )
        self.log_in_client()
        path = f"/data/attachment-files/{attachment['id']}"
        paths = [
            path,
            f"{path}/file/th01.png",
            f"/pictures/thumbnails/attachment-files/{attachment['id']}.png",
        ]
        ack_path = (
            f"/data/tasks/{self.task.id}/comments/{self.comment['id']}/ack"
        )
        for path in paths:
            self.get(path, 403)
        self.post(ack_path, {}, 403)
        Comment.get(self.comment["id"]).update({"for_client": True})
        comments_service.clear_comment_cache(self.comment["id"])
        # This attachment has no thumbnail: past the access check, a 404.
        for path, code in zip(paths, [200, 200, 404]):
            response = self.app.get(path, headers=self.base_headers)
            self.assertEqual(response.status_code, code, path)
        response = self.app.get(paths[1], headers=self.base_headers)
        self.assertTrue(response.cache_control.private)
        self.assertFalse(response.cache_control.public)
        self.post(ack_path, {}, 200)

    def test_the_file_of_a_client_reply_stays_out_of_the_artist_reach(self):
        projects_service.add_team_member(
            self.project.id, self.user_client["id"]
        )
        Comment.get(self.comment["id"]).update({"for_client": True})
        comments_service.clear_comment_cache(self.comment["id"])
        self.log_in_client()
        self.upload_file(
            f"/data/tasks/{self.task.id}/comments/{self.comment['id']}/reply",
            self.get_fixture_file_path("thumbnails/th01.png"),
            code=200,
            extra_fields={"text": "From the client"},
        )
        attachment = AttachmentFile.query.one()
        path = f"/data/attachment-files/{attachment.id}"
        self.get(path, 200)
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(self.project.id, artist["id"])
        self.log_in_cg_artist()
        self.get(path, 403)
        self.get(f"{path}/file/th01.png", 403)

    def test_get_project_attachment_files(self):
        path = f"/data/projects/{self.project.id}/attachment-files"
        self.assertEqual(self.get(path), [])
        attachment = self.attach_a_file()

        self.assertEqual(
            [attached["id"] for attached in self.get(path)],
            [attachment["id"]],
        )

    def test_get_task_attachment_files(self):
        path = f"/data/tasks/{self.task.id}/attachment-files"
        self.assertEqual(self.get(path), [])
        attachment = self.attach_a_file()

        self.assertEqual(
            [attached["id"] for attached in self.get(path)],
            [attachment["id"]],
        )

    def test_add_attachment_to_own_comment(self):
        path = (
            f"/actions/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/add-attachment"
        )
        attachments = self.upload_file(
            path,
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
        )
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0]["name"], "th01.png")
        self.assertEqual(
            len(AttachmentFile.get_all_by(comment_id=self.comment["id"])), 1
        )

    def test_add_attachment_rejects_a_comment_of_another_task(self):
        # Symmetric to the delete route: adding to one's own comment skips
        # the project check, so the comment has to belong to the named task.
        sibling = self.make_sibling_task()
        other_comment = comments_service.new_comment(
            sibling.id,
            self.task_status.id,
            self.user["id"],
            "another comment",
        )
        path = (
            f"/actions/tasks/{self.task.id}"
            f"/comments/{other_comment['id']}/add-attachment"
        )
        self.upload_file(
            path,
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
            code=403,
        )
        self.assertEqual(
            AttachmentFile.get_all_by(comment_id=other_comment["id"]), []
        )

    def test_delete_attachment_of_own_comment(self):
        attachment = AttachmentFile.create(
            name="brief.pdf",
            size=0,
            extension="pdf",
            mimetype="application/pdf",
            comment_id=self.comment["id"],
        )
        self.delete(
            f"/data/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}"
            f"/attachments/{attachment.id}"
        )
        self.assertIsNone(AttachmentFile.get(attachment.id))

    def test_delete_attachment_rejects_a_foreign_attachment(self):
        # Deleting one's own comment attachment skips the project check, so
        # the attachment has to belong to the named comment: otherwise
        # pointing at one's own comment removes any attachment at all.
        sibling = self.make_sibling_task()
        other_comment = comments_service.new_comment(
            sibling.id,
            self.task_status.id,
            self.person.id,
            "another comment",
        )
        attachment = AttachmentFile.create(
            name="brief.pdf",
            size=0,
            extension="pdf",
            mimetype="application/pdf",
            comment_id=other_comment["id"],
        )
        self.delete(
            f"/data/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}"
            f"/attachments/{attachment.id}",
            403,
        )
        self.assertIsNotNone(AttachmentFile.get(attachment.id))

    def test_an_author_out_of_the_team_attaches_no_more(self):
        self.generate_fixture_user_cg_artist()
        comment = comments_service.new_comment(
            self.task.id,
            self.task_status.id,
            self.user_cg_artist["id"],
            "mine",
        )
        attachment = AttachmentFile.create(
            name="brief.pdf",
            size=0,
            extension="pdf",
            mimetype="application/pdf",
            comment_id=comment["id"],
        )
        path = f"/tasks/{self.task.id}/comments/{comment['id']}"
        self.log_in_cg_artist()
        self.upload_file(
            f"/actions{path}/add-attachment",
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
            code=403,
        )
        self.delete(f"/data{path}/attachments/{attachment.id}", 403)
        self.assertEqual(
            len(AttachmentFile.get_all_by(comment_id=comment["id"])), 1
        )

    def create_attachment(self, comment_id):
        return AttachmentFile.create(
            name="brief.pdf",
            size=0,
            extension="pdf",
            mimetype="application/pdf",
            comment_id=comment_id,
        )

    def log_in_team_artist(self):
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project.id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()

    def test_artist_cannot_delete_the_attachment_of_another(self):
        attachment = self.create_attachment(self.comment["id"])
        self.log_in_team_artist()
        self.delete(
            f"/data/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}"
            f"/attachments/{attachment.id}",
            403,
        )
        self.assertIsNotNone(AttachmentFile.get(attachment.id))

    def test_artist_cannot_attach_a_file_to_the_comment_of_another(self):
        self.log_in_team_artist()
        self.upload_file(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/add-attachment",
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
            code=403,
        )
        self.assertEqual(
            AttachmentFile.get_all_by(comment_id=self.comment["id"]), []
        )

    def test_delete_attachment_rejects_a_comment_of_another_task(self):
        sibling = self.make_sibling_task()
        other_comment = comments_service.new_comment(
            sibling.id,
            self.task_status.id,
            self.user["id"],
            "another comment",
        )
        attachment = self.create_attachment(other_comment["id"])
        self.delete(
            f"/data/tasks/{self.task.id}"
            f"/comments/{other_comment['id']}"
            f"/attachments/{attachment.id}",
            403,
        )
        self.assertIsNotNone(AttachmentFile.get(attachment.id))

    def test_attachment_file_lists_are_for_admins(self):
        self.create_attachment(self.comment["id"])
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            self.project.id, self.user_manager["id"]
        )
        self.log_in_manager()
        for path in [
            f"/data/projects/{self.project.id}/attachment-files",
            f"/data/tasks/{self.task.id}/attachment-files",
        ]:
            with self.subTest(path=path):
                self.get(path, 403)


class TaskCommentRouteTestCase(CommentTestCase):
    """
    The task scoped comment read, exercised by a non admin who goes
    through the full comment access check.
    """

    def test_get_task_comment_as_artist(self):
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            str(self.project.id), self.user_cg_artist["id"]
        )
        path = f"data/tasks/{self.task.id}/comments/{self.comment['id']}"

        self.log_in_cg_artist()
        comment = self.get(path)
        self.assertEqual(comment["id"], self.comment["id"])
        self.assertEqual(comment["text"], "first comment")


class CopyClientCommentsTestCase(CommentTestCase):
    """
    Artists do not see the client comments: a manager copies the last one
    of each selected task into a studio comment.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_user_manager()
        self.generate_fixture_user_supervisor()
        project_id = str(self.project.id)
        for person in (self.user_manager, self.user_supervisor):
            projects_service.add_team_member(project_id, person["id"])
        projects_service.add_team_member(project_id, self.user_client["id"])
        self.path = (
            f"/actions/projects/{self.project.id}/tasks/copy-client-comments"
        )

    def new_comment(self, task_id, person_id, text, created_at):
        return comments_service.new_comment(
            task_id,
            self.task_status.id,
            person_id,
            text,
            created_at=created_at,
        )

    def copy(self, task_ids, code=201, **data):
        return self.post(
            self.path, {"task_ids": [str(t) for t in task_ids], **data}, code
        )

    def test_copy_the_last_client_comment(self):
        self.new_comment(
            self.task.id, self.user_client["id"], "Old", "2026-01-01 10:00:00"
        )
        self.new_comment(
            self.task.id, self.user_client["id"], "Last", "2026-01-02 10:00:00"
        )
        # a studio answer after the client keeps the client one copied
        self.new_comment(
            self.task.id, self.user["id"], "Studio", "2026-01-03 10:00:00"
        )
        self.log_in_manager()
        result = self.copy([self.task.id])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["text"], "Last")
        self.assertEqual(result[0]["person_id"], self.user_manager["id"])
        self.assertEqual(
            result[0]["task_status_id"], str(self.task.task_status_id)
        )
        self.assertFalse(result[0]["for_client"])
        # the artists now read the copy, the managers both comments
        artist_texts = [
            c["text"] for c in comments_service.get_comments(self.task.id)
        ]
        self.assertEqual(artist_texts.count("Last"), 1)
        manager_texts = [
            c["text"]
            for c in comments_service.get_comments(
                self.task.id, is_manager=True
            )
        ]
        self.assertEqual(manager_texts.count("Last"), 2)

    def test_copy_with_a_prefix(self):
        self.new_comment(
            self.task.id, self.user_client["id"], "Redo", "2026-01-01 10:00:00"
        )
        self.log_in_manager()
        result = self.copy([self.task.id], prefix="Client feedback:")
        self.assertEqual(result[0]["text"], "Client feedback:\n\nRedo")

    def test_skip_a_task_without_client_comment(self):
        sibling = self.make_sibling_task()
        self.new_comment(
            sibling.id, self.user_client["id"], "Redo", "2026-01-01 10:00:00"
        )
        self.log_in_manager()
        result = self.copy([self.task.id, sibling.id])
        self.assertEqual([c["object_id"] for c in result], [str(sibling.id)])

    def test_project_role_makes_a_client(self):
        projects_service.update_team_member_role(
            str(self.project.id), self.user_supervisor["id"], "client"
        )
        self.new_comment(
            self.task.id,
            self.user_supervisor["id"],
            "From the client",
            "2026-01-01 10:00:00",
        )
        self.log_in_manager()
        result = self.copy([self.task.id])
        self.assertEqual(result[0]["text"], "From the client")

    def test_ignore_a_task_of_another_project(self):
        self.new_comment(
            self.task.id, self.user_client["id"], "Redo", "2026-01-01 10:00:00"
        )
        other_project = Project.create(
            name="Other project", project_status_id=self.open_status.id
        )
        self.log_in_manager()
        self.post(
            f"/actions/projects/{other_project.id}/tasks/copy-client-comments",
            {"task_ids": [str(self.task.id)]},
            403,
        )
        projects_service.add_team_member(
            str(other_project.id), self.user_manager["id"]
        )
        result = self.post(
            f"/actions/projects/{other_project.id}/tasks/copy-client-comments",
            {"task_ids": [str(self.task.id)]},
            201,
        )
        self.assertEqual(result, [])

    def test_supervisor_cannot_copy(self):
        self.log_in_supervisor()
        self.copy([self.task.id], 403)

    def test_refuse_a_malformed_body(self):
        self.log_in_manager()
        self.post(self.path, {"task_ids": "not a list"}, 400)
        self.post(self.path, {"task_ids": ["not-a-uuid"]}, 400)
