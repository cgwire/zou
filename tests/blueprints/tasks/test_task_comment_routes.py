import itertools

from tests.blueprints.comments.base import CommentTestCase, MentionTestCase
from zou.app.services import (
    comments_service,
    projects_service,
    tasks_service,
)
from zou.app.utils import fields


class BatchCommentTestCase(CommentTestCase):
    """
    Posting several comments in one request, on one task or on many.
    """

    def test_batch_comment_task(self):
        comments = [
            {"task_status_id": str(self.task_status.id), "text": "note 1"},
            {"task_status_id": str(self.task_status.id), "text": "note 2"},
        ]
        result = self.post(
            f"/actions/tasks/{self.task.id}/batch-comment",
            {"comments": comments},
        )
        self.assertEqual(len(result), 2)
        texts = [
            c["text"] for c in comments_service.get_comments(self.task.id)
        ]
        self.assertIn("note 1", texts)
        self.assertIn("note 2", texts)

    def test_batch_comment_tasks(self):
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        comments = [
            {
                "task_id": str(self.task.id),
                "task_status_id": str(self.task_status.id),
                "text": "asset note",
            },
            {
                "task_id": str(self.shot_task.id),
                "task_status_id": str(self.task_status.id),
                "text": "shot note",
            },
        ]
        result = self.post(
            "/actions/tasks/batch-comment", {"comments": comments}
        )
        self.assertEqual(len(result), 2)
        asset_texts = [
            c["text"] for c in comments_service.get_comments(self.task.id)
        ]
        shot_texts = [
            c["text"] for c in comments_service.get_comments(self.shot_task.id)
        ]
        self.assertIn("asset note", asset_texts)
        self.assertIn("shot note", shot_texts)

    def test_an_incomplete_comment_refuses_the_whole_batch(self):
        """
        The comments before the incomplete one used to stay posted behind a
        500 or a 404, so a second try posted them twice.
        """
        self.spare_fixtures_from_rollbacks()
        complete = {
            "task_id": str(self.task.id),
            "task_status_id": str(self.task_status.id),
            "text": "note 1",
        }
        nb_comments = len(comments_service.get_comments(self.task.id))
        for field, paths in {
            "task_id": ["batch-comment"],
            "task_status_id": [
                "batch-comment",
                f"{self.task.id}/batch-comment",
            ],
            "text": ["batch-comment", f"{self.task.id}/batch-comment"],
        }.items():
            incomplete = {
                key: value for key, value in complete.items() if key != field
            }
            empty = {**complete, field: None}
            for path, comment in itertools.product(paths, (incomplete, empty)):
                with self.subTest(path=path, comment=comment):
                    result = self.post(
                        f"/actions/tasks/{path}",
                        {"comments": [complete, comment]},
                        400,
                    )
                    self.assertIn(field, result["message"])
                    self.assertEqual(
                        len(comments_service.get_comments(self.task.id)),
                        nb_comments,
                    )

    def test_a_field_of_a_bad_type_refuses_the_whole_batch(self):
        """
        Links given as a number, or the created_at of a manager given as a
        number or a list that is not empty, failed in the middle of the
        batch, after the comments before it were posted. A checklist that is
        not a list, or links that hold a number, were stored as is.
        """
        self.spare_fixtures_from_rollbacks()
        complete = {
            "task_id": str(self.task.id),
            "task_status_id": str(self.task_status.id),
            "text": "note 1",
        }
        nb_comments = len(comments_service.get_comments(self.task.id))
        for field, value in (
            ("created_at", 5),
            ("created_at", ["2026-12-11"]),
            ("links", 5),
            ("links", [5]),
            ("checklist", 5),
        ):
            with self.subTest(field=field, value=value):
                result = self.post(
                    "/actions/tasks/batch-comment",
                    {"comments": [complete, {**complete, field: value}]},
                    400,
                )
                self.assertIn(field, result["message"])
                self.assertEqual(
                    len(comments_service.get_comments(self.task.id)),
                    nb_comments,
                )

    def test_a_refused_comment_refuses_the_whole_batch(self):
        """
        An unknown ID or a retake above the cap used to fail in the middle of
        the batch, after the comments before it were posted.
        """
        retake_status = self.generate_fixture_task_status_retake()
        self.project.update({"max_retakes": 1})
        projects_service.clear_project_cache(str(self.project.id))
        self.task.update({"retake_count": 1})
        tasks_service.clear_task_cache(str(self.task.id))
        self.spare_fixtures_from_rollbacks()
        unknown_id = str(fields.gen_uuid())
        complete = {
            "task_id": str(self.task.id),
            "task_status_id": str(self.task_status.id),
            "text": "note 1",
        }
        nb_comments = len(comments_service.get_comments(self.task.id))
        for change, code in (
            ({"task_id": unknown_id}, 404),
            ({"task_status_id": unknown_id}, 404),
            ({"person_id": unknown_id}, 404),
            ({"task_status_id": str(retake_status.id)}, 400),
        ):
            with self.subTest(change=change):
                self.post(
                    "/actions/tasks/batch-comment",
                    {"comments": [complete, {**complete, **change}]},
                    code,
                )
                self.assertEqual(
                    len(comments_service.get_comments(self.task.id)),
                    nb_comments,
                )

    def test_a_form_with_bad_comments_is_refused(self):
        for comments in ("[{", '"text"', "12", '["text"]', "null"):
            with self.subTest(comments=comments):
                response = self.app.post(
                    f"/actions/tasks/{self.task.id}/batch-comment",
                    data={"comments": comments},
                    headers=self.base_headers,
                )
                self.assertEqual(response.status_code, 400)


class TaskCommentRouteTestCase(CommentTestCase):
    """
    The comment read checks that the comment belongs to the task of the
    route.
    """

    def test_get_comment_through_another_task(self):
        other_task = self.make_sibling_task()
        self.get(
            f"/data/tasks/{other_task.id}/comments/{self.comment['id']}", 404
        )
        comment = self.get(
            f"/data/tasks/{self.task.id}/comments/{self.comment['id']}"
        )
        self.assertEqual(comment["id"], self.comment["id"])


class MentionedArtistPreviewTestCase(MentionTestCase):
    def test_mentioned_artist_cannot_add_preview(self):
        comment = self.mention_artist()
        self.log_in_cg_artist()
        self.post(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{comment['id']}/add-preview",
            {"revision": 1},
            403,
        )
