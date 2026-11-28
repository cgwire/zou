from tests.base import ApiDBTestCase
from zou.app.models.person import Person
from zou.app.models.preview_file import PreviewFile
from zou.app.services import projects_service


class PlaylistTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_asset()
        self.generate_fixture_task()

        self.annotations = [
            {
                "drawing": {
                    "objects": [
                        {
                            "id": "obj-1",
                            "type": "Path",
                            "path": ["0 0", "0 10"],
                        }
                    ]
                },
                "time": 0,
            }
        ]

    def tearDown(self):
        super().tearDown()
        self.delete_test_folder()

    def test_update_annotations(self):
        preview_file = self.generate_fixture_preview_file().serialize()
        self.put(
            f"actions/preview-files/{preview_file['id']}/update-annotations",
            {"additions": self.annotations, "deletions": [], "updates": []},
        )
        preview_file = self.get(f"data/preview-files/{preview_file['id']}")
        self.assertEqual(preview_file["annotations"], self.annotations)

    def test_update_annotations_rights(self):
        self.generate_fixture_user_client()
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project.id, self.user_client["id"]
        )
        projects_service.add_team_member(
            self.project.id, self.user_cg_artist["id"]
        )
        preview_file = self.generate_fixture_preview_file().serialize()
        self.log_in_client()
        self.put(
            f"actions/preview-files/{preview_file['id']}/update-annotations",
            {"additions": self.annotations},
        )

        self.log_in_cg_artist()
        self.put(
            f"actions/preview-files/{preview_file['id']}/update-annotations",
            {"additions": self.annotations},
            403,
        )

    def test_a_supervisor_of_another_department_annotates_nothing(self):
        preview_file = self.generate_fixture_preview_file().serialize()
        self.generate_fixture_user_supervisor()
        projects_service.add_team_member(
            self.project.id, self.user_supervisor["id"]
        )
        supervisor = Person.get(self.user_supervisor["id"])
        supervisor.departments = [self.department_animation]
        supervisor.save()
        self.log_in_supervisor()
        self.put(
            f"actions/preview-files/{preview_file['id']}/update-annotations",
            {"additions": self.annotations},
            403,
        )
        self.assertEqual(
            PreviewFile.get(preview_file["id"]).annotations,
            preview_file["annotations"],
        )
