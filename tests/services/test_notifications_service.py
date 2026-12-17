from unittest.mock import patch

from sqlalchemy import event

from tests.services.cases import NotificationsTestCase, UserContextTestCase
from zou.app import db
from zou.app.exceptions import (
    NotificationNotFoundException,
    WrongParameterException,
)
from zou.app.models.notification import Notification
from zou.app.models.person import Person
from zou.app.services import (
    comments_service,
    emails_service,
    notifications_service,
    projects_service,
    subscriptions_service,
    tasks_service,
    user_service,
)

UNKNOWN = "00000000-0000-0000-0000-000000000000"


class NotificationRecipientTestCase(NotificationsTestCase):
    """
    Who hears about a comment: the assignees, whoever subscribed to the
    task or to its sequence, and whoever already replied.
    """

    def test_get_notification_recipients(self):
        self.assertEqual(
            notifications_service.get_notification_recipients(self.task_dict),
            {self.assignee_id},
        )

    def test_a_person_who_replied_is_a_recipient(self):
        replies = [{"person_id": self.outsider_id}]
        self.assertEqual(
            notifications_service.get_notification_recipients(
                self.task_dict, replies
            ),
            {self.assignee_id, self.outsider_id},
        )

    def test_a_task_subscriber_is_a_recipient(self):
        subscriptions_service.subscribe_to_task(
            self.outsider_id, self.task_dict["id"]
        )
        self.assertIn(
            self.outsider_id,
            notifications_service.get_notification_recipients(self.task_dict),
        )

    def test_a_sequence_subscriber_is_a_recipient(self):
        subscriptions_service.subscribe_to_sequence(
            self.outsider_id,
            self.sequence_dict["id"],
            self.task_type_dict["id"],
        )
        self.assertIn(
            self.outsider_id,
            notifications_service.get_notification_recipients(self.task_dict),
        )

    def test_a_sequence_subscription_is_read_per_task_type(self):
        """
        Subscribing to the animation of a sequence says nothing about its
        layout.
        """
        subscriptions_service.subscribe_to_sequence(
            self.outsider_id,
            self.sequence_dict["id"],
            str(self.task_type_layout.id),
        )
        self.assertNotIn(
            self.outsider_id,
            notifications_service.get_notification_recipients(self.task_dict),
        )


