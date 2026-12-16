import json
import os
import tempfile
from unittest import mock
from unittest.mock import patch

from sqlalchemy import text

from tests.blueprints.comments.base import (
    ClientCommentTestCase,
    CommentTestCase,
)
from tests.services.cases import (
    CommentsTestCase,
    PreviewFileTestCase,
    TaskTestCase,
)
from zou.app import db
from zou.app.exceptions import PreviewRevisionLockTimeoutException
from zou.app.models.attachment_file import AttachmentFile
from zou.app.models.comment import Comment
from zou.app.models.news import News
from zou.app.models.notification import Notification
from zou.app.models.person import Person
from zou.app.models.preview_file import PreviewFile
from zou.app.services import (
    attachment_files_service,
    comments_service,
    concepts_service,
    entities_service,
    exception,
    files_service,
    news_service,
    persons_service,
    preview_file_states_service as states_service,
    preview_files_service,
    projects_service,
    tasks_service,
)
from zou.app.stores import file_store, redis_lock
from zou.app.utils import date_helpers, fields


class NewCommentTestCase(CommentsTestCase):
    """
    The row itself: what lands in the database and what is announced.
    """

    def test_a_comment_is_tied_to_its_task(self):
        comment = self.comment("first comment")
        self.assertIsNotNone(comment["id"])
        self.assertIsNotNone(comment["created_at"])
        self.assertEqual(comment["object_id"], str(self.task.id))
        self.assertEqual(comment["object_type"], "Task")

    def test_a_comment_is_announced(self):
        captured = self.capture_events("comment:new")
        comment = self.comment()
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["comment_id"], comment["id"])
        self.assertEqual(captured[0]["task_id"], str(self.task.id))
        self.assertEqual(
            captured[0]["task_status_id"], str(self.task_status.id)
        )

    def test_a_comment_names_its_author_and_client_flag(self):
        # A client may read only some comments: from the author and the
        # client flag, Kitsu skips reloading the others.
        captured = self.capture_events("comment:new")
        self.comment()
        self.comment(person_id=self.person_id, for_client=True)
        self.assertEqual(
            [(event["person_id"], event["for_client"]) for event in captured],
            [(self.user["id"], False), (self.person_id, True)],
        )

    def test_a_date_can_be_forced_on_an_imported_comment(self):
        """
        Two formats are accepted, and a date that reads as neither is
        dropped rather than refused: an import must not fail on one row.
        """
        for created_at, expected in [
            ("2024-01-23 10:00:00", "2024-01-23T10:00:00"),
            ("2024-01-23T10:00:00", "2024-01-23T10:00:00"),
        ]:
            with self.subTest(created_at=created_at):
                comment = self.comment("dated", created_at=created_at)
                self.assertEqual(comment["created_at"], expected)

        comment = self.comment("undated", created_at="not a date")
        self.assertIsNotNone(comment["created_at"])

    def test_the_mentions_are_read_off_the_text(self):
        comment = self.comment("mentions @Animation and @John Doe")
        self.assertEqual(comment["mentions"], [self.person_id])
        self.assertEqual(
            comment["department_mentions"],
            [str(self.department_animation.id)],
        )

    def test_the_files_a_comment_is_posted_with_land_on_it(self):
        comment = self.comment(
            "with a file",
            files={
                "file-0": self.uploaded_file("notes.txt"),
                "file-1": self.uploaded_file("brief.pdf"),
            },
        )

        attachments = sorted(
            comment["attachment_files"], key=lambda a: a["name"]
        )
        self.assertEqual(
            [(a["name"], a["extension"]) for a in attachments],
            [("brief.pdf", "pdf"), ("notes.txt", "txt")],
        )
        self.assertEqual(
            {
                str(row.comment_id)
                for row in AttachmentFile.get_all_by(comment_id=comment["id"])
            },
            {comment["id"]},
        )

    def test_the_author_is_the_person_the_comment_names(self):
        self.assertEqual(
            comments_service._get_comment_author(self.person_id)["id"],
            self.person_id,
        )


