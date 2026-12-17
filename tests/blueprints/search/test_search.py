import pytest

from tests.base import ApiDBTestCase, indexer_is_up
from zou.app.services import (
    index_service,
    metadata_descriptors_service,
    projects_service,
    tasks_service,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not indexer_is_up(),
        reason="Needs a running Meilisearch (integration test)",
    ),
]


class AssetSearchTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        # John Doe is the second person the "john" searches count, next to
        # the John Did every test logs in as. Nothing reads self.person.
        self.generate_fixture_person()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot(name="SH001")
        self.generate_fixture_asset_character()
        self.generate_fixture_asset_character("Sprite")
        self.generate_fixture_asset_character("Cat")
        self.generate_fixture_asset_character("Dog")
        self.generate_fixture_asset_character("Fox")
        self.generate_fixture_asset_character("Lémo")
        self.generate_fixture_asset_character("L'ustensile")
        self.project_ids = [str(self.project.id)]
        self.asset_type_id = str(self.asset_type.id)
        self.wait_for_the_indexer()
        index_service.reset_index()

    def create_girafe_asset(self):
        return self.post(
            f"data/projects/{self.project_id}/asset-types/{self.asset_type_id}/assets/new",
            {"name": "Girafe", "description": ""},
        )

    def create_person_alicia(self):
        return self.post(
            "data/persons",
            {
                "email": "alicia@example.com",
                "first_name": "Alicia",
                "last_name": "Parker",
                "role": "manager",
            },
        )

    def create_shot_pl004(self):
        return self.post(
            f"data/projects/{self.project_id}/shots",
            {"name": "pl004", "sequence_id": str(self.sequence.id)},
        )

    def test_search_assets_exact(self):
        assets = self.post("data/search", {"query": "rabbit"}, 200)["assets"]
        self.assertEqual(len(assets), 1)

    def test_search_assets_not_allowed(self):
        self.generate_fixture_user_manager()
        self.log_in_manager()
        assets = self.post("data/search", {"query": "rabbit"}, 200)["assets"]
        self.assertEqual(assets, [])

    def test_an_admin_searches_in_a_closed_project_only(self):
        self.generate_fixture_project_closed_status()
        self.project.update({"project_status_id": self.closed_status.id})
        projects_service.clear_project_cache(str(self.project.id))
        for project_id, count in [
            (str(self.project.id), 1),
            ("00000000-0000-0000-0000-000000000000", 0),
            (None, 0),
        ]:
            with self.subTest(project_id=project_id):
                assets = self.post(
                    "data/search",
                    {"query": "rabbit", "project_id": project_id},
                    200,
                )["assets"]
                self.assertEqual(len(assets), count)

    def test_search_assets_partial(self):
        assets = self.post("data/search", {"query": "rab"}, 200)["assets"]
        self.assertEqual(len(assets), 1)
        assets = self.post("data/search", {"query": "usten"}, 200)["assets"]
        self.assertEqual(len(assets), 1)

    def test_search_assets_after_creation(self):
        assets = self.post("data/search", {"query": "girafe"}, 200)["assets"]
        self.assertEqual(assets, [])
        self.create_girafe_asset()
        assets = self.post("data/search", {"query": "girafe"}, 200)["assets"]
        self.assertEqual(len(assets), 1)

    def test_search_assets_after_update(self):
        asset = self.create_girafe_asset()
        assets = index_service.search_assets("girafe")
        self.assertEqual(len(assets), 1)
        self.put(f"data/entities/{asset['id']}", {"name": "Elephant"})
        assets = self.post("data/search", {"query": "girafe"}, 200)["assets"]
        self.assertEqual(assets, [])
        assets = self.post("data/search", {"query": "elephant"}, 200)["assets"]
        self.assertEqual(len(assets), 1)

    def test_search_assets_after_deletion(self):
        asset = self.create_girafe_asset()
        assets = self.post("data/search", {"query": "girafe"}, 200)["assets"]
        self.assertEqual(len(assets), 1)
        self.delete(f"data/entities/{asset['id']}")
        assets = self.post("data/search", {"query": "girafe"}, 200)["assets"]
        self.assertEqual(assets, [])
        asset = self.create_girafe_asset()
        self.delete(f"data/assets/{asset['id']}")
        assets = self.post("data/search", {"query": "girafe"}, 200)["assets"]
        self.assertEqual(assets, [])

    def test_search_persons(self):
        persons = self.post("data/search", {"query": "john"}, 200)["persons"]
        self.assertEqual(len(persons), 2)

    def test_search_persons_is_minimal_for_non_admin(self):
        persons = self.post("data/search", {"query": "john"}, 200)["persons"]
        self.assertIn("email", persons[0])

        self.generate_fixture_user_manager()
        self.log_in_manager()
        persons = self.post("data/search", {"query": "john"}, 200)["persons"]
        self.assertEqual(len(persons), 2)
        for field in ["email", "phone", "daily_salary", "expiration_date"]:
            self.assertNotIn(field, persons[0])

    def test_search_persons_after_creation(self):
        persons = self.post("data/search", {"query": "alicia"}, 200)["persons"]
        self.assertEqual(persons, [])
        self.create_person_alicia()
        persons = self.post("data/search", {"query": "alicia"}, 200)["persons"]
        self.assertEqual(len(persons), 1)

    def test_search_persons_after_update(self):
        person = self.create_person_alicia()
        persons = self.post("data/search", {"query": "alicia"}, 200)["persons"]
        self.assertEqual(len(persons), 1)
        self.put(f"data/persons/{person['id']}", {"first_name": "Ann"})
        persons = self.post("data/search", {"query": "ann"}, 200)["persons"]
        self.assertEqual(len(persons), 1)
        persons = self.post("data/search", {"query": "alicia"}, 200)["persons"]
        self.assertEqual(persons, [])

    def test_search_persons_after_deletion(self):
        person = self.create_person_alicia()
        persons = self.post("data/search", {"query": "alicia"}, 200)["persons"]
        self.assertEqual(len(persons), 1)
        self.delete(f"data/persons/{person['id']}")
        persons = self.post("data/search", {"query": "alicia"}, 200)["persons"]
        self.assertEqual(persons, [])

    def test_search_shots_exact(self):
        shots = self.post("data/search", {"query": "sh001"}, 200)["shots"]
        self.assertEqual(len(shots), 1)

    def test_search_shots_not_allowed(self):
        self.generate_fixture_user_manager()
        self.log_in_manager()
        assets = self.post("data/search", {"query": "sh001"}, 200)["shots"]
        self.assertEqual(assets, [])

    def test_search_shots_partial(self):
        shots = self.post("data/search", {"query": "sH00"}, 200)["shots"]
        self.assertEqual(len(shots), 1)

    def test_search_shots_after_creation(self):
        shots = self.post("data/search", {"query": "pl004"}, 200)["shots"]
        self.assertEqual(shots, [])
        self.create_shot_pl004()
        shots = self.post("data/search", {"query": "pl004"}, 200)["shots"]
        self.assertEqual(len(shots), 1)

    def test_search_offset(self):
        for i in range(1, 11):
            self.generate_fixture_asset_character(f"Offset{i}")
        self.wait_for_the_indexer()
        index_service.reset_index()
        assets = self.post(
            "data/search",
            {
                "query": "Offset",
                "limit": 4,
            },
            200,
        )["assets"]
        self.assertEqual(len(assets), 4)
        assets = self.post(
            "data/search",
            {
                "query": "Offset",
                "limit": 4,
                "offset": 4,
            },
            200,
        )["assets"]
        self.assertEqual(len(assets), 4)
        assets = self.post(
            "data/search",
            {
                "query": "Offset",
                "limit": 4,
                "offset": 8,
            },
            200,
        )["assets"]
        self.assertEqual(len(assets), 2)


