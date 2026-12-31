import tempfile

from tests.base import ApiDBTestCase
from zou.app.models.entity import Entity, EntityLink
from zou.app.models.project import Project
from zou.app.services import breakdown_service, projects_service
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

    def import_text(self, content, code=201):
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
            file.write(content)
            file.flush()
            return self.upload_file(
                f"/import/csv/projects/{self.project_id}/casting",
                file.name,
                code,
            )

    def import_lines(self, *lines, code=201):
        header = "Episode,Parent,Name,Asset Type,Asset,Occurences,Label"
        return self.import_text("\n".join([header, *lines, ""]), code)

    def get_links(self, entity_id):
        return {
            link.entity_out_id: (link.nb_occurences, link.label)
            for link in EntityLink.get_all_by(entity_in_id=entity_id)
        }

    def generate_library_asset(self, name, library="Library"):
        """
        Create a prop that the production with the given name shares.
        """
        project = Project.get_by(name=library) or Project.create(
            name=library, project_status_id=self.open_status.id
        )
        asset = self.generate_fixture_asset(
            name, asset_type_id=self.asset_type_props.id, project_id=project.id
        )
        asset.update({"is_shared": True})
        return asset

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

    def test_an_exported_casting_comes_back_with_its_library_assets(self):
        chair = self.generate_library_asset("Chair")
        casting = {
            self.asset_victor_id: (1, "animate"),
            chair.id: (2, "fixed"),
        }
        breakdown_service.update_casting(
            self.e01seq01sh01_id,
            [
                {"asset_id": asset_id, "nb_occurences": count, "label": label}
                for asset_id, (count, label) in casting.items()
            ],
        )
        exported = self.get_raw(
            f"/export/csv/projects/{self.project_id}/casting.csv"
            "?is_shot_casting=true"
        )

        self.import_text(exported.replace(";2;", ";3;"))
        self.assertEqual(
            self.get_links(self.e01seq01sh01_id),
            {**casting, chair.id: (3, "fixed")},
        )

        # Shared, the asset comes back even if no shot casts it any more.
        breakdown_service.update_casting(self.e01seq01sh01_id, [])
        self.import_text(exported)
        self.assertEqual(self.get_links(self.e01seq01sh01_id), casting)

    def test_an_asset_of_the_production_wins_over_the_library(self):
        shared_boat = self.generate_library_asset("Boat")
        line = "E01,SEQ01,SH01,Props,Boat,1,fixed"

        self.import_lines(line)
        (own_boat_id,) = self.get_links(self.e01seq01sh01_id)
        self.assertNotEqual(own_boat_id, shared_boat.id)

        # Removed from the production, it does not hide the shared one.
        Entity.get(own_boat_id).update({"canceled": True})
        self.import_lines(line)
        self.assertEqual(
            set(self.get_links(self.e01seq01sh01_id)),
            {own_boat_id, shared_boat.id},
        )

    def generate_removed_asset_and_homonym(self):
        """
        Create a prop removed from E01, and one with the same name in E02.
        """
        removed, other = [
            self.generate_fixture_asset(
                "Table", asset_type_id=self.asset_type_props.id
            )
            for _ in range(2)
        ]
        removed.update(
            {"source_id": Entity.get_by(name="E01").id, "canceled": True}
        )
        other.update({"source_id": self.episode.id})
        return removed, other

    def test_a_line_on_a_removed_asset_changes_no_other_one(self):
        removed, other = self.generate_removed_asset_and_homonym()
        self.import_lines(
            "E01,SEQ01,SH01,Props,Table,2,fixed",
            "E01,Props,Table,Props,Boat,2,fixed",
        )
        self.assertEqual(
            self.get_links(self.e01seq01sh01_id), {removed.id: (2, "fixed")}
        )
        self.assertEqual(len(self.get_links(removed.id)), 1)
        self.assertEqual(self.get_links(other.id), {})

    def test_a_line_finds_the_asset_that_replaced_a_removed_one(self):
        _, other = self.generate_removed_asset_and_homonym()
        main_pack = self.generate_fixture_asset(
            "Table", asset_type_id=self.asset_type_props.id
        )
        shared = self.generate_library_asset("Table")
        shot_id = self.e01seq01sh01_id
        line = "E01,SEQ01,SH01,Props,Table,2,fixed"
        for asset in (main_pack, other):
            breakdown_service.update_casting(
                shot_id, [{"asset_id": asset.id, "nb_occurences": 1}]
            )
            self.import_lines(line)
            self.assertEqual(self.get_links(shot_id), {asset.id: (2, "fixed")})

        # The shot casts neither: the main pack comes first, then the library.
        breakdown_service.update_casting(shot_id, [])
        self.import_lines(line)
        self.assertEqual(set(self.get_links(shot_id)), {main_pack.id})
        main_pack.update({"canceled": True})
        self.import_lines(line)
        self.assertEqual(
            set(self.get_links(shot_id)), {main_pack.id, shared.id}
        )

    def test_a_removed_asset_gives_way_to_another_one(self):
        removed, other = self.generate_removed_asset_and_homonym()
        self.generate_fixture_episode("E03")
        self.generate_fixture_sequence("SEQ01")
        e03_shot_id = self.generate_fixture_shot("SH01").id
        self.import_lines("E03,SEQ01,SH01,Props,Table,1,fixed")
        self.assertEqual(set(self.get_links(e03_shot_id)), {other.id})

        other.update({"source_id": removed.source_id})
        removed.update({"description": "Broken"})
        self.import_lines("E01,SEQ01,SH01,Props,Table,1,fixed")
        self.assertEqual(set(self.get_links(self.e01seq01sh01_id)), {other.id})

    def test_a_library_asset_is_found_among_its_homonyms(self):
        first = self.generate_library_asset("Chair", "Season 1")
        second = self.generate_library_asset("chair", "Season 2")
        # The production casts neither: the exact name tells which one.
        self.import_lines("E01,SEQ01,SH01,Props,chair,1,fixed")
        self.assertEqual(
            set(self.get_links(self.e01seq01sh01_id)), {second.id}
        )

        # It casts one of them, which wins whatever the case of the name.
        self.import_lines("E01,SEQ01,SH02,Props,Chair,1,fixed")
        self.assertEqual(
            set(self.get_links(self.e01seq01sh02_id)), {second.id}
        )

        # It casts both: the exact name, even if the shot casts the other one.
        breakdown_service.create_casting_link(self.e01seq02sh01_id, first.id)
        self.import_lines("E01,SEQ01,SH01,Props,Chair,1,fixed")
        self.assertEqual(
            set(self.get_links(self.e01seq01sh01_id)), {first.id, second.id}
        )

    def test_a_name_that_several_library_assets_have_is_refused(self):
        self.generate_library_asset("Chair", "Season 1")
        self.generate_library_asset("Chair", "Season 2")
        result = self.import_lines(
            "E01,SEQ01,SH01,Props,Boat,1,fixed",
            # No shot has this name: the line imports nothing, as before.
            "E01,SEQ01,SH99,Props,Chair,1,fixed",
            "E01,SEQ01,SH01,Props,Chair,1,fixed",
            code=400,
        )
        self.assertEqual(
            result["message"], "Several library assets are named 'Chair'"
        )
        self.assertEqual(result["line_number"], 4)
        self.assertEqual(len(self.get_links(self.e01seq01sh01_id)), 1)

    def test_each_shot_keeps_its_own_library_homonym(self):
        chairs = [
            self.generate_library_asset("Chair", library)
            for library in ("Season 1", "Season 2")
        ]
        shot_ids = [self.e01seq01sh01_id, self.e01seq01sh02_id]
        for shot_id, chair in zip(shot_ids, chairs):
            breakdown_service.create_casting_link(shot_id, chair.id, 1)
        exported = self.get_raw(
            f"/export/csv/projects/{self.project_id}/casting.csv"
            "?is_shot_casting=true"
        )

        self.import_text(exported.replace(";1;", ";2;"))
        for shot_id, chair in zip(shot_ids, chairs):
            self.assertEqual(self.get_links(shot_id), {chair.id: (2, "")})

        # Nothing tells which one goes to a shot that casts neither, or to
        # the episode, which casts both.
        self.import_lines("E01,SEQ02,SH01,Props,Chair,1,fixed", code=400)
        self.import_lines(",Episode,E01,Props,Chair,1,fixed", code=400)

    def test_the_other_assets_of_other_productions_are_not_cast(self):
        private = self.generate_library_asset("Private")
        private.update({"is_shared": False})
        removed = self.generate_library_asset("Removed")
        removed.update({"canceled": True})
        self.import_lines(
            "E01,SEQ01,SH01,Props,Private,1,fixed",
            "E01,SEQ01,SH01,Props,Removed,1,fixed",
        )
        self.assertEqual(self.get_links(self.e01seq01sh01_id), {})

        # The production keeps the asset that it cast while it was shared.
        breakdown_service.create_casting_link(self.e01seq01sh01_id, private.id)
        self.import_lines("E01,SEQ01,SH01,Props,Private,4,fixed")
        self.assertEqual(
            self.get_links(self.e01seq01sh01_id), {private.id: (4, "fixed")}
        )

    def test_a_manager_finds_the_shared_assets_of_their_productions(self):
        chair = self.generate_library_asset("Chair")
        manager_id = self.generate_fixture_user_manager()["id"]
        projects_service.add_team_member(self.project_id, manager_id)
        self.log_in_manager()
        self.import_lines("E01,SEQ01,SH01,Props,Chair,1,fixed")
        self.assertEqual(self.get_links(self.e01seq01sh01_id), {})

        # A client of the library production does not see its assets.
        library_id = str(chair.project_id)
        projects_service.add_team_member(library_id, manager_id, "client")
        self.import_lines("E01,SEQ01,SH01,Props,Chair,1,fixed")
        self.assertEqual(self.get_links(self.e01seq01sh01_id), {})

        projects_service.remove_team_member(library_id, manager_id)
        projects_service.add_team_member(library_id, manager_id)
        self.import_lines("E01,SEQ01,SH01,Props,Chair,1,fixed")
        self.assertEqual(
            self.get_links(self.e01seq01sh01_id), {chair.id: (1, "fixed")}
        )

        # Once cast in the production, every manager of it can change it.
        projects_service.remove_team_member(library_id, manager_id)
        self.import_lines("E01,SEQ01,SH01,Props,Chair,2,fixed")
        self.assertEqual(
            self.get_links(self.e01seq01sh01_id), {chair.id: (2, "fixed")}
        )

    def test_the_casting_of_a_library_asset_does_not_change(self):
        chair = self.generate_library_asset("Chair")
        self.import_lines("MP,Props,Chair,Props,Boat,1,fixed")
        self.assertEqual(self.get_links(chair.id), {})

    def test_a_file_without_label_keeps_the_labels(self):
        self.import_lines(
            "E01,SEQ01,SH01,Character,Victor,1,animate",
            "E01,SEQ01,SH01,Environment,Mine,1,",
        )
        self.import_text(
            "Episode,Parent,Name,Asset Type,Asset,Occurences\n"
            "E01,SEQ01,SH01,Character,Victor,3\n"
            "E01,SEQ01,SH01,Environment,Mine,3\n"
            "E01,SEQ01,SH01,Environment,Lake,1\n"
        )
        self.assertEqual(
            self.get_links(self.e01seq01sh01_id),
            {
                self.asset_victor_id: (3, "animate"),
                self.asset_mine_id: (3, ""),
                self.asset_lake_id: (1, "fixed"),
            },
        )

    def test_a_missing_cell_reads_as_an_empty_one(self):
        self.import_lines(
            "E01,SEQ01,SH01,Character,Victor,2,animate",
            "E01,SEQ01,SH02,Character,Victor,2,animate",
        )
        self.import_text(
            '"Episode";"Parent";"Name";"Asset Type";"Asset";"Occurences";'
            '"Label"\n'
            '"E01";"SEQ01";"SH01";"Character";"Victor";"";""\n'
            '"E01";"SEQ01";"SH02";"Character";"Victor"\n'
        )
        for shot_id in (self.e01seq01sh01_id, self.e01seq01sh02_id):
            self.assertEqual(
                self.get_links(shot_id), {self.asset_victor_id: (1, "")}
            )