class StatusChangeTestCase(CommentsTestCase):
    """
    What a comment does to the task it is posted on.
    """

    def test_a_comment_keeping_the_status_changes_nothing(self):
        comment = self.comment()
        task, status_changed = comments_service._manage_status_change(
            self.task_status.serialize(), self.task.serialize(), comment
        )
        self.assertFalse(status_changed)
        self.assertEqual(task["retake_count"], 0)

    def test_a_retake_counts(self):
        retake_status = self.generate_fixture_task_status_retake().serialize()
        comment = self.comment()
        task, status_changed = comments_service._manage_status_change(
            retake_status, self.task.serialize(), comment
        )
        self.assertTrue(status_changed)
        self.assertEqual(task["retake_count"], 1)

    def test_a_task_that_never_counted_a_retake_starts_at_one(self):
        """
        The column is nullable, and the rows imported before it existed
        carry nothing.
        """
        self.task.update({"retake_count": None})
        retake_status = self.generate_fixture_task_status_retake().serialize()
        comment = self.comment()

        task, _ = comments_service._manage_status_change(
            retake_status, self.task.serialize(), comment
        )

        self.assertEqual(task["retake_count"], 1)

    def test_a_status_asking_for_feedback_closes_the_task(self):
        self.task.update({"end_date": None})
        comment = self.comment()

        task, _ = comments_service._manage_status_change(
            self.wfa_status, self.task.serialize(), comment
        )

        self.assertIsNotNone(task["end_date"])

    def test_a_task_leaving_a_feedback_status_is_reopened(self):
        """
        The end date belongs to update_task, which rolls it back when the
        task moves out of a feedback status: a retake reopens the task.
        """
        retake_status = self.generate_fixture_task_status_retake().serialize()
        comment = self.comment()
        comments_service._manage_status_change(
            self.wfa_status, self.task.serialize(), comment
        )
        self.assertIsNotNone(tasks_service.get_task_raw(self.task.id).end_date)

        comments_service._manage_status_change(
            retake_status, self.task.serialize(), self.comment("retake")
        )

        self.assertIsNone(tasks_service.get_task_raw(self.task.id).end_date)

    def test_a_status_starting_the_work_stamps_it(self):
        wip_status = self.generate_fixture_task_status_wip().serialize()
        comment = self.comment()
        task, _ = comments_service._manage_status_change(
            wip_status, self.task.serialize(), comment
        )
        self.assertIsNotNone(task["real_start_date"])
        # Stored naive, in UTC, like every other datetime of the schema: an
        # aware value would be shifted by the database session timezone.
        real_start_date = tasks_service.get_task_raw(
            self.task.id
        ).real_start_date
        self.assertIsNone(real_start_date.tzinfo)
        self.assertLess(
            abs(
                (
                    real_start_date - date_helpers.get_utc_now_datetime()
                ).total_seconds()
            ),
            60,
        )

    def test_a_comment_older_than_the_last_one_does_not_move_the_task(self):
        """
        Importing an old comment must not rewind a task: the history is
        replayed instead, so the task keeps the status of its newest
        comment rather than the one just posted.
        """
        retake_status = self.generate_fixture_task_status_retake().serialize()
        comment = self.comment(
            "the latest word", task_status_id=retake_status["id"]
        )
        task, _ = comments_service._manage_status_change(
            retake_status, self.task.serialize(), comment
        )
        old_comment = self.comment(
            "old comment",
            task_status_id=str(self.wfa_status["id"]),
            created_at="1999-12-23 10:00:00",
        )

        task, status_changed = comments_service._manage_status_change(
            self.wfa_status, task, old_comment
        )

        self.assertFalse(status_changed)
        self.assertEqual(
            str(tasks_service.get_task_raw(self.task.id).task_status_id),
            retake_status["id"],
        )

    def test_a_comment_of_the_very_date_of_the_last_one_still_counts(self):
        """
        Two comments posted in the same second are ordinary, and the second
        one must not be read as a replay of the history.
        """
        comment = self.comment()
        task, _ = comments_service._manage_status_change(
            self.task_status.serialize(), self.task.serialize(), comment
        )
        same_date_comment = self.comment(
            "right after",
            task_status_id=str(self.wfa_status["id"]),
            created_at=comment["created_at"].replace("T", " "),
        )

        task, status_changed = comments_service._manage_status_change(
            self.wfa_status, task, same_date_comment
        )

        self.assertTrue(status_changed)

    def test_a_status_change_is_announced(self):
        captured = self.capture_events("task:status-changed")
        comment = self.comment()
        comments_service._manage_status_change(
            self.wfa_status, self.task.serialize(), comment
        )
        self.assertEqual(len(captured), 1)
        self.assertEqual(
            captured[0]["new_task_status_id"], self.wfa_status["id"]
        )

    def test_a_task_sent_to_review_still_announces_the_old_event(self):
        """
        The legacy /actions/tasks/<id>/to-review route emitted
        task:to-review; Kitsu now posts a comment instead, so the event is
        re-emitted from here to keep the gazu listeners working.
        """
        captured = self.capture_events("task:to-review")

        comment = self.comment("to wfa")
        comments_service._manage_status_change(
            self.wfa_status, self.task.serialize(), comment
        )

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["task_id"], str(self.task.id))
        self.assertEqual(
            captured[0]["new_task_status_id"], self.wfa_status["id"]
        )
        self.assertEqual(captured[0]["comment_id"], comment["id"])

    def test_the_cap_on_retakes_is_read_on_the_entity_first(self):
        """
        A production caps its retakes, and a shot may raise or lower that
        cap for itself.
        """
        self.project.update({"max_retakes": 2})
        retake_status = self.generate_fixture_task_status_retake().serialize()
        task = self.task.serialize()

        comments_service.check_retake_capping(retake_status, task)
        # The cap is a ceiling the count reaches, not one it passes.
        self.task.update({"retake_count": 2})
        with self.assertRaises(exception.WrongParameterException):
            comments_service.check_retake_capping(
                retake_status, self.task.serialize()
            )

        self.shot.update({"data": {"max_retakes": 4}})
        entities_service.clear_entity_cache(task["entity_id"])
        comments_service.check_retake_capping(
            retake_status, self.task.serialize()
        )
        self.task.update({"retake_count": 5})
        with self.assertRaises(exception.WrongParameterException):
            comments_service.check_retake_capping(
                retake_status, self.task.serialize()
            )

    def test_a_production_capping_nothing_lets_every_retake_through(self):
        self.project.update({"max_retakes": 0})
        retake_status = self.generate_fixture_task_status_retake().serialize()
        self.task.update({"retake_count": 99})
        comments_service.check_retake_capping(
            retake_status, self.task.serialize()
        )

    def test_a_status_that_is_not_a_retake_is_never_capped(self):
        self.project.update({"max_retakes": 1})
        self.task.update({"retake_count": 99})
        comments_service.check_retake_capping(
            self.task_status.serialize(), self.task.serialize()
        )

    def test_a_task_already_on_the_retake_status_is_not_capped(self):
        """
        A comment that leaves a task on its retake status adds no retake:
        a task at its cap can still get one.
        """
        self.project.update({"max_retakes": 1})
        retake_status = self.generate_fixture_task_status_retake().serialize()
        self.task.update(
            {"retake_count": 1, "task_status_id": retake_status["id"]}
        )

        comments_service.check_retake_capping(
            retake_status, self.task.serialize()
        )


class CreateCommentTestCase(CommentsTestCase):
    """
    The whole flow behind the comment route: the row, the status, the
    notifications, the news, and the comments the hashtags repost.
    """

    def test_a_comment_moves_its_task_and_feeds_the_stream(self):
        comment = comments_service.create_comment(
            person_id=self.person_id,
            task_id=str(self.task.id),
            task_status_id=str(self.wfa_status["id"]),
            text="please review",
        )

        self.assertEqual(comment["person"]["id"], self.person_id)
        self.assertEqual(comment["task_status"]["id"], self.wfa_status["id"])
        self.assertEqual(
            str(tasks_service.get_task_raw(self.task.id).task_status_id),
            self.wfa_status["id"],
        )
        self.assertEqual(
            News.query.filter_by(comment_id=comment["id"]).count(), 1
        )

    def test_the_people_following_the_task_are_notified(self):
        # Subscribed as the admin, posted as someone else: an author is
        # never notified of their own comment.
        self.generate_fixture_subscription()

        comment = comments_service.create_comment(
            person_id=self.person_id,
            task_id=str(self.task.id),
            task_status_id=str(self.task_status.id),
            text="a word",
        )

        self.assertEqual(
            Notification.query.filter_by(comment_id=comment["id"]).count(), 1
        )

    def test_a_retake_beyond_the_cap_is_refused(self):
        self.project.update({"max_retakes": 1})
        retake_status = self.generate_fixture_task_status_retake()
        self.task.update({"retake_count": 1})

        self.assertRaises(
            exception.WrongParameterException,
            comments_service.create_comment,
            self.person_id,
            str(self.task.id),
            str(retake_status.id),
            "one retake too many",
        )

    def test_a_comment_on_a_concept_stays_out_of_the_news_stream(self):
        concept = concepts_service.create_concept(self.project_id, "a concept")
        concept_task = self.generate_fixture_task(
            name="concept task", entity_id=concept["id"]
        )

        comment = comments_service.create_comment(
            person_id=self.person_id,
            task_id=str(concept_task.id),
            task_status_id=str(self.task_status.id),
            text="on a concept",
        )

        self.assertEqual(
            News.query.filter_by(comment_id=comment["id"]).count(), 0
        )

    def test_a_hashtag_reposts_the_comment_on_the_sibling_tasks(self):
        modeling_task = self.generate_fixture_shot_task(
            name="main", task_type_id=self.task_type_modeling.id
        )
        concept_task = self.generate_fixture_shot_task(
            name="main", task_type_id=self.task_type_concept.id
        )
        # A distinct status on the siblings, so that "the propagated comment
        # keeps the target's own status" is a statement that can fail.
        sibling_status_id = str(self.wfa_status["id"])
        for sibling in [modeling_task, concept_task]:
            sibling.update({"task_status_id": sibling_status_id})

        comment_text = "Great shot! Please check #modeling #concept"
        comment = comments_service.create_comment(
            person_id=self.person_id,
            task_id=str(self.task.id),
            task_status_id=str(self.task_status.id),
            text=comment_text,
        )

        self.assertEqual(comment["text"], comment_text)
        for sibling in [modeling_task, concept_task]:
            comments = comments_service.get_comments(sibling.id)
            self.assertEqual(len(comments), 1)
            self.assertIn("Animation", comments[0]["text"])
            # _handle_hashtags reposts with the target's current status, not
            # with the one the author picked, so the sibling does not move.
            self.assertEqual(comments[0]["task_status_id"], sibling_status_id)
            self.assertEqual(
                str(tasks_service.get_task_raw(sibling.id).task_status_id),
                sibling_status_id,
            )

    def test_an_error_in_a_copy_leaves_the_status_applied(self):
        self.generate_fixture_shot_task(
            name="main", task_type_id=self.task_type_modeling.id
        )
        wfa_status_id = str(self.wfa_status["id"])
        with patch.object(
            comments_service, "_handle_hashtags", side_effect=RuntimeError
        ), self.assertRaises(RuntimeError):
            comments_service.create_comment(
                person_id=self.person_id,
                task_id=str(self.task.id),
                task_status_id=wfa_status_id,
                text="Please check #modeling",
            )
        self.assertEqual(
            tasks_service.get_task(str(self.task.id))["task_status_id"],
            wfa_status_id,
        )

    def test_the_hashtags_can_be_left_alone(self):
        modeling_task = self.generate_fixture_shot_task(
            name="main", task_type_id=self.task_type_modeling.id
        )

        comments_service.create_comment(
            person_id=self.person_id,
            task_id=str(self.task.id),
            task_status_id=str(self.task_status.id),
            text="Please check #modeling",
            with_hashtags=False,
        )

        self.assertEqual(comments_service.get_comments(modeling_task.id), [])

    def test_the_all_hashtag_reaches_every_other_task(self):
        modeling_task = self.generate_fixture_shot_task(
            name="main", task_type_id=self.task_type_modeling.id
        )
        concept_task = self.generate_fixture_shot_task(
            name="main", task_type_id=self.task_type_concept.id
        )

        comments_service.create_comment(
            person_id=self.person_id,
            task_id=str(self.task.id),
            task_status_id=str(self.task_status.id),
            text="Important update for everyone #all",
        )

        for sibling in [modeling_task, concept_task]:
            self.assertEqual(len(comments_service.get_comments(sibling.id)), 1)
        # The task the comment was posted on is not commented twice.
        self.assertEqual(len(comments_service.get_comments(self.task.id)), 1)


