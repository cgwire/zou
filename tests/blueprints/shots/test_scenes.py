from tests.base import ApiDBTestCase
from zou.app.models.person import Person
from zou.app.services import (
    entities_service,
    projects_service,
    scenes_service,
    tasks_service,
)


class SceneTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_shot_suite()
        self.project_id = str(self.project.id)
        self.serialized_shot = self.shot.serialize(obj_type="Shot")
        self.serialized_scene = self.scene.serialize(obj_type="Scene")
        self.scene_id = str(self.scene.id)
        self.serialized_sequence = self.sequence.serialize(obj_type="Sequence")
        self.sequence_id = str(self.sequence.id)
        self.generate_fixture_shot("S02")
        self.serialized_shot_02 = self.shot.serialize(obj_type="Shot")
        scene_02 = self.generate_fixture_scene("SC02")
        self.scene_02_id = str(scene_02.id)
        self.generate_fixture_scene("SC03")
        self.generate_fixture_scene("SC04")
        self.generate_assigned_task()

        self.generate_fixture_sequence("S02")
        self.generate_fixture_sequence("S03")
        self.generate_fixture_sequence("S04")

    def test_get_project_scenes(self):
        scenes = self.get(f"data/projects/{self.project.id}/scenes")
        self.assertEqual(len(scenes), 4)
        self.assertEqual(scenes[0]["id"], self.serialized_scene["id"])
        self.get("data/projects/123/scenes", 404)

    def test_get_sequence_scenes(self):
        scenes = self.get(f"data/sequences/{self.sequence_id}/scenes")
        self.assertEqual(len(scenes), 4)
        self.assertEqual(scenes[0]["id"], self.serialized_scene["id"])

    def test_get_scene(self):
        scene = self.get(f"data/scenes/{self.scene.id}")

        expected = {
            "id": str(self.scene.id),
            "name": self.scene.name,
            "sequence_name": self.serialized_sequence["name"],
            "sequence_id": str(self.serialized_sequence["id"]),
            "episode_name": self.episode.name,
            "episode_id": str(self.episode.id),
            "project_name": self.project.name,
        }
        self.assertEqual({key: scene[key] for key in expected}, expected)

    def test_get_scene_by_name(self):
        scenes = self.get(f"data/scenes/all?name={self.scene.name}")
        self.assertEqual(scenes[0]["id"], str(self.scene.id))

    def test_create_scene(self):
        scene_name = "NSC01"
        project_id = str(self.project.id)
        sequence_id = str(self.sequence.id)
        data = {"name": scene_name, "sequence_id": sequence_id}
        scene = self.post(f"data/projects/{project_id}/scenes", data)
        scene = self.get(f"data/scenes/{scene['id']}")
        self.assertEqual(scene["name"], scene_name)
        self.assertEqual(scene["parent_id"], sequence_id)

    def test_get_remove_scene(self):
        self.get(f"data/scenes/{self.scene.id}", 200)
        self.delete(f"data/scenes/{self.scene.id}")
        self.get(f"data/scenes/{self.scene.id}", 404)

    def test_scene_tasks_and_shots_need_project_access(self):
        # check_entity_access only filters vendors, so without a project
        # check these two routes handed the scene of any production to any
        # authenticated account.
        self.generate_fixture_scene_task()
        scenes_service.add_shot_to_scene(
            self.serialized_scene, self.serialized_shot
        )
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()

        self.get(f"data/scenes/{self.scene.id}/tasks", 403)
        self.get(f"data/scenes/{self.serialized_scene['id']}/shots", 403)

    def test_scene_tasks_and_shots_allowed_for_the_team(self):
        self.generate_fixture_scene_task()
        scenes_service.add_shot_to_scene(
            self.serialized_scene, self.serialized_shot
        )
        self.generate_fixture_user_cg_artist()
        self.project.team.append(Person.get(self.user_cg_artist["id"]))
        self.project.save()
        self.log_in_cg_artist()

        tasks = self.get(f"data/scenes/{self.scene.id}/tasks")
        self.assertEqual(len(tasks), 1)
        shots = self.get(f"data/scenes/{self.serialized_scene['id']}/shots")
        self.assertEqual(len(shots), 1)

    def test_add_shot_to_scene(self):
        path = f"data/scenes/{self.serialized_scene['id']}/shots"
        self.post(path, {"shot_id": self.serialized_shot["id"]})
        self.post(path, {"shot_id": self.serialized_shot_02["id"]})
        shots = self.get(path)
        self.assertEqual(len(shots), 2)
        self.assertEqual(shots[0]["id"], self.serialized_shot["id"])
        self.assertEqual(shots[1]["id"], self.serialized_shot_02["id"])

    def test_a_shot_link_takes_a_team_member_and_the_scene_project(self):
        path = f"data/scenes/{self.scene_id}/shots"
        self.generate_fixture_user_client()
        projects_service.add_team_member(
            self.project_id, self.user_client["id"]
        )
        # The fixture moves self.project_id onto the new project.
        other_project_id = self.generate_fixture_project("Other").id
        entities_service.get_entity_raw(self.serialized_shot_02["id"]).update(
            {"project_id": other_project_id}
        )
        self.post(path, {"shot_id": self.serialized_shot_02["id"]}, 403)

        self.log_in_client()
        self.post(path, {"shot_id": self.serialized_shot["id"]}, 403)
        self.delete(f"{path}/{self.serialized_shot['id']}", 403)

    def test_remove_shot_from_scene(self):
        scenes_service.add_shot_to_scene(
            self.serialized_scene, self.serialized_shot
        )
        scenes_service.add_shot_to_scene(
            self.serialized_scene, self.serialized_shot_02
        )
        self.delete(
            f'data/scenes/{self.serialized_scene["id"]}/shots/{self.serialized_shot["id"]}'
        )
        shots = self.get(f"data/scenes/{self.serialized_scene['id']}/shots")
        self.assertEqual(len(shots), 1)
        self.assertEqual(shots[0]["id"], self.serialized_shot_02["id"])

    def test_a_shot_of_another_project_is_not_removed_from_a_scene(self):
        scenes_service.add_shot_to_scene(
            self.serialized_scene, self.serialized_shot
        )
        other_project_id = self.generate_fixture_project("Other").id
        entities_service.get_entity_raw(self.serialized_shot["id"]).update(
            {"project_id": other_project_id}
        )
        path = f"data/scenes/{self.scene_id}/shots"
        self.delete(f"{path}/{self.serialized_shot['id']}", 403)
        shots = scenes_service.get_shots_by_scene(self.scene_id)
        self.assertEqual(
            [shot["id"] for shot in shots], [self.serialized_shot["id"]]
        )

    def test_get_scenes_by_project_and_name(self):
        self.get("data/scenes/all?project_id=undefined&name=SC01", 400)
        scenes = self.get(
            f"data/scenes/all?project_id={self.project_id}&name=SC02"
        )
        self.assertEqual(scenes[0]["id"], str(self.scene_02_id))

        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        scenes = self.get(
            f"data/scenes/all?project_id={self.project_id}&name=SC01", 403
        )

    def test_a_vendor_lists_only_their_shots_of_a_scene(self):
        path = f"data/scenes/{self.scene_id}/shots"
        self.post(path, {"shot_id": self.serialized_shot["id"]})
        vendor_id = self.generate_fixture_user_vendor()["id"]
        projects_service.add_team_member(self.project_id, vendor_id)
        scene_task = self.generate_fixture_scene_task()
        scene_task.update({"entity_id": self.scene_id})
        tasks_service.assign_task(scene_task.id, vendor_id)
        self.assertEqual(len(self.get(path)), 1)

        self.log_in_vendor()
        self.assertEqual(self.get(path), [])
        shot_task = self.generate_fixture_shot_task(
            shot_id=self.serialized_shot["id"]
        )
        tasks_service.assign_task(shot_task.id, vendor_id)
        self.assertEqual(len(self.get(path)), 1)
