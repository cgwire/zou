import re
import urllib.parse
from unittest import mock

import pytest

from tests.base import ApiDBTestCase
from zou.app import config
from zou.app.models.day_off import DayOff
from zou.app.models.person import Person
from zou.app.services import (
    persons_service,
    projects_service,
    tasks_service,
)
from zou.app.utils import auth, fields


class PersonRoutesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.generate_fixture_task()
        self.generate_fixture_shot_task()
        self.person_id = str(self.person.id)
        task_id = str(self.task.id)
        shot_task_id = str(self.shot_task.id)

        self.post(
            f"/actions/tasks/{task_id}/time-spents"
            f"/2024-06-04/persons/{self.person_id}",
            {"duration": 500},
        )
        self.post(
            f"/actions/tasks/{shot_task_id}/time-spents"
            f"/2024-06-04/persons/{self.person_id}",
            {"duration": 300},
        )

    def test_get_persons_filtered_by_choice_field(self):
        # Filtering on a ChoiceType column (role) used to 500: its SQLAlchemy
        # type raises NotImplementedError for python_type.
        persons = self.get("data/persons?role=admin")
        self.assertGreaterEqual(len(persons), 1)
        self.assertTrue(all(p["role"] == "admin" for p in persons))

    # --- Time spents ---

    def test_get_person_time_spents(self):
        result = self.get(
            f"/data/persons/{self.person_id}/time-spents"
            f"?start_date=2024-06-01&end_date=2024-06-30"
        )
        self.assertIsInstance(result, list)
        self.assertGreater(len(result), 0)

    def test_get_person_year_time_spents(self):
        result = self.get(
            f"/data/persons/{self.person_id}/time-spents/year/2024"
        )
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 2)
        durations = [r["duration"] for r in result]
        self.assertIn(500.0, durations)
        self.assertIn(300.0, durations)

    def test_get_person_month_time_spents(self):
        result = self.get(
            f"/data/persons/{self.person_id}/time-spents/month/2024/06"
        )
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 2)

    def test_get_person_week_time_spents(self):
        result = self.get(
            f"/data/persons/{self.person_id}/time-spents/week/2024/23"
        )
        self.assertIsInstance(result, list)
        self.assertGreater(len(result), 0)

    def test_get_person_day_time_spents(self):
        result = self.get(
            f"/data/persons/{self.person_id}" f"/time-spents/day/2024/06/04"
        )
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 2)

    # --- Time spent tables ---

    def test_the_time_spent_tables_total_by_period(self):
        """
        The eight hundred minutes of setUp read at four granularities, each
        keyed by its period and then by the person who logged them. The two
        tasks they were split across are summed.
        """
        tables = {
            "year": ("/data/persons/time-spents/year-table/", "2024"),
            "month": ("/data/persons/time-spents/month-table/2024", "6"),
            "week": ("/data/persons/time-spents/week-table/2024", "23"),
            "day": ("/data/persons/time-spents/day-table/2024/06", "4"),
        }
        for granularity, (path, period) in tables.items():
            with self.subTest(granularity=granularity):
                self.assertEqual(
                    self.get(path), {period: {self.person_id: 800.0}}
                )

    # --- Day offs ---

    def test_get_person_day_off_for_date(self):
        DayOff.create(
            date="2024-06-10",
            end_date="2024-06-10",
            person_id=self.person.id,
        )
        result = self.get(
            f"/data/persons/{self.person_id}/day-offs/2024-06-10"
        )
        self.assertEqual(result["date"], "2024-06-10")

    def test_reading_the_day_offs_of_somebody_else(self):
        """
        Leave is read by the person, the admins, the managers of a
        production they are part of and, dates only, the supervisors of
        that production supervising their department. Anybody else is
        turned away, on the day, week, month and year routes alike.
        """
        DayOff.create(
            date="2024-06-10",
            end_date="2024-06-10",
            person_id=self.person.id,
            description="Dentist",
        )
        base = f"/data/persons/{self.person_id}/day-offs"
        paths = [
            f"{base}/2024-06-10",
            f"{base}/week/2024/24",
            f"{base}/month/2024/06",
            f"{base}/year/2024",
            base,
        ]

        def read_it_through_each_route(expected_status=200):
            day_offs = []
            for path in paths:
                with self.subTest(path=path):
                    result = self.get(path, expected_status)
                    if expected_status == 200:
                        day_offs.append(
                            result if isinstance(result, dict) else result[0]
                        )
            return day_offs

        manager = self.generate_fixture_user_manager()
        supervisor = self.generate_fixture_user_supervisor()
        artist = self.generate_fixture_user_cg_artist()
        animation = str(self.department_animation.id)

        # A manager of no production of theirs.
        self.log_in_manager()
        read_it_through_each_route(403)

        projects_service.add_team_member(self.project.id, manager["id"])
        for day_off in read_it_through_each_route():
            self.assertEqual(day_off["description"], "Dentist")

        # A supervisor of the production, but of another department.
        projects_service.add_team_member(self.project.id, supervisor["id"])
        persons_service.add_to_department(animation, supervisor["id"])
        self.log_in_supervisor()
        read_it_through_each_route(403)

        persons_service.add_to_department(animation, self.person_id)
        for day_off in read_it_through_each_route():
            self.assertEqual(day_off["date"], "2024-06-10")
            self.assertNotIn("description", day_off)

        # A teammate.
        projects_service.add_team_member(self.project.id, artist["id"])
        self.log_in_cg_artist()
        read_it_through_each_route(403)

    def test_the_studio_wide_day_offs_with_a_wrong_date(self):
        self.get("/data/persons/day-offs/year", 400)
        self.get("/data/persons/day-offs/2024/13", 400)
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        self.get("/data/persons/day-offs/2024/13", 400)

    def test_the_day_offs_of_a_person_with_a_wrong_date(self):
        path = f"/data/persons/{self.person_id}/day-offs"
        self.get(f"{path}/week/2024/60", 400)
        self.get(f"{path}/month/2024/13", 400)
        self.get(f"{path}/year/year", 400)

    def test_the_studio_wide_month_lists_what_the_caller_may_read(self):
        """
        /data/persons/day-offs/<year> and its month hold the leave of
        everybody for an admin, of oneself for an artist, of the team of
        one's productions for a manager, and of the supervised part of it,
        dates only, for a supervisor.
        """
        DayOff.create(
            date="2024-06-10",
            end_date="2024-06-10",
            person_id=self.person.id,
            description="Dentist",
        )
        manager = self.generate_fixture_user_manager()
        DayOff.create(
            date="2024-06-12",
            end_date="2024-06-12",
            person_id=manager["id"],
            description="Moving",
        )
        paths = [
            "/data/persons/day-offs/2024",
            "/data/persons/day-offs/2024/06",
        ]

        def what_each_person_shows():
            shown = [
                {
                    day_off["person_id"]: day_off.get(
                        "description", "dates only"
                    )
                    for day_off in self.get(path)
                }
                for path in paths
            ]
            self.assertEqual(shown[0], shown[1])
            return shown[0]

        self.assertEqual(
            what_each_person_shows(),
            {self.person_id: "Dentist", manager["id"]: "Moving"},
        )

        self.log_in_manager()
        self.assertEqual(what_each_person_shows(), {manager["id"]: "Moving"})

        projects_service.add_team_member(self.project.id, manager["id"])
        self.assertEqual(
            what_each_person_shows(),
            {self.person_id: "Dentist", manager["id"]: "Moving"},
        )

        supervisor = self.generate_fixture_user_supervisor()
        projects_service.add_team_member(self.project.id, supervisor["id"])
        self.log_in_supervisor()
        self.assertEqual(
            what_each_person_shows(),
            {self.person_id: "dates only", manager["id"]: "dates only"},
        )

    def test_the_day_off_listings_each_hold_their_own_period(self):
        """
        One day off, read back through every window that contains it and
        every neighbouring window that must not. Without the second half a
        listing that ignores its date range passes just as well.
        """
        DayOff.create(
            date="2024-06-10",
            end_date="2024-06-10",
            person_id=self.person.id,
        )
        base = f"/data/persons/{self.person_id}/day-offs"
        # 2024-06-10 is a Monday, the first day of ISO week 24, and the
        # boundary is the point: a period must not carry the first day of
        # the next one.
        holds = {
            "every one of theirs": base,
            "its week": f"{base}/week/2024/24",
            "its month": f"{base}/month/2024/06",
            "its year": f"{base}/year/2024",
            "the studio wide month": "/data/persons/day-offs/2024/06",
            "the studio wide year": "/data/persons/day-offs/2024",
        }
        misses = {
            "the week before": f"{base}/week/2024/23",
            "the month before": f"{base}/month/2024/05",
            "the year before": f"{base}/year/2023",
            "the studio wide month before": "/data/persons/day-offs/2024/05",
            "the studio wide year before": "/data/persons/day-offs/2023",
        }
        for period, path in holds.items():
            with self.subTest(holds=period):
                result = self.get(path)
                self.assertEqual(len(result), 1)
                self.assertTrue(result[0]["date"].startswith("2024-06-10"))
        for period, path in misses.items():
            with self.subTest(misses=period):
                self.assertEqual(self.get(path), [])

    # --- Quota shots ---

    def test_the_quota_shot_listings_each_hold_their_own_period(self):
        """
        The shots that counted towards a quota in a period, read through the
        month, week and day the shot belongs to, then through neighbouring
        periods that must not carry it.
        """
        self.shot.update({"nb_frames": 100})
        tasks_service.assign_task(str(self.shot_task.id), self.person_id)
        self.shot_task.update(
            {"end_date": fields.get_date_object("2024-06-04")}
        )

        # Scoped to a production and a task type, as the quota page asks.
        scope = (
            f"?project_id={self.shot_task.project_id}"
            f"&task_type_id={self.shot_task.task_type_id}"
        )
        base = f"/data/persons/{self.person_id}/quota-shots"
        # 2024-06-04 is a Tuesday, in ISO week 23.
        holds = {
            "its month": f"{base}/month/2024/06{scope}",
            "its week": f"{base}/week/2024/23{scope}",
            "its day": f"{base}/day/2024/06/04{scope}",
        }
        misses = {
            "the month before": f"{base}/month/2024/05{scope}",
            "the week before": f"{base}/week/2024/22{scope}",
            "the day before": f"{base}/day/2024/06/03{scope}",
        }
        for period, path in holds.items():
            with self.subTest(holds=period):
                self.assertEqual(
                    [shot["id"] for shot in self.get(path)],
                    [str(self.shot.id)],
                )
        for period, path in misses.items():
            with self.subTest(misses=period):
                self.assertEqual(self.get(path), [])

    def a_shot_given_feedback_for(self, person):
        tasks_service.assign_task(str(self.shot_task.id), person["id"])
        self.shot_task.update(
            {"end_date": fields.get_date_object("2024-06-04")}
        )
        return (
            f"/data/persons/{person['id']}/quota-shots/month/2024/06"
            "?count_mode=feedback"
        )

    def test_an_artist_lists_their_quota_shots_of_every_production(self):
        """
        My tasks charts a person's own quotas across productions and task
        types: neither filter is required for their own listing.
        """
        artist = self.generate_fixture_user_cg_artist()
        path = self.a_shot_given_feedback_for(artist)
        self.log_in_cg_artist()

        self.assertEqual(
            [(shot["id"], shot["project_id"]) for shot in self.get(path)],
            [(str(self.shot.id), str(self.project.id))],
        )
        self.get(
            f"/data/persons/{self.person_id}/quota-shots/month/2024/06", 403
        )

    def test_a_manager_lists_their_own_quota_shots_without_a_production(self):
        """
        Without a production, a manager reads their own quota shots like
        any artist, and nobody else's: the project check has no project to
        clear them on.
        """
        manager = self.generate_fixture_user_manager()
        path = self.a_shot_given_feedback_for(manager)
        self.log_in_manager()

        self.assertEqual(
            [shot["id"] for shot in self.get(path)], [str(self.shot.id)]
        )
        self.get(
            f"/data/persons/{self.person_id}/quota-shots/month/2024/06", 403
        )

    def test_a_supervisor_lists_quota_shots_of_their_productions(self):
        """
        A supervisor reads another person's quota shots in a production they
        belong to, as the production quotas route lets them, and not in a
        production they have no access to.
        """
        artist = self.generate_fixture_user_cg_artist()
        self.a_shot_given_feedback_for(artist)
        supervisor = self.generate_fixture_user_supervisor()
        path = (
            f"/data/persons/{artist['id']}/quota-shots/month/2024/06"
            f"?count_mode=feedback&project_id={self.project.id}"
        )
        self.log_in_supervisor()
        self.get(path, 403)

        projects_service.add_team_member(
            str(self.project.id), supervisor["id"]
        )
        self.assertEqual(
            [shot["id"] for shot in self.get(path)], [str(self.shot.id)]
        )

    # --- Actions ---

    @pytest.mark.real_bcrypt
    def test_change_password(self):
        result = self.post(
            f"/actions/persons/{self.person_id}/change-password",
            {"password": "newpassword123", "password_2": "newpassword123"},
            200,
        )
        self.assertTrue(result.get("success"))
        self.post(
            "auth/login",
            {"email": self.person.email, "password": "newpassword123"},
            200,
        )

    def test_change_password_for_new_admin(self):
        new_admin = self.another_admin()
        result = self.post(
            f"/actions/persons/{new_admin.id}/change-password",
            {"password": "newpassword123", "password_2": "newpassword123"},
            200,
        )
        self.assertTrue(result.get("success"))
        self.post(
            "auth/login",
            {"email": new_admin.email, "password": "newpassword123"},
            200,
        )

    def another_admin(self, **overrides):
        """
        A second admin. Whether they carry a password is what separates the
        routes that refuse from the routes that allow: an admin who has
        never set one has nothing to steal.
        """
        return Person.create(
            first_name="Other",
            last_name="Admin",
            role="admin",
            email="other.admin@example.com",
            **overrides,
        )

    def assert_the_route_refuses_another_admin(self, action, data):
        """
        Neither password route lets an admin reach into another admin's
        account, and both say so rather than failing silently.
        """
        other_admin = self.another_admin(
            password=auth.encrypt_password("existingpassword")
        )

        result = self.post(
            f"/actions/persons/{other_admin.id}/{action}", data, 400
        )

        self.assertEqual(
            result.get("message"),
            "An admin can't change another admin's password.",
        )

    def test_change_password_for_existing_admin_is_blocked(self):
        self.assert_the_route_refuses_another_admin(
            "change-password",
            {"password": "newpassword123", "password_2": "newpassword123"},
        )

    def test_a_protected_account_keeps_its_password(self):
        self.addCleanup(
            setattr, config, "PROTECTED_ACCOUNTS", config.PROTECTED_ACCOUNTS
        )
        config.PROTECTED_ACCOUNTS = [self.person.email]
        password_before = Person.get(self.person_id).password

        result = self.post(
            f"/actions/persons/{self.person_id}/change-password",
            {"password": "newpassword123", "password_2": "newpassword123"},
            400,
        )

        self.assertEqual(
            result.get("message"), "This user is in protected accounts."
        )
        self.assertEqual(Person.get(self.person_id).password, password_before)

    def test_get_reset_password_link(self):
        email = self.person.email
        result = self.post(
            f"/actions/persons/{self.person_id}/reset-password-link",
            {},
            200,
        )
        reset_link = result["reset_password_link"]
        self.assertIn("/reset-change-password?", reset_link)

        query = urllib.parse.urlparse(reset_link).query
        params = dict(urllib.parse.parse_qsl(query))
        self.assertEqual(params["email"], email)
        # The link carries a token of the reset flow, so it can be used to
        # set a new password just like the emailed link.
        new_password = "newpassword123"
        self.put(
            "auth/reset-password",
            {
                "email": email,
                "token": params["token"],
                "password": new_password,
                "password2": new_password,
            },
            200,
        )
        self.post(
            "auth/login", {"email": email, "password": new_password}, 200
        )

    def test_get_reset_password_link_is_reused(self):
        path = f"/actions/persons/{self.person_id}/reset-password-link"
        first = self.post(path, {}, 200)["reset_password_link"]
        second = self.post(path, {}, 200)["reset_password_link"]
        # A pending token is reused so a previously shared link stays valid.
        self.assertEqual(first, second)

    def reset_link_token(self):
        result = self.post(
            f"/actions/persons/{self.person_id}/reset-password-link",
            {},
            200,
        )
        query = urllib.parse.urlparse(result["reset_password_link"]).query
        return dict(urllib.parse.parse_qsl(query))["token"]

    def test_get_reset_password_link_gives_time_to_use_it(self):
        """
        A token with less than an hour left is not given again: the link
        gets a new one, and the former token stays valid until it expires.
        """
        email = self.person.email
        token = persons_service.create_reset_token(email, 3500)

        link_token = self.reset_link_token()

        self.assertNotEqual(link_token, token)
        self.assertTrue(persons_service.is_reset_token_valid(email, token))
        self.assertTrue(
            persons_service.is_reset_token_valid(email, link_token)
        )

    def test_get_reset_password_link_reuses_the_token_that_expires_last(self):
        email = self.person.email
        persons_service.create_reset_token(email, 3500)
        token = persons_service.create_reset_token(email, 3700)
        persons_service.create_reset_token(email, 3650)

        self.assertEqual(self.reset_link_token(), token)

    def test_get_reset_password_link_of_a_pending_invitation(self):
        """
        The link gives again the token of a pending invitation.
        """
        with mock.patch("zou.app.utils.emails.send_email") as send_email:
            self.get(f"/actions/persons/{self.person.id}/invite")

        self.assertIn(
            f"token={self.reset_link_token()}", send_email.call_args.args[1]
        )

    def test_get_reset_password_link_for_new_admin(self):
        new_admin = self.another_admin()
        result = self.post(
            f"/actions/persons/{new_admin.id}/reset-password-link",
            {},
            200,
        )
        self.assertIn("reset_password_link", result)

    def test_get_reset_password_link_for_existing_admin_is_blocked(self):
        self.assert_the_route_refuses_another_admin("reset-password-link", {})

    def test_clear_avatar(self):
        persons_service.update_person(self.person_id, {"has_avatar": True})
        self.assertTrue(
            persons_service.get_person(self.person_id)["has_avatar"]
        )
        self.delete(f"/actions/persons/{self.person_id}/clear-avatar")
        person = self.get(f"/data/persons/{self.person_id}")
        self.assertFalse(person.get("has_avatar", False))

    def test_disable_two_factor_authentication(self):
        self.delete(
            f"/actions/persons/{self.person_id}"
            f"/disable-two-factor-authentication",
            400,
        )
        person = self.get(f"/data/persons/{self.person_id}")
        self.assertFalse(person.get("totp_enabled", False))

    def test_an_admin_cannot_disable_the_2fa_of_another_admin(self):
        other_admin = self.another_admin(totp_enabled=True)
        result = self.delete(
            f"/actions/persons/{other_admin.id}"
            f"/disable-two-factor-authentication",
            400,
        )
        self.assertIn(b"other admins", result)
        self.assertTrue(Person.get(other_admin.id).totp_enabled)

    def test_admin_person_actions_refuse_a_manager(self):
        Person.get(self.person_id).update({"totp_enabled": True})
        persons_service.clear_person_cache()
        self.generate_fixture_user_manager()
        self.log_in_manager()
        path = f"/actions/persons/{self.person_id}"
        with self.subTest(route="reset-password-link"):
            self.post(f"{path}/reset-password-link", {}, 403)
        with self.subTest(route="presence-logs"):
            self.get("/data/persons/presence-logs/2024-06", 403)
        with self.subTest(route="disable-two-factor-authentication"):
            self.delete(f"{path}/disable-two-factor-authentication", 403)
        self.assertTrue(Person.get(self.person_id).totp_enabled)

    def test_invite_person(self):
        """
        The invitation mail. Only an admin sends one, and never to a bot:
        a bot has no mailbox and no password to set.
        """
        path = f"/actions/persons/{self.person.id}/invite"
        with mock.patch("zou.app.utils.emails.send_email") as send_email:
            result = self.get(path)
        self.assertEqual(result, {"success": True, "message": "Email sent"})
        self.assertEqual(send_email.call_count, 1)

        bot = Person.create(
            first_name="Bot",
            last_name="Helper",
            email="bot@example.com",
            is_bot=True,
        )
        self.get(f"/actions/persons/{bot.id}/invite", 403)

        self.generate_fixture_user_manager()
        self.log_in_manager()
        self.get(path, 403)

    def test_invite_person_again_keeps_the_first_link(self):
        path = f"/actions/persons/{self.person.id}/invite"
        with mock.patch("zou.app.utils.emails.send_email") as send_email:
            self.get(path)
            self.get(path)
        first, second = [
            re.search(r"token=(\w+)", call.args[1]).group(1)
            for call in send_email.call_args_list
        ]

        self.assertNotEqual(first, second)
        for token in [first, second]:
            self.assertTrue(
                persons_service.is_reset_token_valid(self.person.email, token)
            )