class MentionTestCase(CommentsTestCase):
    """
    Reading names and task types out of the text of a comment.
    """

    def test_a_person_is_mentioned_by_full_name(self):
        self.assertEqual(
            comments_service.get_comment_mentions(
                self.project_id, "nothing to mention"
            ),
            [],
        )
        self.assertEqual(
            comments_service.get_comment_mentions(
                self.project_id, "mention @John Doe"
            ),
            [persons_service.get_person_raw(self.person_id)],
        )
        self.assertEqual(
            comments_service.get_comment_mention_ids(
                self.project_id, "mention @John Doe"
            ),
            [self.person_id],
        )

    def test_only_the_people_of_the_production_are_mentioned(self):
        """
        The mention is matched against the team: someone who cannot see the
        production must not be pulled into its comments.
        """
        outsider = self.generate_fixture_person(
            first_name="Alan", last_name="Smithee", email="alan@example.com"
        )
        self.assertEqual(
            comments_service.get_comment_mentions(
                self.project_id, f"mention @{outsider.full_name}"
            ),
            [],
        )

    def test_a_name_that_only_starts_a_word_is_not_a_mention(self):
        self.assertEqual(
            comments_service.get_comment_mentions(
                self.project_id, "mention @John Doelittle"
            ),
            [],
        )

    def test_a_mention_ends_with_punctuation_or_a_new_line(self):
        for text, is_mentioned in [
            ("@John Doe, please", True),
            ("@John Doe\nplease", True),
            ("(**@John Doe**)", True),
            ("@John Doe-Smith", False),
        ]:
            with self.subTest(text=text):
                self.assertEqual(
                    comments_service.get_comment_mention_ids(
                        self.project_id, text
                    ),
                    [self.person_id] if is_mentioned else [],
                )

    def test_a_department_is_mentioned_by_name(self):
        self.assertEqual(
            comments_service.get_comment_department_mentions(
                "nothing to mention"
            ),
            [],
        )
        self.assertEqual(
            comments_service.get_comment_department_mentions(
                "mention @Animation"
            ),
            [self.department_animation],
        )
        self.assertEqual(
            comments_service.get_comment_department_mention_ids(
                "mention @Animation"
            ),
            [str(self.department_animation.id)],
        )

    def test_the_mentions_of_a_comment_are_recomputed_from_its_text(self):
        comment = self.comment("mentions @Animation @John Doe")
        comment_to_edit = dict(comment, text="mentions nobody")
        Comment.get(comment["id"]).update({"text": "mentions nobody"})

        reset = comments_service.reset_mentions(comment_to_edit)

        self.assertEqual(reset["mentions"], [])
        self.assertEqual(reset["department_mentions"], [])

    def test_a_hashtag_names_a_task_type(self):
        for text, expected in [
            ("Great work! #animation", ["animation"]),
            ("Great work! #ANIMATION", ["animation"]),
            ("Great work! #animation.", ["animation"]),
            ("Great work! No hashtags here", []),
        ]:
            with self.subTest(text=text):
                self.assertEqual(
                    comments_service.get_comment_hashtags(text), expected
                )
        self.assertEqual(
            sorted(
                comments_service.get_comment_hashtags(
                    "Check this out #animation #lighting"
                )
            ),
            ["animation", "lighting"],
        )

    def test_the_all_hashtag_swallows_the_others(self):
        for text in [
            "Great work! #all #animation #lighting",
            "Great work! #all",
        ]:
            with self.subTest(text=text):
                self.assertEqual(
                    comments_service.get_comment_hashtags(text), ["all"]
                )

    def test_the_hashtags_pick_the_tasks_to_repost_on(self):
        tasks = [
            {"id": "1", "task_type_name": "animation"},
            {"id": "2", "task_type_name": "modeling"},
            {"id": "3", "task_type_name": "lighting"},
            {"id": "4", "task_type_name": "rigging"},
        ]
        animation = {"id": "tt1", "name": "Animation"}

        def names(hashtags):
            return sorted(
                task["task_type_name"]
                for task in comments_service.filter_tasks_by_hashtags(
                    tasks, hashtags, animation
                )
            )

        self.assertEqual(names(["modeling"]), ["modeling"])
        self.assertEqual(
            names(["modeling", "lighting"]), ["lighting", "modeling"]
        )
        # The task type the comment was posted on never gets a copy.
        self.assertEqual(names(["animation", "modeling"]), ["modeling"])
        self.assertEqual(names(["all"]), ["lighting", "modeling", "rigging"])
        self.assertEqual(names([]), [])


