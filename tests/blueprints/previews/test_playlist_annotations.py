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

    def test_update_annotations_refuses_an_entry_without_time(self):
        preview_file = self.generate_fixture_preview_file().serialize()
        path = f"actions/preview-files/{preview_file['id']}/update-annotations"
        self.put(path, {"additions": self.annotations})
        for field in ("additions", "updates", "deletions"):
            for entry in (
                {"x": 100, "y": 200, "type": "drawing"},
                {"frame": 1, "drawing": {"objects": []}},
                *(
                    {"time": time, "drawing": {"objects": []}}
                    for time in ([1], None, True, "", "abc", "nan", 1e308)
                ),
                "obj-1",
            ):
                with self.subTest(field=field, entry=entry):
                    result = self.put(path, {field: [entry]}, 400)
                    self.assertIn("time", result["message"])
        preview_file = self.get(f"data/preview-files/{preview_file['id']}")
        self.assertEqual(preview_file["annotations"], self.annotations)

    def test_update_annotations_refuses_a_drawing_of_a_bad_shape(self):
        preview_file = self.generate_fixture_preview_file().serialize()
        path = f"actions/preview-files/{preview_file['id']}/update-annotations"
        self.put(path, {"additions": self.annotations})
        for field, entry in (
            ("additions", {"time": 1}),
            ("additions", {"time": 0, "drawing": None}),
            ("additions", {"time": 1, "drawing": "x"}),
            ("additions", {"time": 1, "drawing": {"objects": None}}),
            (
                "additions",
                {"time": 1, "drawing": {"objects": [{"id": ["x"]}]}},
            ),
            ("updates", {"time": 0, "drawing": {"objects": [5]}}),
            ("updates", {"time": 0, "drawing": {"objects": [{"id": {}}]}}),
            ("deletions", {"time": 0, "objects": 5}),
        ):
            with self.subTest(field=field, entry=entry):
                self.put(path, {field: [entry]}, 400)
        preview_file = self.get(f"data/preview-files/{preview_file['id']}")
        self.assertEqual(preview_file["annotations"], self.annotations)

    def test_update_annotations_takes_a_deletion_by_any_id(self):
        """
        Kitsu sends a null as the ID of an old object that has none. An
        object stored with a list as ID must stay removable.
        """
        preview_file = self.generate_fixture_preview_file()
        PreviewFile.get(preview_file.id).update(
            {
                "annotations": [
                    *self.annotations,
                    {
                        "time": 1,
                        "drawing": {
                            "objects": [{"id": ["x"]}, {"id": "keep"}]
                        },
                    },
                ]
            }
        )
        path = f"actions/preview-files/{preview_file.id}/update-annotations"
        addition = {"time": 2, "drawing": {"objects": [{"id": "obj-2"}]}}
        self.put(
            path,
            {
                "additions": [addition],
                "deletions": [
                    {"time": 0, "objects": [None, 5, {"id": "obj-1"}]},
                    {"time": 1, "objects": [["x"]]},
                ],
            },
        )
        preview_file = self.get(f"data/preview-files/{preview_file.id}")
        self.assertEqual(
            preview_file["annotations"],
            [
                *self.annotations,
                {"time": 1, "drawing": {"objects": [{"id": "keep"}]}},
                addition,
            ],
        )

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
