from tests.blueprints.edits.base import BaseEditTestCase
from zou.app.services import edits_service, projects_service
from zou.app.utils import events


class EditsTestCase(BaseEditTestCase):
    def handle_event(self, data):
        self.is_event_fired = True

    def test_get_edits(self):
        edits = self.get("data/edits/all")

        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["name"], self.edit_dict["name"])

    def test_edits_are_listed_by_cursor_or_by_page(self):
        self.generate_fixture_edit("Second edit")
        for path in [
            "data/edits",
            "data/edits/all",
            f"data/projects/{self.project.id}/edits",
        ]:
            with self.subTest(path=path):
                self.assert_listed_by_cursor_or_by_page(path)

    def test_get_edit(self):
        edit = self.get(f"data/edits/{self.edit.id}")

        expected = {
            "id": str(self.edit.id),
            "type": "Edit",
            "name": "Edit",
            "project_name": self.project_name,
            "parent_id": self.episode_id,
            "episode_id": self.episode_id,
            "episode_name": self.episode_name,
        }
        self.assertEqual({key: edit[key] for key in expected}, expected)
        self.assertEqual(len(edit["tasks"]), 2)

    def test_get_edit_by_name(self):
        edits = self.get(f"data/edits/all?name={self.edit.name.lower()}")

        self.assertEqual(edits[0]["id"], str(self.edit.id))
        self.assertEqual(edits[0]["type"], "Edit")
        self.assertEqual(edits[0]["name"], "Edit")
        self.assertEqual(edits[0]["parent_id"], self.episode_id)

    def test_get_project_edits(self):
        edits = self.get(f"data/projects/{self.project.id}/edits")
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["type"], "Edit")
        self.assertEqual(edits[0]["name"], "Edit")
        self.assertEqual(edits[0]["parent_id"], self.episode_id)

    def test_create_edit(self):
        events.register("edit:new", "handle_event", self)
        new_edit_data = {
            "name": "Director's Cut",
            "description": "Test Edit description",
            "data": {"extra": "test extra"},
        }
        path = f"data/projects/{self.project.id}/edits"

        edit = self.post(path, new_edit_data)

        self.assertTrue(self.is_event_fired)
        edits = edits_service.get_edits()
        self.assertIsNotNone(edit.get("id", None))
        self.assertEqual(len(edits), 2)
        self.assertEqual(
            {edit["name"] for edit in edits},
            {self.edit_dict["name"], new_edit_data["name"]},
        )
        self.assertEqual(edit["name"], new_edit_data["name"])
        self.assertIsNone(edit["parent_id"])
        self.assertEqual(edit["type"], "Edit")
        self.assertEqual(edit["description"], new_edit_data["description"])
        self.assertDictEqual(edit["data"], new_edit_data["data"])

    def test_create_edit_refuses_a_parent_that_is_no_episode_here(self):
        path = f"data/projects/{self.project.id}/edits"
        other_project = self.generate_fixture_project_standard()
        other_episode = self.generate_fixture_episode(
            "E02", project_id=other_project.id
        )
        for parent_id in (self.asset.id, other_episode.id):
            self.post(path, {"name": "Cut", "episode_id": str(parent_id)}, 400)
        self.assertEqual(len(edits_service.get_edits()), 1)

    def test_remove_edit(self):
        edit = self.generate_fixture_edit()
        edits = edits_service.get_edits()
        self.assertEqual(len(edits), 2)
        path = f"data/edits/{edit.id}"

        self.delete(path)

        edits = edits_service.get_edits()
        self.assertEqual(len(edits), 1)
        self.get(path, 404)

    def test_an_artist_removes_no_edit_of_someone_else(self):
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(self.project.id, artist["id"])
        self.log_in_cg_artist()
        self.delete(f"data/edits/{self.edit_id}", 403)
        edits = edits_service.get_edits()
        self.assertEqual([edit["id"] for edit in edits], [str(self.edit_id)])
        self.assertFalse(edits[0]["canceled"])

    def test_remove_edit_with_tasks(self):
        edits = edits_service.get_edits()
        self.assertEqual(len(edits), 1)
        path = f"data/edits/{self.edit_dict['id']}"

        self.delete(path)

        edits = edits_service.get_edits()
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["canceled"], True)
        self.get(path, 200)

    def test_remove_edit_with_tasks_force(self):
        edits = edits_service.get_edits()
        self.assertEqual(len(edits), 1)
        path = f"data/edits/{self.edit_dict['id']}?force=true"

        self.delete(path)

        edits = edits_service.get_edits()
        self.assertEqual(edits, [])
        self.get(path, 404)