class CommentNotificationTestCase(NotificationsTestCase):
    """
    What a comment, a reply and a mention raise.
    """

    def test_create_notification(self):
        notification = notifications_service.create_notification(
            self.assignee_id,
            comment_id=self.comment["id"],
            author_id=self.comment["person_id"],
            task_id=self.comment["object_id"],
        )
        self.assertIsNotNone(Notification.get(notification["id"]))

    def test_create_notifications_for_task_and_comment(self):
        notifications_service.create_notifications_for_task_and_comment(
            self.task_dict, self.comment
        )
        self.assertEqual(self.kinds(), [("comment", self.assignee_id)])
        self.assertEqual(
            str(Notification.get_all()[0].author_id), self.admin_id
        )

    def test_the_notifications_of_a_comment_take_one_commit(self):
        self.task.assignees.append(Person.get(self.outsider_id))
        self.task.save()
        task = self.task.serialize(relations=True)

        with patch.object(
            db.session, "commit", wraps=db.session.commit
        ) as commit:
            notifications_service.create_notifications_for_task_and_comment(
                task, self.comment
            )

        self.assertEqual(len(self.kinds()), 2)
        self.assertEqual(commit.call_count, 1)

    def test_the_author_of_a_comment_is_not_notified_of_it(self):
        """
        The admin is the author here, and is also a recipient through the
        assignation once assigned.
        """
        self.task.assignees.append(Person.get(self.admin_id))
        self.task.save()
        notifications_service.create_notifications_for_task_and_comment(
            self.task.serialize(relations=True), self.comment
        )
        self.assertEqual(self.kinds(), [("comment", self.assignee_id)])

    def test_create_notifications_for_task_and_comment_with_mentions(self):
        self.comment["mentions"] = [self.outsider_id]
        notifications_service.create_notifications_for_task_and_comment(
            self.task_dict, self.comment
        )
        self.assertEqual(
            self.kinds(),
            sorted(
                [
                    ("comment", self.assignee_id),
                    ("mention", self.outsider_id),
                ]
            ),
        )

    def test_a_mention_of_a_department(self):
        """
        Mentioning a department reaches its members who are on the
        production, and leaves the comment dict alone: it may come
        straight from the cache.
        """
        assignee = Person.get(self.assignee_id)
        assignee.departments.append(self.department)
        assignee.save()
        projects_service.add_team_member(
            str(self.project.id), self.assignee_id
        )
        comment = {
            "mentions": [],
            "department_mentions": [str(self.department.id)],
        }

        result = notifications_service.get_mentioned_people(
            str(self.project.id), comment
        )

        self.assertEqual(result, {self.assignee_id})
        self.assertEqual(comment["mentions"], [])

        # Also named: still one mention.
        result = notifications_service.get_mentioned_people(
            str(self.project.id), {**comment, "mentions": [self.assignee_id]}
        )
        self.assertEqual(result, {self.assignee_id})

    def test_a_mention_of_someone_by_name(self):
        result = notifications_service.get_mentioned_people(
            str(self.project.id),
            {"mentions": [self.assignee_id], "department_mentions": []},
        )
        self.assertEqual(result, {self.assignee_id})

    def test_create_notifications_for_task_and_reply(self):
        """
        A reply notifies the same people as the comment did, plus the
        author of the comment being replied to.
        """
        reply = comments_service.reply_comment(
            self.comment["id"], "a reply", person_id=self.outsider_id
        )
        self.assertEqual(
            self.kinds(),
            sorted(
                [
                    ("reply", self.assignee_id),
                    ("reply", self.admin_id),
                ]
            ),
        )
        self.assertEqual(str(Notification.get_all()[0].reply_id), reply["id"])

    def test_the_author_of_a_reply_is_not_notified_of_it(self):
        comments_service.reply_comment(
            self.comment["id"], "a reply", person_id=self.assignee_id
        )
        self.assertEqual(self.kinds(), [("reply", self.admin_id)])

    def test_a_mention_inside_a_reply(self):
        with patch.object(
            comments_service,
            "get_comment_mention_ids",
            return_value=[self.outsider_id],
        ):
            comments_service.reply_comment(
                self.comment["id"], "a reply", person_id=self.assignee_id
            )
        # Being mentioned in a reply is not the same as taking part in the
        # thread: the mentioned person hears about the mention only.
        self.assertEqual(
            self.kinds(),
            sorted(
                [
                    ("reply", self.admin_id),
                    ("reply-mention", self.outsider_id),
                ]
            ),
        )

    def reset_after_edit(
        self, editor_id, named_before=(), departments_before=()
    ):
        """
        Align the mention notifications of self.comment after an edit made by
        editor_id. Before the edit, its text named the people of named_before
        and the departments of departments_before.
        """
        return notifications_service.reset_notifications_for_mentions(
            self.comment,
            editor_id,
            {
                "mentions": list(named_before),
                "department_mentions": list(departments_before),
            },
        )

    def test_reset_notifications_for_mentions(self):
        """
        Editing a comment rebuilds the notifications its mentions raised,
        against the mentions it now carries.
        """
        self.comment["mentions"] = [self.outsider_id]
        notifications_service.create_notifications_for_task_and_comment(
            self.task_dict, self.comment
        )

        self.comment["mentions"] = [self.assignee_id]
        self.reset_after_edit(self.admin_id, named_before=[self.outsider_id])

        self.assertEqual(
            self.kinds(),
            sorted(
                [
                    ("comment", self.assignee_id),
                    ("mention", self.assignee_id),
                ]
            ),
        )

    def test_reset_notifications_for_mentions_keeps_the_replies(self):
        """
        A reply raises a notification of its own, tied to the comment it
        answers. Editing that comment used to wipe it, and nothing here
        recreates one: the reader simply lost it. Replies clean up after
        themselves when they are deleted.
        """
        comments_service.reply_comment(
            self.comment["id"], "a reply", person_id=self.assignee_id
        )
        comment = comments_service.get_comment(
            self.comment["id"], relations=True
        )

        notifications_service.reset_notifications_for_mentions(
            comment, self.admin_id, comment
        )

        self.assertEqual(self.kinds(), [("reply", self.admin_id)])

    def test_a_person_still_mentioned_keeps_the_notification(self):
        """
        An edit of the text that still names a person has nothing new for
        them: the notification stays as it is, read status included, with no
        event and no email.
        """
        self.comment["mentions"] = [self.outsider_id]
        notifications_service.create_notifications_for_task_and_comment(
            self.task_dict, self.comment
        )
        mention = Notification.get_by(type="mention")
        mention_id = mention.id
        mention.update({"read": True})
        created = self.capture_events("notification:new")

        with patch.object(
            notifications_service.emails_service,
            "send_mention_notification",
        ) as send_email:
            self.reset_after_edit(
                self.admin_id, named_before=[self.outsider_id]
            )

        mention = Notification.get_by(type="mention")
        self.assertEqual(mention.id, mention_id)
        self.assertTrue(mention.read)
        self.assertEqual(created, [])
        send_email.assert_not_called()

    def test_only_a_person_newly_mentioned_hears_of_an_edit(self):
        self.comment["mentions"] = [self.outsider_id]
        notifications_service.create_notifications_for_task_and_comment(
            self.task_dict, self.comment
        )
        created = self.capture_events("notification:new")

        self.comment["mentions"] = [self.outsider_id, self.assignee_id]
        with patch.object(
            notifications_service.emails_service,
            "send_mention_notification",
        ) as send_email:
            self.reset_after_edit(
                self.admin_id, named_before=[self.outsider_id]
            )

        self.assertEqual(
            self.kinds(),
            sorted(
                [
                    ("comment", self.assignee_id),
                    ("mention", self.assignee_id),
                    ("mention", self.outsider_id),
                ]
            ),
        )
        self.assertEqual(
            [event["person_id"] for event in created], [self.assignee_id]
        )
        self.assertEqual(
            [call.args[0] for call in send_email.call_args_list],
            [self.assignee_id],
        )

    def test_an_author_naming_themselves_in_an_edit_is_not_notified(self):
        self.comment["mentions"] = [self.admin_id]

        self.reset_after_edit(self.admin_id)

        self.assertEqual(self.kinds(), [])

    def test_the_author_of_a_comment_hears_of_a_mention_added_by_someone_else(
        self,
    ):
        self.comment["mentions"] = [self.admin_id]

        self.reset_after_edit(self.assignee_id)

        self.assertEqual(self.kinds(), [("mention", self.admin_id)])

    def test_the_person_making_the_edit_is_not_notified_of_it(self):
        self.comment["mentions"] = [self.outsider_id]

        self.reset_after_edit(self.outsider_id)

        self.assertEqual(self.kinds(), [])

    def test_the_person_making_the_edit_keeps_a_mention_they_already_had(self):
        """
        A manager fixing a typo in a comment that names them is still
        mentioned.
        """
        self.comment["mentions"] = [self.outsider_id]
        notifications_service.create_notifications_for_task_and_comment(
            self.task_dict, self.comment
        )
        mention_id = Notification.get_by(type="mention").id

        self.reset_after_edit(
            self.outsider_id, named_before=[self.outsider_id]
        )

        self.assertEqual(Notification.get_by(type="mention").id, mention_id)

    def test_a_person_the_text_named_before_the_edit_is_not_notified_again(
        self,
    ):
        """
        Still named but without a notification: the author of the comment, an
        editor who named themselves, or a row the cleanup of old data removed.
        The edit is nothing new for them.
        """
        self.comment["mentions"] = [self.outsider_id]

        self.reset_after_edit(
            self.assignee_id, named_before=[self.outsider_id]
        )

        self.assertEqual(self.kinds(), [])

    def test_an_author_named_by_their_department_hears_nothing_of_an_edit(
        self,
    ):
        admin = Person.get(self.admin_id)
        admin.departments.append(self.department)
        admin.save()
        projects_service.add_team_member(str(self.project.id), self.admin_id)
        self.comment["department_mentions"] = [str(self.department.id)]

        self.reset_after_edit(
            self.assignee_id, departments_before=[str(self.department.id)]
        )

        self.assertEqual(self.kinds(), [])

    def test_a_newly_mentioned_person_is_notified_at_the_date_of_the_edit(
        self,
    ):
        """
        It is news to them, whatever the age of the comment: dated like the
        comment, the entry would land among the old ones of their list.
        """
        self.comment["created_at"] = "2020-01-15T10:00:00"
        self.comment["mentions"] = [self.outsider_id]

        self.reset_after_edit(self.admin_id)

        mention = Notification.get_by(type="mention")
        self.assertGreater(mention.created_at.year, 2020)

    def test_a_person_mentioned_twice_gets_one_notification(self):
        assignee = Person.get(self.assignee_id)
        assignee.departments.append(self.department)
        assignee.save()
        projects_service.add_team_member(
            str(self.project.id), self.assignee_id
        )
        self.comment["mentions"] = [self.assignee_id]
        self.comment["department_mentions"] = [str(self.department.id)]

        self.reset_after_edit(self.admin_id)

        self.assertEqual(self.kinds(), [("mention", self.assignee_id)])

    def test_get_last_notifications(self):
        notifications_service.create_notification(
            self.assignee_id,
            comment_id=self.comment["id"],
            author_id=self.comment["person_id"],
            task_id=self.comment["object_id"],
            type="comment",
        )
        self.assertEqual(len(self.get_notifications()), 1)
        self.assertEqual(
            self.get_notifications("assignation"),
            [],
        )

    def test_get_notifications_for_project(self):
        """
        Paginated and scoped to the production the notified task belongs to.
        """
        author_id = self.comment["person_id"]
        notifications_service.create_notification(
            self.outsider_id,
            comment_id=self.comment["id"],
            author_id=author_id,
            task_id=self.task_dict["id"],
        )

        # A notification on a task of another production.
        self.generate_fixture_project_standard()
        other_task = self.generate_fixture_shot_task_standard()
        notifications_service.create_notification(
            self.outsider_id,
            author_id=author_id,
            task_id=str(other_task.id),
        )

        result = notifications_service.get_notifications_for_project(
            str(self.project.id)
        )

        # get_paginated_results answers a plain list until there is more
        # than one page of them.
        self.assertEqual(
            [notification["task_id"] for notification in result],
            [self.task_dict["id"]],
        )


