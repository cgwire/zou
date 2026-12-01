from tests.base import ApiDBTestCase
from zou.app.services import projects_service


class AssetsCsvExportTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_task()

    def test_get_asset_csv(self):
        csv_assets = self.get_raw(
            f"/export/csv/projects/{self.project.id}/assets.csv"
        )
        expected_result = """Project;Type;Name;Description;Time Spent;Shaders;Assignations\r
Cosmos Landromat;Props;Tree;Description Tree;0.10;opn;John Doe\r\n"""
        self.assertEqual(csv_assets, expected_result)

    def test_get_asset_csv_with_metadata(self):
        self.generate_fixture_metadata_descriptor()
        self.asset.update({"data": {"contractor": "Contractor 1"}})
        csv_assets = self.get_raw(
            f"/export/csv/projects/{self.project.id}/assets.csv"
        )
        expected_result = """Project;Type;Name;Description;Time Spent;Contractor;Shaders;Assignations\r
Cosmos Landromat;Props;Tree;Description Tree;0.10;Contractor 1;opn;John Doe\r\n"""
        self.assertEqual(csv_assets, expected_result)

    def get_project_exports(self):
        return [
            f"export/csv/projects/{self.project.id}/{name}.csv"
            for name in ["assets", "shots", "casting", "edits"]
        ]

    def test_vendor_of_the_project_cannot_export_it(self):
        self.generate_fixture_user_vendor()
        projects_service.add_team_member(
            self.project.id, self.user_vendor["id"]
        )
        self.log_in_vendor()
        for path in self.get_project_exports():
            with self.subTest(path=path):
                self.get_raw(path, 403)

    def test_artist_out_of_the_project_cannot_export_it(self):
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        for path in self.get_project_exports():
            with self.subTest(path=path):
                self.get_raw(path, 403)