class AttachmentTestCase(CommentsTestCase):
    """
    The files hanging off a comment.
    """

    def attach(self, comment, filename):
        return attachment_files_service.create_attachment(
            comment, self.uploaded_file(filename)
        )

    def test_a_new_attachment_shows_on_the_comment(self):
        """
        The route reads the comment through the memoized serialization,
        which is what every later read gets too: an attachment added to a
        comment that was already read would not show up until the window
        closes.
        """
        comment = self.comment()
        comments_service.get_comment(comment["id"], relations=True)

        _, attached = comments_service.add_attachments_to_comment(
            comment, {"file": self.uploaded_file("notes.txt")}
        )

        self.assertEqual(
            comments_service.get_comment(comment["id"], relations=True)[
                "attachment_files"
            ],
            [attached[0]["id"]],
        )

    def assert_the_attachment_listing_is_scoped(self, list_files, scope_id):
        """
        The listing carries the attachments of the thing it is asked about,
        and answers empty for an id that owns none.
        """
        attachment = self.attach(self.comment(), "notes.txt")

        attachments = list_files(scope_id)

        self.assertEqual(
            [attached["id"] for attached in attachments], [attachment["id"]]
        )
        self.assertEqual(list_files(fields.gen_uuid()), [])

    def test_only_raster_images_are_served_inline(self):
        """
        An SVG can carry a script and would run in the origin of Kitsu, so
        it is downloaded rather than displayed.
        """
        for mimetype in [
            "image/jpeg",
            "image/png",
            "image/gif",
            "image/webp",
            "IMAGE/PNG",
            "image/jpeg; charset=binary",
        ]:
            with self.subTest(mimetype=mimetype):
                self.assertTrue(
                    comments_service.is_inline_safe_mimetype(mimetype)
                )
        for mimetype in [
            "image/svg+xml",
            "text/html",
            "application/pdf",
            "application/octet-stream",
            "",
            None,
        ]:
            with self.subTest(mimetype=mimetype):
                self.assertFalse(
                    comments_service.is_inline_safe_mimetype(mimetype)
                )


class ReplyTestCase(CommentsTestCase):
    """
    The thread hanging under a comment. Replies live in a JSONB column of
    the comment they belong to.
    """

    def test_a_reply_lands_under_its_comment(self):
        comment = self.comment("comment that starts a thread")
        reply = comments_service.reply_comment(
            comment["id"], "first reply", person_id=self.user["id"]
        )

        comment = comments_service.get_comment(comment["id"])

        self.assertEqual(len(comment["replies"]), 1)
        self.assertEqual(comment["replies"][0]["text"], "first reply")
        self.assertEqual(comment["replies"][0]["person_id"], self.user["id"])
        self.assertEqual(reply["person"]["id"], self.user["id"])

    def test_the_mentions_of_a_reply_are_read_off_its_text(self):
        comment = self.comment("comment that starts a thread")
        comments_service.reply_comment(
            comment["id"],
            "mention @Animation and @John Doe",
            person_id=self.user["id"],
        )

        reply = comments_service.get_comment(comment["id"])["replies"][0]

        self.assertEqual(reply["mentions"], [self.person_id])
        self.assertEqual(
            reply["department_mentions"],
            [str(self.department_animation.id)],
        )

    def test_a_reply_posted_at_the_same_time_is_kept(self):
        """
        Another request writes its reply between the read and the write of
        this one: the raw SQL update is not seen by the loaded comment.
        """
        comment = self.comment()
        kept = comments_service.reply_comment(
            comment["id"], "kept", person_id=self.user["id"]
        )
        other = {**kept, "id": str(fields.gen_uuid()), "text": "other"}
        read_comment = comments_service.get_comment_raw

        def read_then_get_overtaken(comment_id):
            row = read_comment(comment_id)
            self.assertIsNotNone(row.replies)
            db.session.execute(
                text(
                    "UPDATE comment SET replies = replies || "
                    "CAST(:reply AS jsonb) WHERE id = :id"
                ),
                {"reply": json.dumps([other]), "id": comment_id},
            )
            return row

        def ids():
            return [
                reply["id"] for reply in read_comment(comment["id"]).replies
            ]

        with patch.object(
            comments_service, "get_comment_raw", read_then_get_overtaken
        ):
            mine = comments_service.reply_comment(
                comment["id"], "mine", person_id=self.user["id"]
            )
        self.assertEqual(ids(), [kept["id"], other["id"], mine["id"]])

        other["id"] = str(fields.gen_uuid())
        with patch.object(
            comments_service, "get_comment_raw", read_then_get_overtaken
        ):
            comments_service.delete_reply(comment["id"], kept["id"])
        self.assertIn(other["id"], ids())
        self.assertNotIn(kept["id"], ids())

    def test_a_reply_is_announced(self):
        comment = self.comment()
        captured = self.capture_events("comment:reply")
        reply = comments_service.reply_comment(
            comment["id"], "the reply", person_id=self.user["id"]
        )
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["task_id"], str(self.task.id))
        self.assertEqual(captured[0]["comment_id"], comment["id"])
        self.assertEqual(captured[0]["reply_id"], reply["id"])

    def test_a_reply_is_read_by_id(self):
        comment = self.comment()
        reply = comments_service.reply_comment(
            comment["id"], "the reply", person_id=self.user["id"]
        )
        self.assertEqual(
            comments_service.get_reply(comment["id"], reply["id"])["text"],
            "the reply",
        )
        self.assertRaises(
            exception.ReplyNotFoundException,
            comments_service.get_reply,
            comment["id"],
            fields.gen_uuid(),
        )

    def test_a_deleted_reply_is_gone_from_its_comment(self):
        comment = self.comment()
        reply = comments_service.reply_comment(
            comment["id"], "the reply", person_id=self.user["id"]
        )

        comments_service.delete_reply(comment["id"], reply["id"])

        self.assertRaises(
            exception.ReplyNotFoundException,
            comments_service.get_reply,
            comment["id"],
            reply["id"],
        )
        self.assertEqual(
            comments_service.get_comment(comment["id"])["replies"], []
        )

    def test_a_deleted_reply_takes_its_attachments_with_it(self):
        """
        A reply carries its own attachments, and they go with it. The
        comment's own attachments stay.
        """
        comment = self.comment()
        reply = comments_service.reply_comment(
            comment["id"], "the reply", person_id=self.user["id"]
        )
        comments_service.add_attachments_to_comment(
            comment, {"file": self.uploaded_file("kept.txt")}
        )
        comments_service.add_attachments_to_comment(
            comments_service.get_comment(comment["id"], relations=True),
            {"file": self.uploaded_file("gone.txt")},
            reply_id=reply["id"],
        )

        comments_service.delete_reply(comment["id"], reply["id"])

        self.assertEqual(
            [
                attachment.name
                for attachment in AttachmentFile.get_all_by(
                    comment_id=comment["id"]
                )
            ],
            ["kept.txt"],
        )

    def test_a_deleted_reply_takes_its_notifications_with_it(self):
        comment = self.comment()
        reply = comments_service.reply_comment(
            comment["id"],
            "mention @John Doe",
            person_id=self.user["id"],
        )
        self.assertGreater(
            Notification.query.filter_by(reply_id=reply["id"]).count(), 0
        )

        comments_service.delete_reply(comment["id"], reply["id"])

        self.assertEqual(
            Notification.query.filter_by(reply_id=reply["id"]).count(), 0
        )

    def test_a_reply_starts_the_thread_of_a_comment_without_one(self):
        # An imported comment can carry no reply list at all.
        comment = self.comment()
        Comment.get(comment["id"]).update({"replies": None})

        comments_service.reply_comment(
            comment["id"], "the reply", person_id=self.user["id"]
        )

        self.assertEqual(
            [
                reply["text"]
                for reply in comments_service.get_comment(comment["id"])[
                    "replies"
                ]
            ],
            ["the reply"],
        )

    def test_the_files_of_a_reply_are_tied_to_it(self):
        comment = self.comment()

        reply = comments_service.reply_comment(
            comment["id"],
            "the reply",
            person_id=self.user["id"],
            files={"file": self.uploaded_file("notes.txt")},
        )

        (attachment,) = AttachmentFile.get_all_by(comment_id=comment["id"])
        self.assertEqual(str(attachment.reply_id), reply["id"])
        self.assertEqual(
            [
                (attached["id"], attached["reply_id"])
                for attached in reply["attachment_files"]
            ],
            [(str(attachment.id), reply["id"])],
        )

    def test_a_reply_deleted_from_a_comment_without_one_leaves_it_empty(
        self,
    ):
        comment = self.comment()
        Comment.get(comment["id"]).update({"replies": None})

        result = comments_service.delete_reply(
            comment["id"], str(fields.gen_uuid())
        )

        self.assertEqual(result["replies"], [])


