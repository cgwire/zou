import json
from unittest.mock import patch

from tests.base import ApiDBTestCase
from zou.app import config
from zou.app.models.entity import Entity
from zou.app.models.milestone import Milestone
from zou.app.models.person import Person
from zou.app.models.project import Project
from zou.app.services import (
    metadata_descriptors_service,
    projects_service,
    shots_service,
)
from zou.app.utils import fields


class ProjectTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_project("Agent 327")
        self.generate_fixture_project("Big Buck Bunny")
        self.open_status_id = str(self.open_status.id)

    def test_get_projects(self):
        projects = self.get("data/projects")
        self.assertEqual(len(projects), 3)

    def test_get_project(self):
        project = self.get_first("data/projects/open")
        project_again = self.get(f"data/projects/{project['id']}")
        project["project_status_name"] = "Open"
        self.assertEqual(project, project_again)
        self.get_404(f"data/projects/{fields.gen_uuid()}")

    def test_get_project_without_relations(self):
        # The listing serves the project as a read by its id does, extra
        # data included; relations=false keeps a lighter read by id.
        project = self.get_first("data/projects")
        self.assertEqual(project, self.get(f"data/projects/{project['id']}"))
        light = self.get(f"data/projects/{project['id']}?relations=false")
        self.assertEqual(light["name"], project["name"])
        self.assertNotIn("task_types", light)

    def test_get_closed_project_with_the_listing_extra_data(self):
        """
        A closed project is out of the open projects listing, so a read by
        its id is the only one: it carries what the listing attaches.
        """
        self.generate_fixture_project_closed()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        project_id = str(self.project_closed.id)
        self.project_closed.update({"production_type": "tvshow"})
        episode = shots_service.create_episode(project_id, "E01")
        descriptor = metadata_descriptors_service.add_metadata_descriptor(
            project_id, "Asset", "Contractor", "list", ["in", "out"], False
        )
        projects_service.create_project_task_type_link(
            project_id, str(self.task_type.id), 3
        )
        projects_service.create_project_task_status_link(
            project_id, str(self.task_status.id), 2, ["supervisor"]
        )

        project = self.get(f"data/projects/{project_id}")

        self.assertEqual(project["project_status_name"], "closed")
        self.assertEqual(
            [entry["id"] for entry in project["descriptors"]],
            [descriptor["id"]],
        )
        self.assertEqual(
            project["task_types_priority"], {str(self.task_type.id): 3}
        )
        self.assertEqual(
            project["task_statuses_link"],
            {
                str(self.task_status.id): {
                    "priority": 2,
                    "roles_for_board": ["supervisor"],
                    "is_client_allowed": None,
                }
            },
        )
        self.assertEqual(project["first_episode_id"], episode["id"])

    def test_get_project_as_client_with_the_published_descriptors(self):
        """
        A client reads a project with the descriptors published to clients
        only, as the open projects listing serves them.
        """
        project_id = str(self.project.id)
        self.generate_fixture_user_client()
        projects_service.add_team_member(project_id, self.user_client["id"])
        metadata_descriptors_service.add_metadata_descriptor(
            project_id, "Asset", "Contractor", "list", ["in", "out"], False
        )
        published = metadata_descriptors_service.add_metadata_descriptor(
            project_id, "Asset", "Delivery", "list", ["in", "out"], True
        )
        self.log_in_client()

        project = self.get(f"data/projects/{project_id}")

        self.assertEqual(
            [entry["id"] for entry in project["descriptors"]],
            [published["id"]],
        )

    def test_create_project(self):
        data = {
            "name": "Cosmos Landromat 2",
            "description": "Video game trailer.",
        }
        self.project = self.post("data/projects", data)
        self.assertIsNotNone(self.project["id"])
        self.assertEqual(
            self.project["project_status_id"], str(self.open_status_id)
        )

        projects = self.get("data/projects")
        self.assertEqual(len(projects), 4)

    def test_create_project_takes_the_dates_that_kitsu_sends(self):
        """
        The date picker of Kitsu sends a date as a UTC time with
        milliseconds. The creation routes check the dates, and must take it.
        """
        data = {
            "name": "Cosmos Landromat 2",
            "start_date": "2024-01-04T23:00:00.000Z",
            "end_date": "2024-06-30T22:00:00.000Z",
        }
        project = self.post("data/projects", data)
        project = self.get(f"data/projects/{project['id']}")
        self.assertEqual(project["start_date"], "2024-01-04")
        self.assertEqual(project["end_date"], "2024-06-30")

    def test_create_project_with_a_default_preview_background(self):
        background = self.generate_fixture_preview_background_file()
        background_id = str(background.id)
        data = {
            "name": "Cosmos Landromat 2",
            "preview_background_files": [background_id],
            "default_preview_background_file_id": background_id,
        }
        project = self.post("data/projects", data)
        self.assertEqual(
            project["default_preview_background_file_id"], background_id
        )
        project_again = self.get(
            f"data/projects/{project['id']}?relations=true"
        )
        self.assertEqual(
            project_again["preview_background_files"], [background_id]
        )

        # The default must be one of the files attached to the project. The
        # payloads get a new name: a taken one would refuse them on its own.
        data["name"] = "Cosmos Landromat 3"
        data["preview_background_files"] = []
        self.post("data/projects", data, 400)
        del data["preview_background_files"]
        self.post("data/projects", data, 400)

    def test_project_refuses_background_files_that_are_not_a_list(self):
        # The route read a text or an object as the list of its characters
        # or keys: "" or {} removed every background without a word.
        background = self.generate_fixture_preview_background_file()
        background_id = str(background.id)
        project = self.get_first("data/projects")
        self.put(
            f"data/projects/{project['id']}",
            {"preview_background_files": [background_id]},
        )
        self.spare_fixtures_from_rollbacks()
        for value in ("", {}, {background_id: 1}):
            with self.subTest(value=value):
                result = self.put(
                    f"data/projects/{project['id']}",
                    {"preview_background_files": value},
                    400,
                )
                self.assertIn("preview_background_files", result["message"])
                project_again = self.get(
                    f"data/projects/{project['id']}?relations=true"
                )
                self.assertEqual(
                    project_again["preview_background_files"],
                    [background_id],
                )
                self.post(
                    "data/projects",
                    {"name": "New", "preview_background_files": value},
                    400,
                )
                self.assertIsNone(Project.get_by(name="New"))

    def test_update_project(self):
        project = self.get_first("data/projects")
        data = {"name": "Cosmos Landromat 3"}
        self.put(f"data/projects/{project['id']}", data)
        project_again = self.get(f"data/projects/{project['id']}")
        self.assertEqual(data["name"], project_again["name"])
        self.put_404(f"data/projects/{fields.gen_uuid()}", data)

    def test_client_access_settings_default_and_update(self):
        project = self.post("data/projects", {"name": "Client Access"})
        flags = [
            "is_client_stats_visible",
            "is_client_task_list_visible",
            "is_client_task_panel_visible",
        ]
        for flag in flags:
            self.assertTrue(project[flag])
        self.assertFalse(project["is_client_playlist_version_change_allowed"])
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            project["id"], self.user_manager["id"]
        )
        self.log_in_manager()
        path = f"data/projects/{project['id']}"
        self.put(
            path,
            {
                "is_client_stats_visible": False,
                "is_client_playlist_version_change_allowed": True,
            },
        )
        project_again = self.get(path)
        self.assertFalse(project_again["is_client_stats_visible"])
        self.assertTrue(project_again["is_client_task_list_visible"])
        self.assertTrue(
            project_again["is_client_playlist_version_change_allowed"]
        )

    def test_update_project_bitrates(self):
        project = self.get_first("data/projects")
        path = f"data/projects/{project['id']}"
        self.put(
            path,
            {"hd_bitrate_compression": 20, "ld_bitrate_compression": None},
        )
        project_again = self.get(path)
        self.assertEqual(project_again["hd_bitrate_compression"], 20)
        self.assertIsNone(project_again["ld_bitrate_compression"])
        self.put(path, {"hd_bitrate_compression": "fast"}, 400)
        self.put(path, {"ld_bitrate_compression": 0}, 400)
        self.put(path, {"hd_bitrate_compression": 29}, 400)
        # The low def bitrate is checked against the stored high def one.
        self.put(path, {"ld_bitrate_compression": 21}, 400)
        self.put(path, {"ld_bitrate_compression": 20})
        self.put(
            path,
            {"hd_bitrate_compression": 19, "ld_bitrate_compression": 21},
            400,
        )
        # The encoder caps a stored low def left above the high def.
        self.put(path, {"hd_bitrate_compression": 19})
        # Bitrates stored above a ceiling lowered since do not lock the
        # project, even sent back with the rest of it.
        with patch.object(config, "MOVIE_HIGHDEF_BITRATE", 10):
            self.put(path, {"description": "Still editable."})
            self.put(
                path,
                {
                    "description": "Sent back whole.",
                    "hd_bitrate_compression": 19,
                    "ld_bitrate_compression": 20,
                },
            )

    def test_create_and_update_project_fps(self):
        for fps in ("0", "-1", "abc"):
            self.post(
                "data/projects",
                {"name": "Cosmos Landromat 2", "fps": fps},
                400,
            )
        project = self.post(
            "data/projects", {"name": "Cosmos Landromat 2", "fps": "23.976"}
        )
        self.assertEqual(project["fps"], "23.976")
        path = f"data/projects/{project['id']}"
        for fps in ("0", "-1", "abc", "23.97602397"):
            self.put(path, {"fps": fps}, 400)
        self.put(path, {"fps": "24.00"})
        self.assertEqual(self.get(path)["fps"], "24.00")
        self.put(path, {"fps": "23,976"})
        self.assertEqual(self.get(path)["fps"], "23.976")
        # A cleared fps falls back to 25 at runtime.
        self.put(path, {"fps": ""})

    def test_create_project_leaves_the_bitrates_to_the_instance(self):
        project = self.post("data/projects", {"name": "Cosmos Landromat 2"})
        self.assertIsNone(project["hd_bitrate_compression"])
        self.assertIsNone(project["ld_bitrate_compression"])
        project = self.post(
            "data/projects",
            {"name": "Cosmos Landromat 3", "hd_bitrate_compression": None},
        )
        self.assertIsNone(project["hd_bitrate_compression"])

    def test_a_project_keeps_a_status(self):
        path = f"data/projects/{self.project.id}"
        self.put(path, {"project_status_id": None}, 400)
        self.assertIsNotNone(self.get(path)["project_status_id"])

    def test_delete_project(self):
        projects = self.get("data/projects")
        self.assertEqual(len(projects), 3)
        project = projects[0]
        self.delete(f"data/projects/{project['id']}", 400)
        self.generate_fixture_project_closed_status()
        self.generate_fixture_project_closed()
        self.delete(f"data/projects/{self.project_closed.id}")
        self.assertIsNone(Project.get(self.project_closed.id))

    def test_delete_closed_project_with_data_without_force(self):
        """
        Without force, the delete removed the preview account, then failed
        on the foreign keys of the entities with a 500.
        """
        self.generate_fixture_project_closed()
        project_id = str(self.project_closed.id)
        self.generate_fixture_asset(project_id=project_id)
        preview_account = Person.create(
            first_name="Preview",
            last_name="Project",
            email="preview-0@preview.kitsu.invalid",
            preview_project_id=project_id,
        )
        preview_account_id = str(preview_account.id)
        result = json.loads(self.delete(f"data/projects/{project_id}", 400))
        self.assertIn("use the force parameter", result["message"])
        self.assertIsNotNone(Project.get(project_id))
        self.assertIsNotNone(Person.get(preview_account_id))

    def test_delete_closed_project_with_a_milestone_without_force(self):
        self.generate_fixture_project_closed()
        project_id = str(self.project_closed.id)
        Milestone.create(
            name="Delivery", date="2026-01-01", project_id=project_id
        )
        preview_account_id = str(
            Person.create(
                first_name="Preview",
                last_name="Project",
                email="preview-0@preview.kitsu.invalid",
                preview_project_id=project_id,
            ).id
        )
        self.spare_fixtures_from_rollbacks()
        result = json.loads(self.delete(f"data/projects/{project_id}", 400))
        self.assertIn("still linked", result["message"])
        self.assertIsNotNone(Project.get(project_id))
        self.assertEqual(
            str(Person.get(preview_account_id).preview_project_id), project_id
        )

        Milestone.delete_all_by(project_id=project_id)
        self.delete(f"data/projects/{project_id}")
        self.assertIsNone(Project.get(project_id))
        self.assertIsNone(Person.get(preview_account_id))

    def test_force_delete_closed_project_with_data(self):
        kept_asset_id = str(
            self.generate_fixture_asset(project_id=str(self.project.id)).id
        )
        self.generate_fixture_project_closed()
        project_id = str(self.project_closed.id)
        asset_id = str(
            self.generate_fixture_asset(name="Rock", project_id=project_id).id
        )
        self.delete(f"data/projects/{project_id}?force=true")
        self.assertIsNone(Project.get(project_id))
        self.assertIsNone(Entity.get(asset_id))
        self.assertIsNotNone(Entity.get(kept_asset_id))

    def test_manager_cannot_delete_closed_project(self):
        self.generate_fixture_project_closed()
        self.generate_fixture_user_manager()
        self.log_in_manager()
        self.delete(f"data/projects/{self.project_closed.id}", 403)
        self.assertIsNotNone(Project.get(self.project_closed.id))

    def test_get_project_by_name(self):
        project_before = self.get("data/projects")[1]
        project = self.get_first(
            f"data/projects?name={project_before['name'].lower()}"
        )
        self.assertEqual(project["id"], project_before["id"])
