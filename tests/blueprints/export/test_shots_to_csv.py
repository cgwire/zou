from tests.base import ApiDBTestCase
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.services import organisation_service


class ShotCsvExportTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()

    def test_export(self):
        csv_shots = self.get_raw(
            f"/export/csv/projects/{self.project.id}/shots.csv"
        )
        expected_result = """Project;Episode;Sequence;Name;Description;Time Spent;Frames;Frame In;Frame Out;FPS;Animation;Assignations\r
Cosmos Landromat;E01;S01;P01;Description Shot 01;0.00;0;0;100;25;opn;John Doe\r\n"""
        self.assertEqual(csv_shots, expected_result)

    def test_export_with_metadata(self):
        self.generate_fixture_metadata_descriptor("Shot")
        self.shot.update(
            {
                "data": {
                    "frame_in": "0",
                    "frame_out": "100",
                    "fps": "25",
                    "contractor": "Contractor 1",
                }
            }
        )
        csv_shots = self.get_raw(
            f"/export/csv/projects/{self.project.id}/shots.csv"
        )
        expected_result = """Project;Episode;Sequence;Name;Description;Time Spent;Frames;Frame In;Frame Out;FPS;Contractor;Animation;Assignations\r
Cosmos Landromat;E01;S01;P01;Description Shot 01;0.00;0;0;100;25;Contractor 1;opn;John Doe\r\n"""
        self.assertEqual(csv_shots, expected_result)

    def test_export_with_a_raw_boolean_and_a_seven_hour_day(self):
        organisation_service.update_organisation(
            organisation_service.get_organisation()["id"], {"hours_by_day": 7}
        )
        self.shot_task.update({"duration": 7 * 60})
        MetadataDescriptor.create(
            project_id=self.project.id,
            name="Approved",
            data_type="boolean",
            field_name="approved",
            entity_type="Shot",
        )
        for value, expected in [(True, "true"), (None, "false")]:
            with self.subTest(value=value):
                self.shot.update({"data": {"approved": value}})
                row = self.get_raw(
                    f"/export/csv/projects/{self.project.id}/shots.csv"
                ).splitlines()[1]
                self.assertEqual(row.split(";")[5], "1.00")
                self.assertEqual(row.split(";")[10], expected)