class AcknowledgeTestCase(CommentsTestCase):
    """
    The checkmark a supervisor puts on a comment. The same call adds it and
    takes it back.
    """

    def acknowledge(self, comment):
        return self.post(
            f"data/tasks/{self.task.id}/comments/{comment['id']}/ack", {}, 200
        )

    def test_the_same_call_acknowledges_and_takes_it_back(self):
        comment = self.comment("to ack")
        self.assertIn(
            self.user["id"], self.acknowledge(comment)["acknowledgements"]
        )
        self.assertEqual(self.acknowledge(comment)["acknowledgements"], [])

    def test_an_acknowledgement_shows_on_the_comment(self):
        """
        Kitsu draws the checkmark from the comment it reads back, not from
        the answer of the acknowledgement call.
        """
        comment = self.comment("to ack")
        comments_service.get_comment(comment["id"], relations=True)

        self.acknowledge(comment)

        self.assertEqual(
            comments_service.get_comment(comment["id"], relations=True)[
                "acknowledgements"
            ],
            [self.user["id"]],
        )

    def test_an_acknowledgement_is_announced(self):
        comment = self.comment("to ack")
        captured = self.capture_events("comment:acknowledge")
        self.acknowledge(comment)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["person_id"], self.user["id"])


class MoveCommentTestCase(CommentsTestCase):
    """
    Moving a comment posted on the wrong task type of the same entity.
    """

    def setUp(self):
        super().setUp()
        self.target_task = self.generate_fixture_shot_task(
            name="main", task_type_id=self.task_type_modeling.id
        )

    def test_a_moved_comment_belongs_to_its_new_task(self):
        comment = self.comment("wrong task type")

        moved = comments_service.move_comment_to_task(
            comment["id"], str(self.target_task.id)
        )

        self.assertEqual(moved["object_id"], str(self.target_task.id))
        self.assertEqual(
            [
                found["id"]
                for found in comments_service.get_comments(self.target_task.id)
            ],
            [comment["id"]],
        )
        self.assertEqual(comments_service.get_comments(self.task.id), [])

    def test_a_moved_comment_keeps_what_it_carries(self):
        comment = self.comment(
            "mention @John Doe",
            created_at="2024-01-23 10:00:00",
            files={"file": self.uploaded_file("notes.txt")},
        )

        moved = comments_service.move_comment_to_task(
            comment["id"], str(self.target_task.id)
        )

        self.assertEqual(moved["created_at"], "2024-01-23T10:00:00")
        self.assertEqual(moved["text"], "mention @John Doe")
        self.assertEqual(moved["mentions"], [self.person_id])
        self.assertEqual(
            [
                attachment.name
                for attachment in AttachmentFile.get_all_by(
                    comment_id=comment["id"]
                )
            ],
            ["notes.txt"],
        )

    def test_the_news_of_a_moved_comment_follows_it(self):
        comment = comments_service.create_comment(
            person_id=self.person_id,
            task_id=str(self.task.id),
            task_status_id=str(self.task_status.id),
            text="wrong task type",
        )

        comments_service.move_comment_to_task(
            comment["id"], str(self.target_task.id)
        )

        self.assertEqual(
            [
                str(news.task_id)
                for news in News.query.filter_by(comment_id=comment["id"])
            ],
            [str(self.target_task.id)],
        )

    def test_a_moved_comment_is_announced_on_both_tasks(self):
        comment = self.comment("wrong task type")
        removed = self.capture_events("comment:delete")
        added = self.capture_events("comment:new")

        comments_service.move_comment_to_task(
            comment["id"], str(self.target_task.id)
        )

        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["task_id"], str(self.target_task.id))

    def test_a_moved_comment_names_the_task_it_leaves(self):
        # Kitsu refreshes the last comment of the task the deletion names.
        comment = self.comment("wrong task type")
        removed = self.capture_events("comment:delete")

        comments_service.move_comment_to_task(
            comment["id"], str(self.target_task.id)
        )

        self.assertEqual(
            [event["task_id"] for event in removed], [comment["object_id"]]
        )

    def test_a_moved_comment_names_its_author_and_client_flag(self):
        # A client may read only some comments: from the author and the
        # client flag, Kitsu skips reloading the others.
        comment = self.comment(
            "for the client", person_id=self.person_id, for_client=True
        )
        added = self.capture_events("comment:new")

        comments_service.move_comment_to_task(
            comment["id"], str(self.target_task.id)
        )

        self.assertEqual(
            [(event["person_id"], event["for_client"]) for event in added],
            [(self.person_id, True)],
        )

    def test_a_comment_only_moves_inside_its_own_entity(self):
        other_task = self.generate_fixture_task(name="on the asset")
        comment = self.comment("wrong task type")

        for label, target_id in [
            ("same task", str(self.task.id)),
            ("another entity", str(other_task.id)),
        ]:
            with self.subTest(label=label):
                self.assertRaises(
                    exception.WrongParameterException,
                    comments_service.move_comment_to_task,
                    comment["id"],
                    target_id,
                )

    def test_a_comment_carrying_a_preview_does_not_move(self):
        """
        A preview revision belongs to the task it was published on: the
        comment showing it cannot leave without it.
        """
        comment = self.comment("with a preview")
        comments_service.add_preview_file_to_comment(
            comment["id"], self.user["id"], str(self.task.id)
        )

        self.assertRaises(
            exception.WrongParameterException,
            comments_service.move_comment_to_task,
            comment["id"],
            str(self.target_task.id),
        )

    def test_a_comment_moved_on_a_concept_stays_out_of_the_news_stream(self):
        concept = concepts_service.create_concept(self.project_id, "a concept")
        concept_task = self.generate_fixture_task(
            name="concept task", entity_id=concept["id"]
        )
        target_task = self.generate_fixture_task(
            name="concept target", entity_id=concept["id"]
        )
        comment = self.comment("wrong task", task_id=concept_task.id)

        moved = comments_service.move_comment_to_task(
            comment["id"], str(target_task.id)
        )

        self.assertEqual(moved["object_id"], str(target_task.id))
        self.assertEqual(
            News.query.filter_by(comment_id=comment["id"]).count(), 0
        )