class CommentVisibilityTestCase(NotificationsTestCase):
    """
    The bell blanks the text its reader may not read, a mail cannot: a
    recipient who may not read a comment keeps the notification and gets
    no mail.
    """

    def setUp(self):
        super().setUp()
        self.client_id = str(self.generate_fixture_user_client()["id"])
        projects_service.add_team_member(str(self.project.id), self.client_id)
        subscriptions_service.subscribe_to_task(
            self.client_id, str(self.task.id)
        )

    def a_comment(self, author_id, for_client=False):
        return comments_service.new_comment(
            self.task.id,
            self.task_status.id,
            author_id,
            "a note",
            for_client=for_client,
        )

    def mailed(self, kind, action, *args):
        """
        The people given action sends a mail of given kind to.
        """
        with patch.object(emails_service, f"send_{kind}_notification") as send:
            action(*args)
        return sorted(call.args[0] for call in send.call_args_list)

    def test_an_internal_comment_is_not_mailed_to_a_client(self):
        mailed = self.mailed(
            "comment",
            notifications_service.create_notifications_for_task_and_comment,
            self.task_dict,
            self.comment,
        )
        self.assertEqual(mailed, [self.assignee_id])
        self.assertIn(("comment", self.client_id), self.kinds())

    def test_a_comment_for_the_clients_is_mailed_to_them(self):
        mailed = self.mailed(
            "comment",
            notifications_service.create_notifications_for_task_and_comment,
            self.task_dict,
            self.a_comment(self.admin_id, for_client=True),
        )
        self.assertEqual(mailed, sorted([self.assignee_id, self.client_id]))

    def test_a_client_comment_is_not_mailed_to_an_artist(self):
        mailed = self.mailed(
            "comment",
            notifications_service.create_notifications_for_task_and_comment,
            self.task_dict,
            self.a_comment(self.client_id),
        )
        self.assertEqual(mailed, [])
        self.assertEqual(self.kinds(), [("comment", self.assignee_id)])

    def test_a_mention_in_an_internal_comment_is_not_mailed_to_a_client(self):
        self.comment["mentions"] = [self.client_id, self.outsider_id]
        mailed = self.mailed(
            "mention",
            notifications_service.create_notifications_for_task_and_comment,
            self.task_dict,
            self.comment,
        )
        self.assertEqual(mailed, [self.outsider_id])
        self.assertIn(("mention", self.client_id), self.kinds())

    def test_a_mention_added_to_an_internal_comment_is_not_mailed_to_a_client(
        self,
    ):
        self.comment["mentions"] = [self.client_id, self.outsider_id]
        mailed = self.mailed(
            "mention",
            notifications_service.reset_notifications_for_mentions,
            self.comment,
            self.admin_id,
            {"mentions": [], "department_mentions": []},
        )
        self.assertEqual(mailed, [self.outsider_id])

    def test_a_reply_to_an_internal_comment_is_not_mailed_to_a_client(self):
        mailed = self.mailed(
            "reply",
            comments_service.reply_comment,
            self.comment["id"],
            "a reply",
            self.outsider_id,
        )
        self.assertEqual(mailed, sorted([self.assignee_id, self.admin_id]))
        self.assertIn(("reply", self.client_id), self.kinds())

    def test_a_mention_in_a_reply_to_an_internal_comment_is_not_mailed_to_a_client(
        self,
    ):
        with patch.object(
            comments_service,
            "get_comment_mention_ids",
            return_value=[self.client_id, self.outsider_id],
        ):
            mailed = self.mailed(
                "mention",
                comments_service.reply_comment,
                self.comment["id"],
                "a reply",
                self.admin_id,
            )
        self.assertEqual(mailed, [self.outsider_id])
        self.assertIn(("reply-mention", self.client_id), self.kinds())

    def test_a_reply_to_their_own_comment_is_mailed_to_a_client(self):
        """
        The answer of the studio to a client: the artist on the task, who
        may not read the comment of the client, gets no mail.
        """
        comment = self.a_comment(self.client_id)
        mailed = self.mailed(
            "reply",
            comments_service.reply_comment,
            comment["id"],
            "a reply",
            self.admin_id,
        )
        self.assertEqual(mailed, [self.client_id])

    def test_a_reply_of_a_client_is_not_mailed_to_an_artist(self):
        comment = self.a_comment(self.admin_id, for_client=True)
        mailed = self.mailed(
            "reply",
            comments_service.reply_comment,
            comment["id"],
            "a reply",
            self.client_id,
        )
        self.assertEqual(mailed, [self.admin_id])
        self.assertIn(("reply", self.assignee_id), self.kinds())


