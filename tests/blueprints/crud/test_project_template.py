from tests.base import ApiDBTestCase
from zou.app.models.project_template import ProjectTemplate
from zou.app.utils import fields


class ProjectTemplateTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        ProjectTemplate.create(
            name="Short Film", description="Default short-film setup"
        )
        ProjectTemplate.create(
            name="TV Show", description="Episodic show setup"
        )
        ProjectTemplate.create(name="VFX Bid", description="Bidding template")

    def test_get_project_templates(self):
        templates = self.get("data/project-templates")
        self.assertEqual(len(templates), 3)

    def test_get_project_template(self):
        template = self.get_first("data/project-templates")
        again = self.get(f"data/project-templates/{template['id']}")
        self.assertEqual(template["id"], again["id"])
        self.get_404(f"data/project-templates/{fields.gen_uuid()}")

    def test_create_project_template(self):
        data = {
            "name": "Animated Series",
            "description": "Reusable animated series setup",
            "fps": "24",
            "ratio": "2.39:1",
            "resolution": "2048x858",
            "production_type": "tvshow",
            "production_style": "3d",
        }
        template = self.post("data/project-templates", data)
        self.assertIsNotNone(template["id"])
        self.assertEqual(template["name"], "Animated Series")
        self.assertEqual(template["fps"], "24")
        # Unset, the bitrates follow the instance ones.
        self.assertIsNone(template["hd_bitrate_compression"])
        self.assertIsNone(template["ld_bitrate_compression"])

        templates = self.get("data/project-templates")
        self.assertEqual(len(templates), 4)

    def test_create_project_template_without_name(self):
        result = self.post("data/project-templates", {}, 400)
        self.assertEqual(result["message"], "name is required")

    def test_create_project_template_with_a_column_of_a_bad_type(self):
        # The creation let the database error through as a 500, where the
        # update answers a 400.
        self.spare_fixtures_from_rollbacks()
        nb_templates = len(self.get("data/project-templates"))
        result = self.post(
            "data/project-templates",
            {"name": "Series", "is_clients_isolated": "abc"},
            400,
        )
        self.assertEqual(
            result["message"],
            "One of the provided values has an invalid format.",
        )
        self.assertEqual(len(self.get("data/project-templates")), nb_templates)

    def test_update_project_template_relation_that_is_not_an_id(self):
        template = self.get_first("data/project-templates")
        path = f"data/project-templates/{template['id']}"
        background_id = str(self.generate_fixture_preview_background_file().id)
        self.put(path, {"preview_background_files": [background_id]})
        self.spare_fixtures_from_rollbacks()
        for value in ({"id": None}, {}, 5, "x", {"id": "x"}):
            with self.subTest(value=value):
                self.put(path, {"preview_background_files": [value]}, 400)
                self.assertEqual(
                    self.get(path)["preview_background_files"],
                    [background_id],
                )

    def test_create_and_update_project_template_fps(self):
        self.post(
            "data/project-templates", {"name": "Feature", "fps": "0"}, 400
        )
        template = self.post(
            "data/project-templates", {"name": "Feature", "fps": "23.976"}
        )
        path = f"data/project-templates/{template['id']}"
        for fps in ("0", "-1", "abc"):
            self.put(path, {"fps": fps}, 400)
        self.put(path, {"fps": "24.00"})

    def test_create_project_template_duplicate_name_fails(self):
        self.post(
            "data/project-templates",
            {"name": "Short Film"},
            code=400,
        )

    def test_update_project_template(self):
        template = self.get_first("data/project-templates")
        self.put(
            f"data/project-templates/{template['id']}",
            {"description": "Updated description"},
        )
        again = self.get(f"data/project-templates/{template['id']}")
        self.assertEqual(again["description"], "Updated description")
        path = f"data/project-templates/{template['id']}"
        self.put(path, {"hd_bitrate_compression": 29}, 400)
        self.put(path, {"hd_bitrate_compression": 10})
        self.put(path, {"ld_bitrate_compression": 12}, 400)
        self.put(path, {"ld_bitrate_compression": 10})

    def test_delete_project_template(self):
        template = self.get_first("data/project-templates")
        self.delete(f"data/project-templates/{template['id']}")
        self.assertIsNone(ProjectTemplate.get(template["id"]))
        templates = self.get("data/project-templates")
        self.assertEqual(len(templates), 2)
