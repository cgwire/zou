from tests.base import ApiDBTestCase
from zou.app.models.organisation import SENSITIVE_FIELDS, Organisation
from zou.app.utils import fields

INVALID_WORKING_DAYS = (
    [1, 1, 1, 1, 1, 0],
    [1, 1, 1, 1, 1, 0, 0, 0],
    [1, 1, 1, 1, 2, 0, 0],
    [1, 1, 1, 1, 0.5, 0, 0],
    [1, 1, 1, 1, "1", 0, 0],
    [1, 1, 1, 1, True, 0, 0],
    [True, True, True, True, True, False, False],
    [0, 0, 0, 0, 0, 0, 0],
    "1111100",
    None,
)


class OrganisationTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.initial_count = len(self.get("data/organisations"))
        self.generate_data(Organisation, 3)

    def test_get_organisations(self):
        organisations = self.get("data/organisations")
        self.assertEqual(len(organisations), self.initial_count + 3)

    def test_get_organisation(self):
        organisation = self.get_first("data/organisations")
        organisation_again = self.get(
            f"data/organisations/{organisation['id']}"
        )
        self.assertEqual(organisation, organisation_again)
        self.get_404(f"data/organisations/{fields.gen_uuid()}")

    def test_create_organisation(self):
        data = {"name": "Test Org", "hours_by_day": 7.5}
        self.organisation = self.post("data/organisations", data)
        self.assertIsNotNone(self.organisation["id"])
        organisations = self.get("data/organisations")
        self.assertEqual(len(organisations), self.initial_count + 4)

    def test_update_organisation(self):
        organisation = self.get_first("data/organisations")
        data = {"hours_by_day": 6.0}
        self.put(f"data/organisations/{organisation['id']}", data)
        organisation_again = self.get(
            f"data/organisations/{organisation['id']}"
        )
        self.assertEqual(
            data["hours_by_day"], organisation_again["hours_by_day"]
        )
        self.put_404(f"data/organisations/{fields.gen_uuid()}", data)

    def test_update_organisation_refuses_a_non_numeric_hours_by_day(self):
        organisation = self.get_first("data/organisations")
        self.put(
            f"data/organisations/{organisation['id']}",
            {"hours_by_day": "abc"},
            400,
        )

    def test_a_new_organisation_works_from_monday_to_friday(self):
        organisation = self.post("data/organisations", {"name": "Test Org"})
        self.assertEqual(organisation["working_days"], [1, 1, 1, 1, 1, 0, 0])

    def test_update_organisation_working_days(self):
        organisation = self.get_first("data/organisations")
        path = f"data/organisations/{organisation['id']}"
        self.put(path, {"working_days": [1, 1, 1, 1, 0, 0, 1]})
        self.assertEqual(self.get(path)["working_days"], [1, 1, 1, 1, 0, 0, 1])

        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        listed = self.get_listed_organisation(organisation["id"])
        self.assertEqual(listed["working_days"], [1, 1, 1, 1, 0, 0, 1])

    def test_update_organisation_working_days_of_mixed_types(self):
        # JSON lets a client send 1 and 1.0 in the same week
        organisation = self.get_first("data/organisations")
        path = f"data/organisations/{organisation['id']}"
        self.put(path, {"working_days": [1, 1.0, 1, 1, 0, 0.0, 1]})
        self.assertEqual(self.get(path)["working_days"], [1, 1, 1, 1, 0, 0, 1])

    def test_update_organisation_refuses_invalid_working_days(self):
        organisation = self.get_first("data/organisations")
        path = f"data/organisations/{organisation['id']}"
        self.put(path, {"working_days": [1, 1, 1, 1, 1, 1, 0]})
        for working_days in INVALID_WORKING_DAYS:
            with self.subTest(working_days=working_days):
                self.put(path, {"working_days": working_days}, 400)
        self.assertEqual(self.get(path)["working_days"], [1, 1, 1, 1, 1, 1, 0])

    def test_create_organisation_working_days(self):
        organisation = self.post(
            "data/organisations",
            {"name": "Test Org", "working_days": [1, 1.0, 1, 1, 0, 0.0, 1]},
        )
        path = f"data/organisations/{organisation['id']}"
        self.assertEqual(self.get(path)["working_days"], [1, 1, 1, 1, 0, 0, 1])

    def test_create_organisation_refuses_invalid_working_days(self):
        for working_days in INVALID_WORKING_DAYS:
            with self.subTest(working_days=working_days):
                self.post(
                    "data/organisations",
                    {"name": "Test Org", "working_days": working_days},
                    400,
                )
        organisations = self.get("data/organisations")
        self.assertEqual(len(organisations), self.initial_count + 3)

    def test_chat_tokens_are_admin_only(self):
        organisation = Organisation.query.first()
        organisation.update({field: "a-secret" for field in SENSITIVE_FIELDS})
        organisation_id = str(organisation.id)

        listed = self.get_listed_organisation(organisation_id)
        for field in SENSITIVE_FIELDS:
            self.assertEqual(listed[field], "a-secret")

        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        listed = self.get_listed_organisation(organisation_id)
        alone = self.get(f"data/organisations/{organisation_id}")
        for field in SENSITIVE_FIELDS:
            self.assertNotIn(field, listed)
            self.assertNotIn(field, alone)

    def test_chat_tokens_are_not_filterable(self):
        # Hiding the tokens from the payload is not enough: filters run
        # before serialization, so they stay answerable by equality. The
        # filter is refused, not dropped, so the answer is never a wider
        # result set the caller could read as a match.
        organisation = Organisation.query.first()
        organisation.update({field: "a-secret" for field in SENSITIVE_FIELDS})

        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        for field in SENSITIVE_FIELDS:
            self.get(f"data/organisations?{field}=a-secret", 400)

    def get_listed_organisation(self, organisation_id):
        return next(
            organisation
            for organisation in self.get("data/organisations")
            if organisation["id"] == organisation_id
        )

    def test_delete_organisation(self):
        organisations = self.get("data/organisations")
        self.assertEqual(len(organisations), self.initial_count + 3)
        organisation = organisations[0]
        self.delete(f"data/organisations/{organisation['id']}")
        organisations = self.get("data/organisations")
        self.assertEqual(len(organisations), self.initial_count + 2)
        self.delete_404(f"data/organisations/{fields.gen_uuid()}")