class RecipientAccessTestCase(NotificationsTestCase):
    """
    Whatever made someone a recipient, nobody is told of a comment on a
    task the API refuses them.
    """

    def leave_team(self, person_id):
        projects_service.remove_team_member(str(self.project.id), person_id)

    def notified(self, comment=None):
        return sorted(
            notifications_service.create_notifications_for_task_and_comment(
                self.task_dict, comment or self.comment
            )
        )

    def test_a_subscriber_who_left_the_team_is_not_notified(self):
        subscriptions_service.subscribe_to_task(
            self.outsider_id, str(self.task.id)
        )
        self.assertEqual(
            self.notified(), sorted([self.assignee_id, self.outsider_id])
        )

        self.leave_team(self.outsider_id)
        self.assertEqual(self.notified(), [self.assignee_id])

    def test_a_vendor_hears_only_of_the_entities_they_work_on(self):
        vendor_id = str(self.generate_fixture_user_vendor()["id"])
        projects_service.add_team_member(str(self.project.id), vendor_id)
        subscriptions_service.subscribe_to_task(vendor_id, str(self.task.id))
        self.assertEqual(self.notified(), [self.assignee_id])

        tasks_service.assign_task(self.task.id, vendor_id)
        self.assertEqual(
            self.notified(), sorted([self.assignee_id, vendor_id])
        )

    def test_a_mentioned_person_who_left_the_team_is_not_notified(self):
        self.comment["mentions"] = [self.outsider_id]
        self.leave_team(self.outsider_id)
        self.notified()
        self.assertEqual(self.kinds(), [("comment", self.assignee_id)])

    def test_the_author_of_a_comment_who_left_the_team_hears_of_no_reply(
        self,
    ):
        comment = comments_service.new_comment(
            self.task.id, self.task_status.id, self.outsider_id, "a note"
        )
        self.leave_team(self.outsider_id)
        comments_service.reply_comment(
            comment["id"], "a reply", person_id=self.assignee_id
        )
        self.assertEqual(self.kinds(), [])


