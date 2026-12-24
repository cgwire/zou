from tests.base import ApiDBTestCase
from zou.app.services import metadata_descriptors_service, projects_service


class ShotAssetsTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()

    def test_get_shot_assets(self):
        assets = self.get(f"data/shots/{self.shot.id}/assets")
        self.assertEqual(assets, [])

        self.shot.entities_out = [self.asset]
        self.shot.save()
        assets = self.get(f"data/shots/{self.shot.id}/assets")
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["type"], "Asset")

    def test_a_client_does_not_read_the_studio_metadata(self):
        project_id = str(self.project.id)
        for name, for_client in [("Cost", False), ("Mood", True)]:
            metadata_descriptors_service.add_metadata_descriptor(
                project_id, "Asset", name, "string", [], for_client
            )
        self.generate_fixture_asset_character()
        self.asset_character.update({"data": {"cost": "9", "mood": "dark"}})
        for entity in [self.shot, self.asset]:
            entity.entities_out = [self.asset_character]
            entity.save()
        paths = [
            f"data/shots/{self.shot.id}/assets",
            f"data/assets/{self.asset.id}/assets",
        ]
        self.generate_fixture_user_client()
        projects_service.add_team_member(project_id, self.user_client["id"])

        for path in paths:
            self.assertEqual(self.get(path)[0]["data"]["cost"], "9")
        self.log_in_client()
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0]["data"], {"mood": "dark"})
