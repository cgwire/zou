import tempfile

from tests.base import ApiDBTestCase
from zou.app.models.entity import EntityLink
from zou.app.services.shots_service import get_shot


class ImportCsvCastingTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.project.update({"production_type": "tvshow"})
        self.generate_fixture_asset_type()
        self.generate_fixture_asset_types()
        for name, asset_type_id in [
            ("Lake", self.asset_type_environment.id),
            ("Mine", self.asset_type_environment.id),
            ("Boat", self.asset_type_props.id),
            ("Pool", self.asset_type_props.id),
            ("Flowers", self.asset_type_props.id),
            ("Block", self.asset_type_props.id),
            ("Wagon", self.asset_type_props.id),
            ("Victor", self.asset_type_character.id),
            ("John", self.asset_type_character.id),
        ]:
            self.generate_fixture_asset(name, asset_type_id=asset_type_id)
            if name == "Lake":
                self.asset_lake_id = self.asset.id
            if name == "Mine":
                self.asset_mine_id = self.asset.id
            if name == "Victor":
                self.asset_victor_id = self.asset.id

        self.generate_fixture_episode("E01")
        self.generate_fixture_sequence("SEQ01")
        self.e01seq01sh01_id = self.generate_fixture_shot("SH01").id
        self.e01seq01sh02_id = self.generate_fixture_shot("SH02").id
        self.generate_fixture_sequence("SEQ02")
        self.e01seq02sh01_id = self.generate_fixture_shot("SH01").id
        self.generate_fixture_episode("E02")
        self.generate_fixture_sequence("SEQ01")
        self.e02seq01sh01_id = self.generate_fixture_shot("SH01").id
        self.project_id = str(self.project.id)

    def test_import_casting(self):
        path = f"/import/csv/projects/{self.project.id}/casting"
        self.upload_csv(path, "casting")

        assets = self.get(f"data/shots/{self.e01seq01sh01_id}/assets")
        self.assertEqual(len(assets), 2)
        self.assertIn("Victor", [assets[0]["name"], assets[1]["name"]])

        assets = self.get(f"data/shots/{self.e01seq01sh02_id}/assets")
        self.assertEqual(len(assets), 2)

        assets = self.get(f"data/shots/{self.e01seq02sh01_id}/assets")
        self.assertEqual(len(assets), 1)

        assets = self.get(f"data/shots/{self.e02seq01sh01_id}/assets")
        self.assertEqual(len(assets), 2)

        assets = self.get(f"data/assets/{self.asset_lake_id}/assets")
        self.assertEqual(len(assets), 3)
        self.assertIn(
            "Boat", [assets[0]["name"], assets[1]["name"], assets[2]["name"]]
        )

        assets = self.get(f"data/assets/{self.asset_mine_id}/assets")
        self.assertEqual(len(assets), 2)
        self.assertIn("Wagon", [assets[0]["name"], assets[1]["name"]])

        links = EntityLink.query.all()
        self.assertEqual(len(links), 18)

    def test_import_casting_twice(self):
        path = f"/import/csv/projects/{self.project_id}/casting"
        self.upload_csv(path, "casting")
        path = f"/import/csv/projects/{self.project_id}/casting"
        self.upload_csv(path, "casting")
        links = EntityLink.query.all()
        self.assertEqual(len(links), 18)
        self.assertEqual(get_shot(self.e01seq01sh01_id)["nb_entities_out"], 2)

        path = f"/import/csv/projects/{self.project_id}/casting"
        self.upload_csv(path, "casting_02")
        links = EntityLink.query.all()
        self.assertEqual(len(links), 18)
        link = EntityLink.get_by(
            entity_in_id=self.e01seq01sh01_id,
            entity_out_id=self.asset_victor_id,
        )
        self.assertEqual(link.label, "fixed")
        self.assertEqual(get_shot(self.e01seq01sh01_id)["nb_entities_out"], 2)

    def test_a_shot_without_sequence_does_not_stop_the_import(self):
        self.shot.update({"parent_id": None})
        self.upload_csv(
            f"/import/csv/projects/{self.project_id}/casting", "casting"
        )
        self.assertEqual(
            len(EntityLink.get_all_by(entity_in_id=self.e01seq01sh01_id)), 2
        )

    def test_an_asset_name_is_read_in_the_episode_of_the_row(self):
        expected = {self.e01seq01sh01_id: self.asset_victor_id}
        self.generate_fixture_asset(
            "Victor", asset_type_id=self.asset_type_character.id
        )
        self.asset.update({"source_id": self.episode.id})
        expected[self.e02seq01sh01_id] = self.asset.id
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
            file.write(
                "Episode,Parent,Name,Asset Type,Asset,Occurences,Label\n"
                "E01,SEQ01,SH01,Character,Victor,1,fixed\n"
                "E02,SEQ01,SH01,Character,Victor,1,fixed\n"
            )
            file.flush()
            self.upload_file(
                f"/import/csv/projects/{self.project_id}/casting", file.name
            )
        self.assertEqual(
            {
                link.entity_in_id: link.entity_out_id
                for link in EntityLink.query.filter(
                    EntityLink.entity_in_id.in_(expected)
                )
            },
            expected,
        )

    def test_names_that_join_to_the_same_text_stay_distinct(self):
        self.generate_fixture_episode("E03")
        self.generate_fixture_sequence("1")
        first_id = self.generate_fixture_shot("11").id
        self.generate_fixture_sequence("11")
        second_id = self.generate_fixture_shot("1").id
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
            file.write(
                "Episode,Parent,Name,Asset Type,Asset,Occurences,Label\n"
                "E03,1,11,Character,Victor,1,fixed\n"
                "E03,11,1,Environment,Lake,1,fixed\n"
                ",Episode,E03,Environment,Mine,1,fixed\n"
            )
            file.flush()
            self.upload_file(
                f"/import/csv/projects/{self.project_id}/casting", file.name
            )

        for entity_id, expected in [
            (first_id, {self.asset_victor_id}),
            (second_id, {self.asset_lake_id}),
            (
                self.episode.id,
                {self.asset_victor_id, self.asset_lake_id, self.asset_mine_id},
            ),
        ]:
            links = EntityLink.get_all_by(entity_in_id=entity_id)
            self.assertEqual({link.entity_out_id for link in links}, expected)
