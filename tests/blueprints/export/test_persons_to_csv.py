from tests.base import ApiDBTestCase
from zou.app.models.person import Person
from zou.app.models.studio import Studio


class PersonsCsvExportTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        # Creates departments "Modeling" and "Animation".
        self.generate_fixture_department()
        studio = Studio.create(name="Test Studio", color="#000000")
        self.person = self.generate_fixture_person(country="fr")
        self.person.update(
            {
                "position": "lead",
                "seniority": "senior",
                "daily_salary": 300,
                "studio_id": studio.id,
            }
        )
        self.person.set_departments(
            [self.department.id, self.department_animation.id]
        )

    def test_export(self):
        # Two extra fixtures pin the export ordering in the same assertion:
        # - "Aaron Zzz" would land last under a last_name-primary sort, so
        #   its first position proves the sort is first-name primary.
        # - "bob" (lower-case) would land after "John" under a case-sensitive
        #   byte-order sort (a-z > A-Z); interleaving it between "Aaron" and
        #   "John" proves the sort is case-insensitive.
        Person.create(
            first_name="Aaron", last_name="Zzz", email="aaron.zzz@example.com"
        )
        Person.create(
            first_name="bob", last_name="Aaa", email="bob.aaa@example.com"
        )
        csv_persons = self.get_raw("/export/csv/persons.csv")
        expected_result = (
            "First Name;Last Name;Email;Phone;Role;Departments;Studio;"
            "Country;Contract Type;Position;Seniority;Daily Salary;Active\r\n"
            "Aaron;Zzz;aaron.zzz@example.com;;user;;;;open-ended;artist;mid;0;"
            "yes\r\n"
            "bob;Aaa;bob.aaa@example.com;;user;;;;open-ended;artist;mid;0;"
            "yes\r\n"
            "John;Did;john.did@example.com;;admin;;;;open-ended;artist;mid;0;"
            "yes\r\n"
            "John;Doe;john.doe@example.com;;user;Animation,Modeling;"
            "Test Studio;FR;open-ended;lead;senior;300;yes\r\n"
        )
        self.assertEqual(csv_persons, expected_result)

    def test_the_salary_is_for_the_admins(self):
        self.generate_fixture_user_manager()
        self.log_in_manager()
        csv_persons = self.get_raw("/export/csv/persons.csv")
        self.assertNotIn("Daily Salary", csv_persons)
        self.assertIn(
            "John;Doe;john.doe@example.com;;user;Animation,Modeling;"
            "Test Studio;FR;open-ended;lead;senior;yes\r\n",
            csv_persons,
        )

    def test_artist_and_supervisor_cannot_export_the_studio_data(self):
        self.generate_fixture_user_cg_artist()
        self.generate_fixture_user_supervisor()
        for log_in in [self.log_in_cg_artist, self.log_in_supervisor]:
            log_in()
            for path in [
                "export/csv/persons.csv",
                "export/csv/projects.csv",
                "export/csv/tasks.csv",
                "export/csv/time-spents.csv",
                "export/csv/task-types.csv",
            ]:
                with self.subTest(role=log_in.__name__, path=path):
                    self.get_raw(path, 403)
