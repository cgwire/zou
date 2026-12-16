from tests.blueprints.source.shotgun.base import ShotgunTestCase
from zou.app.models.entity import Entity
from zou.app.models.project import Project
from zou.app.services import (
    entity_types_service,
    shots_service,
)


class ImportShotgunShotTestCase(ShotgunTestCase):
    def setUp(self):
        super().setUp()

        self.sg_shot = {
            "sg_cut_in": 0,
            "code": "SH03",
            "sg_sequence": {"type": "Sequence", "id": 1, "name": "S01"},
            "project": {"type": "Project", "id": 1, "name": "Agent327"},
            "assets": [{"type": "Asset", "id": 1, "name": "Sheep"}],
            "sg_scene": {"type": "Scene", "id": 1, "name": "SC01"},
            "sg_cut_duration": 122,
            "sg_custom_field": "test",
            "type": "Shot",
            "id": 1,
        }

    def test_import_shot(self):
        self.load_fixture("projects")
        self.load_fixture("sequences")
        self.load_fixture("assets")
        self.load_fixture("scenes")

        api_path = "/import/shotgun/shots"
        self.shots = self.post(api_path, [self.sg_shot], 200)
        self.assertEqual(len(self.shots), 1)

        self.shots = self.get("data/shots/all")
        self.assertEqual(len(self.shots), 1)

        shot = self.shots[0]
        shot = shots_service.get_shot(
            shot["id"],
            relations=True,
        )
        sequence = Entity.get_by(
            shotgun_id=self.sg_shot["sg_sequence"]["id"],
            entity_type_id=entity_types_service.get_sequence_type()["id"],
        )
        entity = Entity.get_by(name=self.sg_shot["assets"][0]["name"])
        project = Project.get_by(name=self.sg_shot["project"]["name"])
        scene = Entity.get_by(name=self.sg_shot["sg_scene"]["name"])
        self.assertEqual(shot["name"], self.sg_shot["code"])
        self.assertEqual(shot["data"]["frame_in"], 0)
        # From 0 to 121, there are 122 frames.
        self.assertEqual(shot["data"]["frame_out"], 121)
        self.assertEqual(shot["nb_frames"], 122)
        self.assertEqual(shot["data"]["sg_custom_field"], "test")
        self.assertEqual(shot["parent_id"], str(sequence.id))
        self.assertEqual(shot["entities_out"][0], str(entity.id))
        self.assertEqual(shot["project_id"], str(project.id))
        self.assertEqual(shot["source_id"], str(scene.id))

    def test_import_shot_twice(self):
        self.load_fixture("projects")
        self.load_fixture("sequences")
        self.load_fixture("assets")

        api_path = "/import/shotgun/shots"
        self.shots = self.post(api_path, [self.sg_shot], 200)
        self.shots = self.post(api_path, [self.sg_shot], 200)
        self.assertEqual(len(self.shots), 1)

        self.shots = self.get("data/shots/all")
        self.assertEqual(len(self.shots), 1)

    def test_import_shot_update(self):
        self.load_fixture("projects")
        self.load_fixture("sequences")
        self.load_fixture("assets")

        api_path = "/import/shotgun/shots"
        self.shots = self.post(api_path, [self.sg_shot], 200)

        self.sg_shot["sg_custom_field_2"] = "test 2"
        self.post(api_path, [self.sg_shot], 200)
        self.shots = self.get("data/shots/all")
        shot = self.shots[0]
        self.assertEqual(shot["data"]["sg_custom_field"], "test")
        self.assertEqual(shot["data"]["sg_custom_field_2"], "test 2")

    def test_import_shot_update_keeps_kitsu_data(self):
        self.load_fixture("projects")
        self.load_fixture("sequences")
        self.load_fixture("assets")

        api_path = "/import/shotgun/shots"
        self.post(api_path, [self.sg_shot], 200)
        # The sequence and the asset fixtures also use the Shotgun ID 1.
        shot = Entity.get_by(
            shotgun_id=self.sg_shot["id"],
            entity_type_id=entity_types_service.get_shot_type()["id"],
        )
        shot.update({"data": {**shot.data, "fps": "25"}})

        self.post(api_path, [self.sg_shot], 200)
        shot = self.get("data/shots/all")[0]
        self.assertEqual(shot["data"]["fps"], "25")
        self.assertEqual(shot["data"]["sg_custom_field"], "test")

    def test_the_cut_out_of_shotgun_is_kept(self):
        self.load_fixture("projects")
        self.load_fixture("sequences")
        self.sg_shot["sg_cut_in"] = 1001
        self.sg_shot["sg_cut_out"] = 1050
        self.sg_shot["sg_cut_duration"] = 50
        self.post("/import/shotgun/shots", [self.sg_shot], 200)

        shot = self.get("data/shots/all")[0]
        self.assertEqual(shot["data"]["frame_in"], 1001)
        self.assertEqual(shot["data"]["frame_out"], 1050)
        self.assertEqual(shot["nb_frames"], 50)

    def test_a_refused_shot_does_not_stop_the_import(self):
        self.load_fixture("projects")
        self.spare_fixtures_from_rollbacks()
        too_long = {**self.sg_shot, "id": 2, "code": "S" * 500}
        not_formatted = {**self.sg_shot, "id": 3, "project": None}

        shots = self.post(
            "/import/shotgun/shots",
            [too_long, not_formatted, self.sg_shot],
            200,
        )

        self.assertEqual([shot["name"] for shot in shots], ["SH03"])

    def test_remove_shots(self):
        self.load_fixture("projects")
        self.load_fixture("sequences")
        self.load_fixture("assets")

        api_path = "/import/shotgun/shots"
        self.post(api_path, [self.sg_shot], 200)

        self.shots = self.get("data/shots/all")
        self.assertEqual(len(self.shots), 1)
        shot = self.shots[0]

        api_path = "/import/shotgun/remove/shot"
        self.shots = self.post(api_path, {"id": shot["shotgun_id"]}, 200)

        self.shots = self.get("data/shots/all")
        self.assertEqual(self.shots, [])

        self.get(f"data/shots/{shot['id']}", 404)

    def test_remove_shot_with_tasks(self):
        self.load_fixture("projects")
        self.load_fixture("sequences")
        self.load_fixture("assets")
        self.load_fixture("status")
        self.load_fixture("steps")
        self.post("/import/shotgun/shots", [self.sg_shot], 200)
        sg_task = {
            "cached_display_name": "Animation",
            "created_by": {"id": 1, "name": "John Doe", "type": "HumanUser"},
            "due_date": None,
            "duration": 7200,
            "entity": {"id": self.sg_shot["id"], "type": "Shot"},
            "id": 20,
            "project": {"id": 1, "name": "Agent327", "type": "Project"},
            "sg_sort_order": None,
            "sg_status_list": "wip",
            "start_date": None,
            "step": {"id": 1, "name": "Modeling Shading", "type": "Step"},
            "task_assignees": [],
            "type": "Task",
        }
        self.post("/import/shotgun/tasks", [sg_task], 200)
        shot = self.get("data/shots/all")[0]
        self.assertEqual(
            len(self.get(f"data/tasks?entity_id={shot['id']}")), 1
        )

        api_path = "/import/shotgun/remove/shot"
        result = self.post(api_path, {"id": self.sg_shot["id"]}, 200)
        self.assertTrue(result["success"])
        self.assertTrue(Entity.get(shot["id"]).canceled)