class PreviewFileServiceTestCase(PreviewFileTestCase):
    def _write_temp_movie(self, size=1024):
        """
        Create a non-empty temp file standing in for a movie.
        """
        tmp = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        tmp.write(b"\x00" * size)
        tmp.close()
        self.addCleanup(
            lambda: os.path.exists(tmp.name) and os.remove(tmp.name)
        )
        return tmp.name

    def test_copying_a_movie_preview_carries_the_source_along(self):
        """
        A preview file whose normalization was skipped only holds a source
        movie: leaving that prefix out would copy a preview with no movie.
        """
        original = self.generate_fixture_preview_file(name="original")
        target = self.generate_fixture_preview_file(name="target")
        original_id = str(original.id)
        target_id = str(target.id)
        source_path = file_store.get_local_movie_path("source", original_id)
        os.makedirs(os.path.dirname(source_path), exist_ok=True)
        with open(source_path, "wb") as movie_file:
            movie_file.write(b"\x00" * 512)

        comments_service.copy_preview_file_in_another_one(
            original_id, target_id
        )

        self.assertTrue(
            os.path.exists(
                file_store.get_local_movie_path("source", target_id)
            )
        )

    def test_copying_into_a_preview_reaches_the_memoized_news(self):
        """
        A copy ends like an upload: the feeds load the news of the comment
        again, which the cache must not answer with the preview as it was.
        """
        original = self.generate_fixture_preview_file(name="original")
        source_path = file_store.get_local_movie_path(
            "source", str(original.id)
        )
        os.makedirs(os.path.dirname(source_path), exist_ok=True)
        with open(source_path, "wb") as movie_file:
            movie_file.write(b"\x00" * 512)
        comment = comments_service.new_comment(
            self.task.id, self.task.task_status_id, self.user_id, "c"
        )
        news = news_service.create_news_for_task_and_comment(
            self.task.serialize(), comment
        )
        target = comments_service.add_preview_file_to_comment(
            comment["id"], self.user_id, str(self.task.id)
        )
        news_service.get_news(self.project_id, news["id"])

        comments_service.copy_preview_file_in_another_one(
            str(original.id), target["id"]
        )

        single_news = news_service.get_news(self.project_id, news["id"])
        self.assertEqual(
            [
                entry["status"]
                for entry in single_news["data"][0]["preview_files"]
            ],
            ["ready"],
        )

    def store(self, get_local_path, prefix, preview_file_id):
        file_path = get_local_path(prefix, preview_file_id)
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, "wb") as stored_file:
            stored_file.write(b"\x00" * 512)

    def an_original_and_a_target(self, extension):
        original = self.generate_fixture_preview_file(name="original")
        original.update({"extension": extension})
        target = self.generate_fixture_preview_file(name="target")
        return str(original.id), str(target.id)

    def test_copying_a_picture_preview_copies_its_pictures_only(self):
        """
        A picture has no movie and no tiles: what the storage holds under
        these prefixes for the same id stays behind.
        """
        original_id, target_id = self.an_original_and_a_target("png")
        self.store(file_store.get_local_picture_path, "original", original_id)
        self.store(file_store.get_local_picture_path, "tiles", original_id)
        self.store(file_store.get_local_movie_path, "source", original_id)

        comments_service.copy_preview_file_in_another_one(
            original_id, target_id
        )

        self.assertEqual(
            list(states_service.get_file_states(target_id)),
            ["pictures/original"],
        )
        self.assertNotIn(
            files_service.MOVIE_PREFIXES_KEY,
            PreviewFile.get(target_id).data or {},
        )

    def test_copying_a_document_preview_copies_its_file(self):
        original_id, target_id = self.an_original_and_a_target("pdf")
        self.store(file_store.get_local_file_path, "previews", original_id)

        comments_service.copy_preview_file_in_another_one(
            original_id, target_id
        )

        self.assertTrue(
            os.path.exists(
                file_store.get_local_file_path("previews", target_id)
            )
        )
        self.assertEqual(
            list(states_service.get_file_states(target_id)),
            ["files/previews"],
        )


class PreviewFileWritesRecordStatesTestCase(PreviewFileTestCase):
    def setUp(self):
        super().setUp()
        self.preview_file = self.generate_fixture_preview_file()
        self.preview_file_id = str(self.preview_file.id)

    def states(self):
        return {
            key: value["state"]
            for key, value in states_service.get_file_states(
                self.preview_file_id
            ).items()
        }

    def test_copy_records_the_copied_files(self):
        target = self.generate_fixture_preview_file(revision=2)
        with patch.object(
            preview_files_service,
            "copy_preview_file_on_storage",
            side_effect=lambda _b, _p, _e, _c, prefix, *_: prefix != "source",
        ):
            comments_service.copy_preview_file_in_another_one(
                self.preview_file_id, str(target.id)
            )
        states = states_service.get_file_states(target.id)
        self.assertEqual(states["movies/lowdef"]["state"], "ok")
        self.assertEqual(states["pictures/tiles"]["state"], "ok")
        self.assertNotIn("movies/source", states)

    def test_a_copy_names_the_task_of_its_comment(self):
        # Kitsu reloads an updated comment from the comments of its task:
        # without the task, only a side panel showing the comment can.
        target = self.generate_fixture_preview_file(revision=2)
        comment = Comment.get(self.generate_fixture_comment()["id"])
        comment.previews = [target]
        comment.save()
        updates = self.capture_events("comment:update")

        with patch.object(
            preview_files_service,
            "copy_preview_file_on_storage",
            side_effect=lambda _b, _p, _e, _c, prefix, *_: prefix != "source",
        ):
            comments_service.copy_preview_file_in_another_one(
                self.preview_file_id, str(target.id)
            )

        self.assertEqual(
            [update["task_id"] for update in updates], [str(self.task.id)]
        )

    def test_a_copy_names_its_comment_author_and_client_flag(self):
        # A client may read only some comments: from the author and the
        # client flag, Kitsu skips reloading the others. Someone other
        # than the author made the previews.
        target = self.generate_fixture_preview_file(revision=2)
        comment = Comment.get(
            self.generate_fixture_comment(person=self.user)["id"]
        )
        comment.previews = [target]
        comment.for_client = True
        comment.save()
        updates = self.capture_events("comment:update")

        with patch.object(
            preview_files_service,
            "copy_preview_file_on_storage",
            side_effect=lambda _b, _p, _e, _c, prefix, *_: prefix != "source",
        ):
            comments_service.copy_preview_file_in_another_one(
                self.preview_file_id, str(target.id)
            )

        self.assertEqual(
            [(event["person_id"], event["for_client"]) for event in updates],
            [(self.user_id, True)],
        )