class AssignationNotificationTestCase(NotificationsTestCase):
    """
    What being handed a task raises.
    """

    def test_create_assignation_notification(self):
        notifications_service.create_assignation_notification(
            self.task_dict["id"], self.outsider_id
        )
        self.assertEqual(self.kinds(), [("assignation", self.outsider_id)])
        self.assertEqual(
            str(Notification.get_all()[0].author_id),
            self.task_dict["assigner_id"],
        )

    def test_assigning_a_task_to_oneself_notifies_nobody(self):
        self.assertIsNone(
            notifications_service.create_assignation_notification(
                self.task_dict["id"], self.task_dict["assigner_id"]
            )
        )
        self.assertEqual(Notification.get_all(), [])

    def test_create_assignation_notification_by_someone_else(self):
        """
        The assigner on the task is who created it; a later assignation is
        made by whoever is doing it now.
        """
        notifications_service.create_assignation_notification(
            self.task_dict["id"],
            self.outsider_id,
            author_id=self.assignee_id,
        )
        self.assertEqual(
            str(Notification.get_all()[0].author_id), self.assignee_id
        )


class PlaylistNotificationTestCase(NotificationsTestCase):
    """
    Telling the clients of a production that a playlist is ready for
    review.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_user_client()
        self.client_id = self.user_client["id"]
        projects_service.add_team_member(str(self.project.id), self.client_id)
        self.playlist = self.generate_fixture_playlist("Ready")

    def notify(self, **kwargs):
        with patch.object(
            notifications_service.persons_service,
            "get_current_user",
            return_value=self.user,
        ), patch.object(
            notifications_service.emails_service,
            "send_playlist_ready_notification",
        ) as send:
            notifications_service.notify_clients_playlist_ready(
                self.playlist, **kwargs
            )
        return [call.args[0] for call in send.call_args_list]

    def test_notify_clients_playlist_ready(self):
        """
        Every client of the production the playlist belongs to, and only
        those: a client of another production is not told, and neither is
        a team member who is not a client.
        """
        self.generate_fixture_project_standard()
        elsewhere = Person.create(
            first_name="Other",
            last_name="Client",
            email="other.client@example.com",
            role="client",
        )
        projects_service.add_team_member(
            str(self.project_standard.id), str(elsewhere.id)
        )
        # A bot reads the playlist through its token, it has no mailbox.
        bot = Person.create(
            first_name="Bot",
            last_name="Client",
            email="bot.client@example.com",
            role="client",
            is_bot=True,
        )
        projects_service.add_team_member(str(self.project.id), str(bot.id))

        self.assertEqual(self.notify(), [self.client_id])
        self.assertEqual(self.kinds(), [("playlist-ready", self.client_id)])

    def test_a_client_of_the_production_only_by_its_project_role(self):
        """
        A role can be set per production: someone who is a user
        everywhere else is a client here, and is told.
        """
        projects_service.add_team_member(
            str(self.project.id), self.assignee_id, role="client"
        )
        self.assertEqual(
            sorted(self.notify()),
            sorted([self.client_id, self.assignee_id]),
        )

    def test_notify_clients_of_one_studio(self):
        from zou.app.models.studio import Studio

        studio = Studio.create(name="Remote", color="#000000")
        other_client = Person.create(
            first_name="Studio",
            last_name="Client",
            email="studio.client@example.com",
            role="client",
            studio_id=studio.id,
        )
        projects_service.add_team_member(
            str(self.project.id), str(other_client.id)
        )

        self.assertEqual(
            self.notify(studio_id=str(studio.id)), [str(other_client.id)]
        )
        # An empty studio reads as no studio filter at all, since that is
        # what an untouched form field sends.
        self.assertEqual(len(self.notify(studio_id="")), 2)

    def test_notify_clients_of_one_department(self):
        client = Person.get(self.client_id)
        client.departments.append(self.department)
        client.save()
        other_client = Person.create(
            first_name="Loose",
            last_name="Client",
            email="loose.client@example.com",
            role="client",
        )
        projects_service.add_team_member(
            str(self.project.id), str(other_client.id)
        )

        self.assertEqual(
            self.notify(department_id=str(self.department.id)),
            [self.client_id],
        )
        self.assertEqual(len(self.notify(department_id="")), 2)


class NotificationListTestCase(UserContextTestCase):
    """
    The bell of one artist: what lands in it, what it can be narrowed on,
    and what a filter the driver cannot read answers.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_task_status_to_review()
        self.generate_fixture_task()
        self.generate_fixture_user_cg_artist()
        self.generate_fixture_user_client()
        self.artist = self.user_cg_artist
        self.task_id = str(self.task.id)
        self.project_id = str(self.project.id)
        projects_service.add_team_member(self.project_id, self.artist["id"])
        tasks_service.assign_task(self.task_id, self.artist["id"])

    def a_comment(self, author=None, text="A note", for_client=False):
        """
        A comment on the task the artist holds, which rings their bell.
        """
        return comments_service.create_comment(
            (author or self.user)["id"],
            self.task_id,
            str(self.task_status_to_review.id),
            text,
            [],
            {},
            None,
            for_client=for_client,
        )

    def bell(self, **kwargs):
        with self.as_user(self.artist):
            return notifications_service.get_last_notifications(**kwargs)

    def texts(self, **kwargs):
        return [
            notification["comment_text"]
            for notification in self.bell(**kwargs)
        ]

    def test_the_bell_is_empty_until_someone_writes(self):
        self.assertEqual(self.bell(), [])

    def test_a_comment_on_a_held_task_rings_newest_first(self):
        self.a_comment(text="Lets go")
        self.a_comment(text="And again")

        self.assertEqual(self.texts(), ["And again", "Lets go"])

    def test_a_client_comment_comes_back_without_its_text(self):
        """
        An artist may not read what a client wrote, so the text is blanked
        rather than the notification hidden: the bell still rings.
        """
        self.a_comment(text="Lets go")
        self.a_comment(self.user_client, text="Wrong picture")

        self.assertEqual(self.texts(), ["", "Lets go"])

    def test_an_internal_comment_comes_back_without_its_text_to_a_client(
        self,
    ):
        """
        The same the other way round: a client following the task may not
        read what the studio did not write for the clients.
        """
        client_id = str(self.user_client["id"])
        projects_service.add_team_member(self.project_id, client_id)
        subscriptions_service.subscribe_to_task(client_id, self.task_id)
        self.a_comment(text="Between us")
        self.a_comment(text="For you", for_client=True)

        with self.as_user(self.user_client):
            texts = [
                notification["comment_text"]
                for notification in notifications_service.get_last_notifications()
            ]
        self.assertEqual(texts, ["For you", ""])

    def test_a_client_reply_comes_back_without_its_text(self):
        """
        Replies follow the comment rule: the artist reads the reply of the
        studio, not the one of a client.
        """
        comment = self.a_comment(text="Lets go")
        comments_service.reply_comment(
            comment["id"], "Too dark", person_id=self.user_client["id"]
        )
        comments_service.reply_comment(
            comment["id"], "Fixed", person_id=self.user["id"]
        )

        reply_texts = {
            notification["author_id"]: notification["reply_text"]
            for notification in self.bell(notification_type="reply")
        }

        self.assertEqual(
            reply_texts,
            {self.user_client["id"]: "", self.user["id"]: "Fixed"},
        )

    def test_the_bell_holds_one_notification(self):
        self.a_comment(text="Lets go")
        self.a_comment(text="And again")
        first = self.bell()[1]

        self.assertEqual(self.texts(notification_id=first["id"]), ["Lets go"])

    def test_the_bell_names_the_playlist_of_a_playlist_notification(self):
        self.generate_fixture_playlist("Dailies")
        Notification.create(
            type="playlist-ready",
            person_id=self.artist["id"],
            author_id=self.user["id"],
            playlist_id=self.playlist.id,
        )
        notification = self.bell()[0]
        self.assertEqual(notification["playlist_id"], str(self.playlist.id))
        self.assertEqual(notification["playlist_name"], "Dailies")
        self.assertEqual(notification["project_id"], self.project_id)
        self.assertEqual(notification["project_name"], self.project.name)
        self.assertEqual(notification["playlist_for_entity"], "shot")
        self.assertEqual(notification["full_entity_name"], "")

    def test_the_bell_reads_the_comments_in_a_fixed_number_of_queries(self):
        """
        The comment, its previews, its mentions, and the entity name of
        every row used to be read one by one: a bell of a hundred
        notifications cost hundreds of queries on a listing the clients
        poll.
        """

        def count_queries(action):
            statements = []
            engine = db.engine

            def record(conn, cursor, statement, parameters, context, many):
                statements.append(statement)

            event.listen(engine, "before_cursor_execute", record)
            try:
                action()
            finally:
                event.remove(engine, "before_cursor_execute", record)
            return len(statements)

        # Count a second read each time: the first one fills the memoized
        # lookups (the person logging in, the organisation, the entity
        # types), and those misses would offset queries made per row.
        self.a_comment(text="One")
        self.assertEqual(len(self.bell()), 1)
        one = count_queries(self.bell)
        for text in ["Two", "Three", "Four", "Five", "Six"]:
            self.a_comment(text=text)
        self.assertEqual(len(self.bell()), 6)
        six = count_queries(self.bell)
        self.assertEqual(six, one)

    def test_the_bell_is_bounded_by_dates(self):
        self.a_comment(text="Lets go")

        self.assertEqual(self.texts(after="2020-01-01"), ["Lets go"])
        self.assertEqual(self.texts(before="2020-01-01"), [])
        self.assertEqual(self.texts(after="2100-01-01"), [])
        self.assertEqual(self.texts(before="2100-01-01"), ["Lets go"])

    def test_the_bell_holds_one_task_type(self):
        self.a_comment(text="Lets go")
        task_type_id = str(self.task.task_type_id)

        self.assertEqual(self.texts(task_type_id=task_type_id), ["Lets go"])
        self.assertEqual(self.texts(task_type_id=UNKNOWN), [])

    def test_the_bell_holds_one_task_status(self):
        self.a_comment(text="Lets go")
        status_id = str(self.task_status_to_review.id)

        self.assertEqual(self.texts(task_status_id=status_id), ["Lets go"])
        self.assertEqual(self.texts(task_status_id=UNKNOWN), [])

    def test_the_bell_holds_one_kind(self):
        self.a_comment(text="Lets go")

        self.assertEqual(self.texts(notification_type="comment"), ["Lets go"])
        self.assertEqual(self.texts(notification_type="mention"), [])

    def test_the_bell_holds_what_has_been_read(self):
        self.a_comment(text="Lets go")
        notification = self.bell()[0]

        self.assertEqual(self.texts(read=False), ["Lets go"])
        self.assertEqual(self.texts(read=True), [])

        with self.as_user(self.artist):
            notifications_service.update_notification(notification["id"], True)

        self.assertEqual(self.texts(read=False), [])
        self.assertEqual(self.texts(read=True), ["Lets go"])

    def test_the_bell_holds_what_is_being_watched(self):
        self.a_comment(text="Lets go")

        self.assertEqual(self.texts(watching=True), [])
        self.assertEqual(self.texts(watching=False), ["Lets go"])

        with self.as_user(self.artist):
            subscriptions_service.subscribe_to_task(
                self.artist["id"], self.task_id
            )

        self.assertEqual(self.texts(watching=True), ["Lets go"])
        self.assertEqual(self.texts(watching=False), [])

    def test_a_malformed_id_is_answered_as_a_wrong_parameter(self):
        """
        These reach the query as raw values, so the driver used to reject
        them and the route answered 500 where the caller made the mistake.
        """
        for field in ["notification_id", "task_type_id", "task_status_id"]:
            with self.subTest(field=field):
                with self.assertRaises(WrongParameterException):
                    self.bell(**{field: "notanid"})

    def test_a_date_the_driver_refuses_is_a_wrong_parameter(self):
        """
        The bounds are cast in SQL, so the driver is what refuses them and
        it only speaks when the query runs. One value per case: the failed
        statement leaves a transaction to roll back, and the rollback takes
        the fixtures this class logs in with.
        """
        with self.assertRaises(WrongParameterException):
            self.bell(after="notadate")

    def test_an_empty_date_bound_is_a_wrong_parameter(self):
        # A screen that drops its filter tends to send it empty rather
        # than leave it out, and empty is not a date either.
        with self.assertRaises(WrongParameterException):
            self.bell(before="")

    def test_get_notification(self):
        self.a_comment(text="Lets go")
        notification = self.bell()[0]

        with self.as_user(self.artist):
            again = notifications_service.get_notification(notification["id"])
        self.assertEqual(again, notification)

    def test_get_notification_of_someone_else(self):
        """
        The listing it runs is already scoped to the caller, so a
        notification of another person reads as missing rather than leaking.
        """
        self.a_comment(text="Lets go")
        notification = self.bell()[0]

        with self.as_user():
            with self.assertRaises(NotificationNotFoundException):
                notifications_service.get_notification(notification["id"])

    def test_update_notification_announces_both_ways(self):
        self.a_comment(text="Lets go")
        notification = self.bell()[0]

        events = self.capture_events("notification:read")
        with self.as_user(self.artist):
            read = notifications_service.update_notification(
                notification["id"], True
            )
        self.assertTrue(read["read"])
        self.assertEqual(len(events), 1)

        events = self.capture_events("notification:unread")
        with self.as_user(self.artist):
            unread = notifications_service.update_notification(
                notification["id"], False
            )
        self.assertFalse(unread["read"])
        self.assertEqual(len(events), 1)

    def test_update_notification_of_someone_else(self):
        self.a_comment(text="Lets go")
        notification = self.bell()[0]

        with self.as_user():
            with self.assertRaises(NotificationNotFoundException):
                notifications_service.update_notification(
                    notification["id"], True
                )

    def test_the_unread_count_and_marking_them_all(self):
        self.a_comment(text="Lets go")
        self.a_comment(text="And again")

        with self.as_user(self.artist):
            self.assertEqual(user_service.get_unread_notifications_count(), 2)
            notifications_service.mark_notifications_as_read()
            self.assertEqual(user_service.get_unread_notifications_count(), 0)
