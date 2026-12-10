from tests.base import ApiDBTestCase
from zou.app.models.time_spent import TimeSpent
from zou.app.services import time_spents_service
from zou.app.utils import fields


class ClosureTestCase(ApiDBTestCase):
    def closure(self, date, end_date=None, expected_status=201, **data):
        return self.post(
            "data/closures",
            {"date": date, "end_date": end_date or date, **data},
            expected_status,
        )

    def test_create_closure(self):
        closure = self.closure(
            "2026-08-03", "2026-08-21", description="Summer closure"
        )
        self.assertIsNotNone(closure["id"])
        self.assertEqual(closure["date"], "2026-08-03")
        self.assertEqual(closure["end_date"], "2026-08-21")
        self.assertEqual(closure["description"], "Summer closure")
        self.assertEqual(closure["type"], "Closure")

    def test_a_closure_without_end_date_lasts_one_day(self):
        closure = self.post("data/closures", {"date": "2026-12-25"})
        self.assertEqual(closure["end_date"], "2026-12-25")

    def test_get_closures(self):
        self.closure("2026-12-25")
        self.closure("2026-05-01")
        closures = self.get("data/closures")
        self.assertEqual(len(closures), 2)

    def test_get_closure(self):
        closure = self.closure("2026-12-25", description="Christmas")
        closure_again = self.get(f"data/closures/{closure['id']}")
        self.assertEqual(closure_again["id"], closure["id"])
        self.assertEqual(closure_again["description"], "Christmas")
        self.get_404(f"data/closures/{fields.gen_uuid()}")

    def test_update_closure(self):
        closure = self.closure("2026-12-25")
        data = {"end_date": "2026-12-26", "description": "Christmas"}
        self.put(f"data/closures/{closure['id']}", data)
        closure_again = self.get(f"data/closures/{closure['id']}")
        self.assertEqual(closure_again["end_date"], "2026-12-26")
        self.assertEqual(closure_again["description"], "Christmas")
        self.put_404(f"data/closures/{fields.gen_uuid()}", data)

    def test_delete_closure(self):
        closure = self.closure("2026-12-25")
        self.delete(f"data/closures/{closure['id']}")
        self.assertEqual(self.get("data/closures"), [])
        self.delete_404(f"data/closures/{fields.gen_uuid()}")

    def test_every_user_reads_the_closures_and_only_an_admin_writes(self):
        """
        Every user counts the working days, so every user reads the
        closures, description included. Writing them is an admin task.
        """
        closure = self.closure("2026-12-25", description="Christmas")
        path = f"data/closures/{closure['id']}"
        users = [
            (self.generate_fixture_user_manager, self.log_in_manager),
            (self.generate_fixture_user_cg_artist, self.log_in_cg_artist),
            (self.generate_fixture_user_client, self.log_in_client),
            (self.generate_fixture_user_vendor, self.log_in_vendor),
        ]
        for generate_user, log_in in users:
            generate_user()
            log_in()
            self.assertEqual(
                [row["description"] for row in self.get("data/closures")],
                ["Christmas"],
            )
            self.assertEqual(self.get(path)["description"], "Christmas")
            self.post(
                "data/closures",
                {"date": "2026-12-31", "end_date": "2026-12-31"},
                403,
            )
            self.put(path, {"description": "Holiday"}, 403)
            self.delete(path, 403)
            self.log_in_admin()

    def test_a_closure_cannot_end_before_it_starts(self):
        self.spare_fixtures_from_rollbacks()
        message = "The end date cannot come before the start date."
        error = self.closure("2026-12-26", "2026-12-25", expected_status=400)
        self.assertEqual(error["message"], message)
        closure = self.closure("2026-12-25")
        path = f"data/closures/{closure['id']}"
        for data in [{"end_date": "2026-12-24"}, {"date": "2026-12-26"}]:
            self.assertEqual(self.put(path, data, 400)["message"], message)
        closure = self.get(path)
        self.assertEqual(
            (closure["date"], closure["end_date"]),
            ("2026-12-25", "2026-12-25"),
        )

    def test_a_closure_refuses_a_malformed_date(self):
        self.spare_fixtures_from_rollbacks()
        self.closure("2026-12-", "2026-12-25", expected_status=400)
        closure = self.closure("2026-12-25")
        self.put(f"data/closures/{closure['id']}", {"date": "2026-12-"}, 400)

    def test_a_closure_refuses_a_date_that_python_cannot_read(self):
        """
        PostgreSQL stores infinity and the years after 9999, which Python
        cannot read back: the context of every user would then fail.
        """
        self.spare_fixtures_from_rollbacks()
        closure = self.closure("2026-12-25", description="Christmas")
        path = f"data/closures/{closure['id']}"
        for date, end_date in [
            ("2026-12-25", "infinity"),
            ("-infinity", "2026-12-25"),
            ("2026-12-25", "10000-01-01"),
        ]:
            self.closure(date, end_date, expected_status=400)
            self.put(path, {"date": date, "end_date": end_date}, 400)
        self.assertEqual(
            [
                (row["date"], row["end_date"])
                for row in self.get("data/user/context")["closures"]
            ],
            [("2026-12-25", "2026-12-25")],
        )

    def test_a_closure_refuses_a_time(self):
        """
        PostgreSQL would keep the day of the time and drop its time zone:
        the Paris midnight of December 25 would close December 24.
        """
        self.spare_fixtures_from_rollbacks()
        self.closure("2026-12-24T23:00:00Z", expected_status=400)
        closure = self.closure("2026-12-25")
        self.put(
            f"data/closures/{closure['id']}",
            {"end_date": "2026-12-25T23:00:00Z"},
            400,
        )
        self.assertEqual(
            [
                (row["date"], row["end_date"])
                for row in self.get("data/closures")
            ],
            [("2026-12-25", "2026-12-25")],
        )

    def test_a_closure_lasts_366_days_at_most(self):
        """
        Zou and every Kitsu tab list the closed days one by one: a typo in a
        year would make them list centuries of days.
        """
        self.spare_fixtures_from_rollbacks()
        leap_year = self.closure("2028-01-01", "2028-12-31")
        self.closure("2027-01-01", "2028-01-02", expected_status=400)
        self.closure("2026-12-25", "9999-12-31", expected_status=400)
        path = f"data/closures/{leap_year['id']}"
        self.put(path, {"end_date": "2029-01-01"}, 400)
        self.put(path, {"date": "2027-12-31"}, 400)
        self.put(path, {"date": "2028-01-02", "end_date": "2029-01-01"})
        self.assertEqual(
            [
                (row["date"], row["end_date"])
                for row in self.get("data/closures")
            ],
            [("2028-01-02", "2029-01-01")],
        )

    def test_the_description_is_optional(self):
        closure = self.closure("2026-12-25")
        self.assertIsNone(closure["description"])

    def test_the_closure_routes_emit_their_events(self):
        """
        Every open client reloads the closures on these events.
        """
        created = self.capture_events("closure:new")
        closure = self.closure("2026-12-25")
        self.assertEqual(
            [event["closure_id"] for event in created], [closure["id"]]
        )

        updated = self.capture_events("closure:update")
        path = f"data/closures/{closure['id']}"
        self.put(path, {"description": "Christmas"})
        self.assertEqual(
            [event["closure_id"] for event in updated], [closure["id"]]
        )

        deleted = self.capture_events("closure:delete")
        self.delete(path)
        self.assertEqual(
            [event["closure_id"] for event in deleted], [closure["id"]]
        )

    def test_the_context_follows_every_change_at_once(self):
        """
        The closures reach the clients in the user context, memoized for two
        minutes: each write drops that cache, otherwise every user would
        count the working days with the former closures for two minutes.
        """
        self.assertEqual(self.get("data/user/context")["closures"], [])
        christmas = self.closure("2026-12-25", description="Christmas")
        self.closure("2026-05-01", description="Labour Day")
        context = self.get("data/user/context")["closures"]
        self.assertEqual(
            [(row["date"], row["description"]) for row in context],
            [("2026-05-01", "Labour Day"), ("2026-12-25", "Christmas")],
        )

        path = f"data/closures/{christmas['id']}"
        self.put(path, {"end_date": "2026-12-26"})
        context = self.get("data/user/context")["closures"]
        self.assertEqual(context[1]["end_date"], "2026-12-26")

        self.delete(path)
        context = self.get("data/user/context")["closures"]
        self.assertEqual(
            [row["description"] for row in context], ["Labour Day"]
        )

    def test_closures_can_overlap(self):
        """
        A public holiday can fall in a longer closure: both rows stay.
        """
        self.closure("2026-12-21", "2026-12-31", description="Winter closure")
        self.closure("2026-12-25", description="Christmas")
        self.assertEqual(len(self.get("data/closures")), 2)


class ClosureTimeSpentTestCase(ApiDBTestCase):
    """
    Unlike the day off of a person, a closure keeps the hours logged on the
    days it covers: someone may work on a closed day, and that time counts
    as overtime.
    """

    def setUp(self):
        super().setUp()
        self.person_id = str(self.user["id"])
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_task_type()
        self.generate_fixture_task()
        time_spents_service.create_or_update_time_spent(
            str(self.task.id), self.person_id, "2026-12-25", 120
        )

    def test_a_closure_keeps_the_time_logged_on_its_days(self):
        self.post(
            "data/closures",
            {"date": "2026-12-24", "end_date": "2026-12-26"},
        )
        self.assertEqual(
            [
                (str(time_spent.date), time_spent.duration)
                for time_spent in TimeSpent.query.filter_by(
                    person_id=self.user["id"]
                ).all()
            ],
            [("2026-12-25", 120)],
        )