class CommentReaderTestCase(TaskTestCase):
    def test_get_comments_by_role(self):
        """
        An artist does not read what a client wrote, and a client only reads
        what is meant for clients or written by another client.
        """
        self.generate_fixture_user_client()
        self.generate_fixture_comment()
        self.generate_fixture_comment()
        self.generate_fixture_comment(person=self.user_client)
        self.generate_fixture_comment()

        self.assertEqual(
            len(comments_service.get_comments(self.task_id, is_manager=True)),
            4,
        )
        self.assertEqual(
            len(comments_service.get_comments(self.task_id, is_manager=False)),
            3,
        )

        self.assertEqual(len(self.client_comments(self.user_client)), 1)

    def client_comments(self, client):
        with mock.patch.object(
            persons_service, "get_current_user", return_value=client
        ):
            return comments_service.get_comments(self.task_id, is_client=True)

    def test_a_client_reads_the_comments_of_the_clients_of_the_project(self):
        """
        The role on the project tells who is a client, not the global role.
        """
        self.generate_fixture_user_client()
        promoted = Person.create(
            first_name="Jane",
            last_name="Promoted",
            role="client",
            email="jane.promoted@example.com",
        ).serialize()
        demoted = self.generate_fixture_user_cg_artist()
        for person, role in [(promoted, "supervisor"), (demoted, "client")]:
            projects_service.add_team_member(
                self.project_id, person["id"], role=role
            )
        self.generate_fixture_comment(person=promoted)
        comment_id = self.generate_fixture_comment(person=demoted)["id"]

        self.assertEqual(
            [
                comment["id"]
                for comment in self.client_comments(self.user_client)
            ],
            [comment_id],
        )

    def test_a_studio_comment_with_previews_reaches_a_client_blank(self):
        """
        A client sees the previews of a studio comment, not what the studio
        wrote around them.
        """
        self.generate_fixture_user_client()
        comment_id = self.generate_fixture_comment()["id"]
        comments_service.add_preview_file_to_comment(
            comment_id, self.person_id, self.task_id
        )

        comments = self.client_comments(self.user_client)

        self.assertEqual([comment["id"] for comment in comments], [comment_id])
        self.assertEqual(comments[0]["text"], "")
        self.assertEqual(len(comments[0]["previews"]), 1)

    def test_an_isolated_client_reads_only_their_own_comments(self):
        self.generate_fixture_user_client()
        other_client = Person.create(
            first_name="Jane",
            last_name="Client",
            role="client",
            email="jane.client@example.com",
        ).serialize()
        own_id = self.generate_fixture_comment(person=self.user_client)["id"]
        other_id = self.generate_fixture_comment(person=other_client)["id"]
        self.assertEqual(
            {
                comment["id"]
                for comment in self.client_comments(self.user_client)
            },
            {own_id, other_id},
        )

        projects_service.update_project(
            self.project_id, {"is_clients_isolated": True}
        )

        self.assertEqual(
            [
                comment["id"]
                for comment in self.client_comments(self.user_client)
            ],
            [own_id],
        )

    def test_a_rejected_preview_is_kept_from_a_client(self):
        self.generate_fixture_user_client()
        comment_id = self.generate_fixture_comment()["id"]
        Comment.get(comment_id).update({"for_client": True})
        preview_file = comments_service.add_preview_file_to_comment(
            comment_id, self.person_id, self.task_id
        )
        PreviewFile.get(preview_file["id"]).update(
            {"validation_status": "rejected"}
        )

        studio_comments = comments_service.get_comments(
            self.task_id, is_manager=True
        )
        self.assertEqual(len(studio_comments[0]["previews"]), 1)
        client_comments = self.client_comments(self.user_client)
        self.assertEqual([c["id"] for c in client_comments], [comment_id])
        self.assertEqual(client_comments[0]["previews"], [])

    def test_project_comments_cost_the_same_whatever_their_number(self):
        """
        Each comment is serialized with its relations: loaded one comment
        at a time, they cost five queries per comment.
        """
        self.generate_fixture_comment()
        with self.collect_statements() as statements:
            comments_service.get_comments_for_project(self.project_id)
        one_comment = len(statements)

        for _ in range(5):
            self.generate_fixture_comment()
        with self.collect_statements() as statements:
            comments = comments_service.get_comments_for_project(
                self.project_id
            )

        self.assertEqual(len(comments), 6)
        self.assertEqual(len(statements), one_comment)

    def test_project_comments_carry_the_ids_of_their_relations(self):
        """
        Same payload as a comment serialized with its relations.
        """
        comment_id = self.generate_fixture_comment()["id"]
        comment = Comment.get(comment_id)
        comment.mentions = [Person.get(self.person_id)]
        comment.acknowledgements = [Person.get(self.person_id)]
        comment.department_mentions = [self.department]
        comment.save()
        comments_service.add_preview_file_to_comment(
            comment_id, self.person_id, self.task_id
        )
        AttachmentFile.create(
            name="ref", extension="png", size=1, comment_id=comment_id
        )

        (listed,) = comments_service.get_comments_for_project(self.project_id)

        expected = Comment.get(comment_id).serialize(relations=True)
        self.assertEqual(listed, expected)
        for attr in ("previews", "mentions", "attachment_files"):
            self.assertEqual(len(listed[attr]), 1)

    def test_project_comments_without_the_ones_of_the_clients(self):
        client = self.generate_fixture_user_client()
        projects_service.add_team_member(self.project_id, client["id"])
        self.generate_fixture_comment(person=client)
        comment_id = self.generate_fixture_comment()["id"]
        comments_service.reply_comment(comment_id, "Studio", self.person_id)
        reply = comments_service.reply_comment(
            comment_id, "Client", client["id"]
        )
        kept = AttachmentFile.create(
            name="ref", extension="png", comment_id=comment_id
        )
        AttachmentFile.create(
            name="client",
            extension="png",
            comment_id=comment_id,
            reply_id=reply["id"],
        )

        self.assertEqual(
            len(comments_service.get_comments_for_project(self.project_id)), 2
        )
        (listed,) = comments_service.get_comments_for_project(
            self.project_id, with_clients=False
        )
        self.assertEqual(listed["id"], comment_id)
        self.assertEqual(
            [reply["text"] for reply in listed["replies"]], ["Studio"]
        )
        self.assertEqual(listed["attachment_files"], [str(kept.id)])

    def test_a_preview_added_to_a_comment_takes_the_task_lock(self):
        # The next revision and position are read then written: two
        # uploads at once on the same task would pick the same ones.
        comment_id = self.generate_fixture_comment()["id"]
        with mock.patch.object(
            redis_lock, "with_lock", wraps=redis_lock.with_lock
        ) as with_lock:
            comments_service.add_preview_file_to_comment(
                comment_id, self.person_id, self.task_id
            )
        with_lock.assert_called_once_with(
            f"preview_revision_lock:{self.task_id}"
        )

    def test_a_preview_is_refused_without_the_task_lock(self):
        comment_id = self.generate_fixture_comment()["id"]
        with mock.patch.object(redis_lock, "with_lock") as with_lock:
            with_lock.return_value.__enter__.return_value = False
            self.assertRaises(
                PreviewRevisionLockTimeoutException,
                comments_service.add_preview_file_to_comment,
                comment_id,
                self.person_id,
                self.task_id,
            )
        self.assertEqual(Comment.get(comment_id).previews, [])

    def test_a_preview_added_to_a_comment_drops_its_cache(self):
        # The comment is read through a memoized serialization, and the
        # comment:update event emitted right after the upload makes every
        # client refetch: without the drop they all cache a comment with no
        # preview on it.
        comment_id = self.generate_fixture_comment()["id"]
        comments_service.get_comment(comment_id, relations=True)

        preview_file = comments_service.add_preview_file_to_comment(
            comment_id, self.person_id, self.task_id
        )

        comment = comments_service.get_comment(comment_id, relations=True)
        self.assertEqual(comment["previews"], [preview_file["id"]])

    def test_a_preview_added_to_a_comment_names_its_task(self):
        # Kitsu reloads an updated comment from the comments of its task:
        # without the task, only a side panel showing the comment can.
        comment_id = self.generate_fixture_comment()["id"]
        updates = self.capture_events("comment:update")

        comments_service.add_preview_file_to_comment(
            comment_id, self.person_id, self.task_id
        )

        self.assertEqual(
            [update["task_id"] for update in updates], [str(self.task_id)]
        )

    def test_a_preview_added_names_its_comment_author_and_client_flag(self):
        # A client may read only some comments: from the author and the
        # client flag, Kitsu skips reloading the others. Someone other
        # than the author adds the preview.
        comment_id = self.generate_fixture_comment(person=self.user)["id"]
        Comment.get(comment_id).update({"for_client": True})
        updates = self.capture_events("comment:update")

        comments_service.add_preview_file_to_comment(
            comment_id, self.person_id, self.task_id
        )

        self.assertEqual(
            [(event["person_id"], event["for_client"]) for event in updates],
            [(self.user["id"], True)],
        )

    def test_a_malformed_comment_id_is_not_found(self):
        self.assertRaises(
            exception.CommentNotFoundException,
            comments_service.get_comment_raw,
            "not-a-uuid",
        )


