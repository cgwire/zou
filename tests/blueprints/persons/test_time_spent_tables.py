from tests.base import ApiDBTestCase
from zou.app.services import (
    persons_service,
    projects_service,
    time_spents_service,
)


class PersonTimeSpentTablesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_person()
        self.generate_fixture_task()

    def create_time_spents(self):
        self.person_id = str(self.person.id)
        self.user_id = self.user["id"]

        task_id = str(self.task.id)
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        shot_task_id = str(self.shot_task.id)

        time_spents_service.create_or_update_time_spent(
            task_id, self.person_id, "2018-06-04", 500
        )
        time_spents_service.create_or_update_time_spent(
            shot_task_id, self.person_id, "2018-06-04", 300
        )
        time_spents_service.create_or_update_time_spent(
            task_id, self.person_id, "2018-06-03", 600
        )
        time_spents_service.create_or_update_time_spent(
            task_id, self.person_id, "2018-05-03", 600
        )
        time_spents_service.create_or_update_time_spent(
            task_id, self.person_id, "2018-05-03", 600
        )
        time_spents_service.create_or_update_time_spent(
            task_id, self.user_id, "2018-06-03", 600
        )

    def test_get_month_table(self):
        self.create_time_spents()
        month_table = self.get("/data/persons/time-spents/month-table/2018")
        self.assertEqual(month_table["6"][self.person_id], 1400)
        self.assertEqual(month_table["6"][self.user_id], 600)
        self.assertNotIn("1", month_table)

    def test_a_year_goes_from_january_first_to_december_31st(self):
        task_id, person_id = str(self.task.id), str(self.person.id)
        for date in ("2017-12-31", "2018-01-01", "2018-12-31", "2019-01-01"):
            time_spents_service.create_or_update_time_spent(
                task_id, person_id, date, 60
            )
        month_table = self.get("/data/persons/time-spents/month-table/2018")
        self.assertEqual(
            month_table, {"1": {person_id: 60}, "12": {person_id: 60}}
        )

    def test_get_day_table(self):
        self.create_time_spents()
        day_table = self.get("/data/persons/time-spents/day-table/2018/06")
        self.assertEqual(day_table["3"][self.person_id], 600)
        self.assertEqual(day_table["4"][self.person_id], 800)
        self.assertEqual(day_table["3"][self.user_id], 600)
        self.assertNotIn("1", day_table)

    def test_get_week_table(self):
        self.create_time_spents()
        week_table = self.get("/data/persons/time-spents/week-table/2018")
        self.assertEqual(week_table["18"][self.person_id], 600)
        self.assertEqual(week_table["22"][self.person_id], 600)
        self.assertEqual(week_table["22"][self.user_id], 600)
        self.assertEqual(week_table["23"][self.person_id], 800)
        self.assertNotIn("1", week_table)

    def test_a_bad_year_or_month_is_refused(self):
        month_path = f"{self.person.id}/time-spents/month/all"
        for path in (
            "time-spents/month-table/0",
            "time-spents/month-table/nope",
            "time-spents/week-table/0",
            "time-spents/week-table/nope",
            "time-spents/day-table/0/6",
            "time-spents/day-table/2018/13",
            "time-spents/day-table/2018/nope",
            f"{month_path}/0/6",
            f"{month_path}/2018/nope",
        ):
            with self.subTest(path=path):
                self.get(f"/data/persons/{path}", 400)

    def test_get_time_spents_by_granularity(self):
        """
        The same 600 seconds on the Tree task, reached through the three
        granularities. May 3rd 2018 is in week 18.
        """
        self.create_time_spents()
        for granularity, period in [
            ("month", "2018/5"),
            ("week", "2018/18"),
            ("day", "2018/5/3"),
        ]:
            with self.subTest(granularity=granularity):
                tasks = self.get(
                    f"/data/persons/{self.person_id}"
                    f"/time-spents/{granularity}/{period}"
                )
                self.assertEqual(len(tasks), 1)
                self.assertEqual(tasks[0]["entity_name"], "Tree")
                self.assertEqual(tasks[0]["duration"], 600)

    def test_a_manager_reads_the_table_of_their_projects_only(self):
        manager = self.generate_fixture_user_manager()
        projects_service.add_team_member(self.project.id, manager["id"])
        other_project = self.generate_fixture_project_standard()
        self.log_in_manager()
        path = "/data/persons/time-spents/month-table/2018?project_id="
        self.get(f"{path}{other_project.id}", 403)
        self.get(f"{path}{self.project.id}")

    def test_a_supervisor_reads_the_table_of_their_departments_only(self):
        self.generate_fixture_department()
        supervisor = self.generate_fixture_user_supervisor()
        projects_service.add_team_member(self.project.id, supervisor["id"])
        persons_service.add_to_department(
            str(self.department.id), supervisor["id"]
        )
        self.log_in_supervisor()
        path = "/data/persons/time-spents/day-table/2018/06?department_id="
        # The scope of the supervisor limits the rows, whatever the filter.
        self.assertEqual(self.get(f"{path}{self.department_animation.id}"), {})
        self.get(f"{path}{self.department.id}")