class VendorSearchTestCase(ApiDBTestCase):
    """
    A vendor reads through the index what they read through the listings:
    only the entities they hold a task on, without the metadata reserved to
    departments they are not part of.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset(name="Girafe")
        self.generate_fixture_asset_character("Chameau")
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        self.generate_fixture_task()

        project_id = str(self.project.id)
        self.generate_fixture_user_vendor()
        person_id = self.user_vendor["id"]
        projects_service.add_team_member(project_id, person_id)
        projects_service.clear_project_cache(project_id)
        # The vendor works on Girafe. Chameau is another asset of the same
        # production, and none of their business.
        tasks_service.assign_task(str(self.task.id), person_id)
        metadata_descriptors_service.add_metadata_descriptor(
            project_id,
            "Asset",
            "Contractor",
            "list",
            ["value 1"],
            False,
            [str(self.department.id)],
        )
        for asset in [self.asset, self.asset_character]:
            asset.update({"data": {"contractor": "secret"}})
        self.wait_for_the_indexer()
        index_service.reset_index()
        self.log_in_vendor()

    def search_assets(self, query):
        return self.post(
            "data/search", {"query": query, "index_names": ["assets"]}, 200
        )["assets"]

    def test_an_asset_they_work_on_comes_back(self):
        self.assertEqual(
            [asset["name"] for asset in self.search_assets("Gira")], ["Girafe"]
        )

    def test_an_asset_they_do_not_work_on_does_not(self):
        self.assertEqual(self.search_assets("Cham"), [])

    def test_a_descriptor_of_another_department_is_left_out(self):
        asset = self.search_assets("Gira")[0]

        self.assertNotIn("contractor", asset["data"])