class ClientCommentReadTestCase(ClientCommentTestCase):
    """
    What get_comments gives a client of a comment: its author, its editor
    and the authors of its replies.
    """

    def test_comments_list_embeds_author_full_name(self):
        comments = comments_service.get_comments(str(self.task.id))
        self.assertEqual(comments[0]["person"]["full_name"], "John Did")
        self.assertEqual(comments[0]["person"]["role"], "admin")

    def test_reply_author_shown_to_client(self):
        """
        A studio replier is named to the client, like the comment author.
        """
        self.put_the_client_in_the_team()
        comment = self.comment_for_client()
        comments_service.reply_comment(
            comment["id"], "Studio reply", person_id=str(self.user["id"])
        )

        self.log_in_client()
        comments = comments_service.get_comments(
            str(self.task.id), is_client=True
        )
        target = next(c for c in comments if c["id"] == comment["id"])
        replier = target["replies"][0]["person"]
        self.assertEqual(replier["id"], str(self.user["id"]))
        self.assertEqual(replier["full_name"], "John Did")

    def test_comment_author_shown_to_client_in_list(self):
        """
        The comment list embeds a studio author for a client too.
        """
        self.put_the_client_in_the_team()
        comment = self.comment_for_client()

        self.log_in_client()
        comments = comments_service.get_comments(
            str(self.task.id), is_client=True
        )
        target = next(c for c in comments if c["id"] == comment["id"])
        self.assertTrue(target["for_client"])
        self.assertEqual(target["text"], "Visible to client")
        self.assertEqual(target["person"]["id"], str(self.user["id"]))
        self.assertEqual(target["person"]["full_name"], "John Did")

    def test_client_author_embedded_for_client_in_list(self):
        """
        A client's own comment must keep its embedded author so it renders
        with a name and avatar.
        """
        client_id = str(self.put_the_client_in_the_team().id)

        self.log_in_client()
        comment = self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "Client question",
            },
        )
        comments = comments_service.get_comments(
            str(self.task.id), is_client=True
        )
        target = next(c for c in comments if c["id"] == comment["id"])
        self.assertEqual(target["person"]["id"], client_id)
        self.assertEqual(target["person"]["role"], "client")

    def test_editor_shown_to_client_in_list(self):
        """
        A studio editor stays in the comment list of a client, like the
        author.
        """
        self.put_the_client_in_the_team()
        comment = self.comment_for_client()
        comment_model = Comment.get(comment["id"])
        comment_model.editor_id = self.person.id
        comment_model.save()

        self.log_in_client()
        comments = comments_service.get_comments(
            str(self.task.id), is_client=True
        )
        target = next(c for c in comments if c["id"] == comment["id"])
        self.assertEqual(target["editor"]["id"], str(self.person.id))
        self.assertEqual(target["editor_id"], str(self.person.id))

    def test_client_editor_kept_in_list(self):
        """
        A client editor stays visible, mirroring the author behavior.
        """
        client_id = str(self.put_the_client_in_the_team().id)
        comment = self.comment_for_client()
        comment_model = Comment.get(comment["id"])
        comment_model.editor_id = client_id
        comment_model.save()

        self.log_in_client()
        comments = comments_service.get_comments(
            str(self.task.id), is_client=True
        )
        target = next(c for c in comments if c["id"] == comment["id"])
        self.assertEqual(target["editor"]["id"], client_id)
        self.assertEqual(target["editor"]["role"], "client")

    def test_comment_without_for_client_hidden_from_client(self):
        """
        A manager-authored comment without for_client stays hidden from
        clients (default behavior preserved).
        """
        self.put_the_client_in_the_team()
        self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {
                "task_status_id": str(self.task_status.id),
                "comment": "Internal only",
            },
        )

        self.log_in_client()
        comments = comments_service.get_comments(
            str(self.task.id), is_client=True
        )
        texts = [c["text"] for c in comments]
        self.assertNotIn("Internal only", texts)


class MoveCommentFollowersTestCase(CommentTestCase):
    """
    The notifications and the task statuses that follow a moved comment.
    """

    def test_move_comment_rebuilds_notifications(self):
        self.generate_fixture_user_manager()
        self.generate_fixture_user_cg_artist()
        cg_person = Person.get(self.user_cg_artist["id"])
        self.project.team = [
            cg_person,
            self.person,
            Person.get(self.user["id"]),
        ]
        self.project.save()
        sibling = self.make_sibling_task()
        sibling.assignees = [cg_person]
        sibling.save()

        Notification.delete_all_by(comment_id=self.comment["id"])
        Notification.create(
            person_id=self.person.id,
            author_id=self.user["id"],
            comment_id=self.comment["id"],
            task_id=self.task.id,
            type="comment",
        )
        self.post(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{self.comment['id']}/move",
            {"target_task_id": str(sibling.id)},
            200,
        )
        notifications = Notification.get_all_by(comment_id=self.comment["id"])
        recipient_ids = {str(n.person_id) for n in notifications}
        task_ids = {str(n.task_id) for n in notifications}
        self.assertIn(self.user_cg_artist["id"], recipient_ids)
        self.assertEqual(task_ids, {str(sibling.id)})

    def test_move_comment_resets_task_status_on_both_tasks(self):
        self.generate_fixture_task_status_wip()
        sibling = self.make_sibling_task()
        source_initial_status = self.task.task_status_id
        wip_comment = comments_service.new_comment(
            self.task.id,
            self.task_status_wip.id,
            self.user["id"],
            "wip note posted on the wrong task",
        )
        self.post(
            f"/actions/tasks/{self.task.id}"
            f"/comments/{wip_comment['id']}/move",
            {"target_task_id": str(sibling.id)},
            200,
        )
        source_after = tasks_service.get_task(str(self.task.id))
        target_after = tasks_service.get_task(str(sibling.id))
        self.assertEqual(
            source_after["task_status_id"], str(source_initial_status)
        )
        self.assertEqual(
            target_after["task_status_id"], str(self.task_status_wip.id)
        )
