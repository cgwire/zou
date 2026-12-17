from unittest.mock import patch

from tests.base import ApiDBTestCase
from zou.app.exceptions import WrongParameterException
from zou.app.models.comment import Comment
from zou.app.models.news import News
from zou.app.models.notification import Notification
from zou.app.models.person import Person
from zou.app.services import (
    comments_service,
    permissions_service,
    projects_service,
    subscriptions_service,
    tasks_service,
)


class CommentDraftsTestCase(ApiDBTestCase):
    """
    A task with an artist assigned to it and in the team, plus a client.
    The default user of the tests is an admin, who holds the manager
    permissions the drafts ask for.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_task_status_wip()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_task()
        self.generate_fixture_user_cg_artist()
        self.generate_fixture_user_client()
        self.generate_fixture_user_supervisor()
        self.artist = Person.get(self.user_cg_artist["id"])
        self.project.team.append(self.artist)
        self.project.save()
        self.task.assignees.append(self.artist)
        self.task.save()

    def post_draft(self, text="draft note", task_status_id=None, code=201):
        if task_status_id is None:
            task_status_id = self.task_status.id
        return self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(task_status_id),
                "comment": text,
                "is_draft": True,
            },
            code,
        )

    def test_a_draft_posts_without_a_notification_or_a_news(self):
        comment = self.post_draft()
        self.assertTrue(comment["is_draft"])
        self.assertEqual(Notification.get_all_by(comment_id=comment["id"]), [])
        self.assertEqual(News.get_all_by(comment_id=comment["id"]), [])

    def test_a_normal_comment_notifies_as_before(self):
        comment = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "normal note",
            },
        )
        self.assertFalse(comment["is_draft"])
        self.assertTrue(
            len(Notification.get_all_by(comment_id=comment["id"])) > 0
        )

    def test_a_reply_to_a_draft_notifies_no_assignee_or_subscriber(self):
        projects_service.add_team_member(
            str(self.project.id), self.user_supervisor["id"]
        )
        subscriptions_service.subscribe_to_task(
            self.user_supervisor["id"], str(self.task.id)
        )
        draft = self.post_draft()

        self.post(
            f"/data/tasks/{self.task.id}/comments/{draft['id']}/reply",
            {"text": "hidden answer"},
            200,
        )

        self.assertEqual(Notification.get_all_by(comment_id=draft["id"]), [])
        self.log_in_cg_artist()
        self.assertEqual(self.get("/data/user/notifications"), [])

    def test_an_artist_cannot_ack_a_draft(self):
        draft = self.post_draft()
        self.log_in_cg_artist()
        self.post(
            f"/data/tasks/{self.task.id}/comments/{draft['id']}/ack",
            {},
            403,
        )

    def test_a_draft_cannot_change_the_task_status(self):
        self.post_draft(task_status_id=self.task_status_wip.id, code=400)

    def test_a_draft_update_cannot_change_the_task_status(self):
        draft = self.post_draft()

        self.put(
            f"/data/comments/{draft['id']}",
            {"task_status_id": str(self.task_status_wip.id)},
            400,
        )

        task = tasks_service.get_task_raw(str(self.task.id))
        self.assertEqual(str(task.task_status_id), str(self.task_status.id))

    def test_a_published_comment_cannot_go_back_to_draft(self):
        comment = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "published note",
            },
        )

        self.put(f"/data/comments/{comment['id']}", {"is_draft": True}, 400)

        self.assertFalse(Comment.get(comment["id"]).is_draft)

    def test_a_non_manager_posts_no_draft(self):
        # A refusal, not a published comment: the author thinks that the
        # text stays hidden.
        self.log_in_cg_artist()
        self.post_draft("artist note", code=403)
        self.assertEqual(Comment.get_all_by(object_id=self.task.id), [])

    def test_a_null_flag_publishes_as_false_does(self):
        draft = self.post_draft()
        self.put(f"/data/comments/{draft['id']}", {"is_draft": None})
        self.assertTrue(
            len(Notification.get_all_by(comment_id=draft["id"])) > 0
        )

    def test_a_mention_in_a_draft_gives_no_access_to_the_task(self):
        self.task.assignees = []
        self.task.save()
        draft = self.post_draft(f"@{self.artist.full_name} look at this")
        self.assertEqual(draft["mentions"], [str(self.artist.id)])
        self.assertFalse(self.is_artist_mentioned())

        self.put(f"/data/comments/{draft['id']}", {"is_draft": False})
        self.assertTrue(self.is_artist_mentioned())

    def test_a_mention_lets_a_supervisor_answer_a_draft(self):
        supervisor = Person.get(self.user_supervisor["id"])
        self.project.team.append(supervisor)
        self.project.save()
        projects_service.clear_project_cache(str(self.project.id))
        self.post_draft(f"@{supervisor.full_name} do you agree?")
        self.assertTrue(
            permissions_service.is_person_mentioned_on_task(
                str(supervisor.id), str(self.task.id)
            )
        )

    def test_the_copy_of_the_client_comments_ignores_the_drafts(self):
        # A manager can post a draft in the name of a client.
        client_id = self.user_client["id"]
        projects_service.add_team_member(str(self.project.id), client_id)
        self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "from the client",
                "person_id": client_id,
                "is_draft": True,
            },
        )
        self.assertEqual(
            comments_service.get_last_client_comments(
                str(self.project.id), [str(self.task.id)]
            ),
            [],
        )

    def test_a_failed_hashtag_copy_keeps_the_notifications(self):
        self._make_sibling_task(self.task_type_modeling.id)
        draft = self.post_draft("hidden note #modeling")
        with patch.object(
            comments_service,
            "repost_comment_to_hashtag_tasks",
            side_effect=WrongParameterException("No more retakes"),
        ):
            self.put(f"/data/comments/{draft['id']}", {"is_draft": False}, 400)
        self.assertTrue(
            len(Notification.get_all_by(comment_id=draft["id"])) > 0
        )

    def is_artist_mentioned(self):
        return permissions_service.is_person_mentioned_on_task(
            str(self.artist.id), str(self.task.id)
        )

    def test_the_task_comments_hide_the_drafts_of_the_team(self):
        draft = self.post_draft()
        comments = comments_service.get_comments(
            str(self.task.id), is_manager=False
        )
        self.assertNotIn(draft["id"], [c["id"] for c in comments])
        comments = comments_service.get_comments(
            str(self.task.id), is_manager=True
        )
        self.assertIn(draft["id"], [c["id"] for c in comments])

    def test_the_task_comments_route_hides_the_draft_of_an_artist(self):
        self.post_draft()
        self.log_in_cg_artist()
        comments = self.get(f"/data/tasks/{self.task.id}/comments")
        self.assertEqual(comments, [])

    def test_the_task_comments_route_shows_the_draft_of_a_manager(self):
        self.post_draft()
        comments = self.get(f"/data/tasks/{self.task.id}/comments")
        self.assertEqual(len(comments), 1)

    def test_a_client_reads_no_draft_even_flagged_for_client(self):
        draft = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "draft for the client",
                "is_draft": True,
                "for_client": True,
            },
        )
        comments = comments_service.get_comments(
            str(self.task.id), is_client=True
        )
        self.assertNotIn(draft["id"], [c["id"] for c in comments])

    def test_an_artist_cannot_read_the_draft_on_the_single_route(self):
        draft = self.post_draft()
        self.log_in_cg_artist()
        self.get(f"/data/comments/{draft['id']}", 403)

    def test_a_supervisor_reads_the_draft_on_the_single_route(self):
        draft = self.post_draft()
        supervisor = Person.get(self.user_supervisor["id"])
        self.project.team.append(supervisor)
        self.project.save()
        projects_service.clear_project_cache(str(self.project.id))
        self.log_in_supervisor()
        result = self.get(f"/data/comments/{draft['id']}")
        self.assertEqual(result["id"], draft["id"])

    def test_publishing_notifies_and_adds_the_news(self):
        draft = self.post_draft()
        self.assertEqual(Notification.get_all_by(comment_id=draft["id"]), [])
        result = self.put(f"/data/comments/{draft['id']}", {"is_draft": False})
        self.assertFalse(result["is_draft"])
        self.assertTrue(
            len(Notification.get_all_by(comment_id=draft["id"])) > 0
        )
        self.assertTrue(len(News.get_all_by(comment_id=draft["id"])) > 0)

    def test_publishing_with_a_new_mention_notifies_it_once(self):
        draft = self.post_draft()

        self.put(
            f"/data/comments/{draft['id']}",
            {
                "is_draft": False,
                "text": "published with @John Did3",
            },
        )

        mentions = Notification.get_all_by(
            comment_id=draft["id"],
            person_id=str(self.artist.id),
            type="mention",
        )
        self.assertEqual(len(mentions), 1)

    def test_editing_a_draft_mention_notifies_only_at_publication(self):
        draft = self.post_draft()

        self.put(
            f"/data/comments/{draft['id']}",
            {"text": "still hidden for @John Did3"},
        )

        self.assertEqual(
            Notification.get_all_by(comment_id=draft["id"], type="mention"),
            [],
        )

        self.put(f"/data/comments/{draft['id']}", {"is_draft": False})
        mentions = Notification.get_all_by(
            comment_id=draft["id"],
            person_id=str(self.artist.id),
            type="mention",
        )
        self.assertEqual(len(mentions), 1)

    def test_the_hashtags_of_a_draft_repost_at_publication(self):
        sibling = self._make_sibling_task(self.task_type_modeling.id)
        draft = self.post_draft("hidden note #modeling")

        self.assertEqual(comments_service.get_comments(str(sibling.id)), [])

        self.put(f"/data/comments/{draft['id']}", {"is_draft": False})
        copies = comments_service.get_comments(str(sibling.id))
        self.assertEqual(len(copies), 1)
        self.assertFalse(copies[0]["is_draft"])
        self.assertIn("hidden note #modeling", copies[0]["text"])

    def test_moving_a_draft_leaves_the_target_task_activity_unchanged(self):
        sibling = self._make_sibling_task()
        visible = self.post(
            f"/actions/tasks/{sibling.id}/comment",
            {
                "task_status_id": str(self.task_status_wip.id),
                "comment": "the visible note",
            },
        )
        draft = self.post_draft()

        comments_service.move_comment_to_task(draft["id"], str(sibling.id))

        target = tasks_service.get_task(str(sibling.id))
        self.assertEqual(target["last_comment_date"], visible["created_at"])
        self.assertEqual(
            str(target["task_status_id"]), str(self.task_status_wip.id)
        )

    def test_a_supervisor_cannot_publish(self):
        draft = self.post_draft()
        supervisor = Person.get(self.user_supervisor["id"])
        self.project.team.append(supervisor)
        self.project.save()
        projects_service.clear_project_cache(str(self.project.id))
        self.log_in_supervisor()
        # The supervisor reads the draft but holds no manager permissions:
        # the refusal comes from the is_draft toggle guard.
        self.get(f"/data/comments/{draft['id']}")
        self.put(f"/data/comments/{draft['id']}", {"is_draft": False}, 403)

    def test_a_draft_carries_no_preview(self):
        draft = self.post_draft()
        self.post(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{draft['id']}/add-preview",
            {"revision": 1},
            400,
        )

    def test_the_last_comment_map_ignores_the_drafts(self):
        self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "the visible note",
            },
        )
        self.post_draft()
        last_map = tasks_service.get_last_comment_map([str(self.task.id)])
        self.assertEqual(
            last_map[str(self.task.id)]["text"], "the visible note"
        )

    def test_the_project_comments_hide_the_drafts_of_the_team(self):
        draft = self.post_draft()
        comments = comments_service.get_comments_for_project(
            str(self.project.id), with_drafts=False
        )
        self.assertNotIn(draft["id"], [c["id"] for c in comments])
        comments = comments_service.get_comments_for_project(
            str(self.project.id), with_drafts=True
        )
        self.assertIn(draft["id"], [c["id"] for c in comments])

    def test_moving_a_draft_recreates_no_notification(self):
        sibling = self._make_sibling_task()
        draft = self.post_draft()
        comments_service.move_comment_to_task(draft["id"], str(sibling.id))
        self.assertEqual(Notification.get_all_by(comment_id=draft["id"]), [])

    def _make_sibling_task(self, task_type_id=None):
        from zou.app.models.task import Task

        if task_type_id is None:
            task_type_id = self.task_type.id
        return Task.create(
            name="Sibling task",
            project_id=self.project.id,
            task_type_id=task_type_id,
            task_status_id=self.task_status.id,
            entity_id=self.asset.id,
        )
