from tests.base import ApiDBTestCase
from zou.app.models.entity import Entity, EntityConceptLink
from zou.app.models.time_spent import TimeSpent
from zou.app.services import (
    comments_service,
    concepts_service,
    entities_service,
    news_service,
    projects_service,
    tasks_service,
)
from zou.app.utils import fields


class EntityRoutesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_task_status()
        self.generate_fixture_person()
        self.generate_fixture_task()

    def a_concept_with_a_task(self):
        concept = concepts_service.create_concept(self.project.id, "Concept")
        task = self.generate_fixture_task(
            entity_id=concept["id"], task_type_id=self.task_type.id
        )
        return concept["id"], task

    def test_get_entity_news(self):
        result = self.get(f"/data/entities/{self.asset.id}/news")
        self.assertEqual(result["data"], [])

    def test_get_entity_news_with_comment(self):
        comment = comments_service.new_comment(
            str(self.task.id),
            str(self.task_status.id),
            str(self.user["id"]),
            "Test comment",
        )
        task_dict = self.task.serialize()
        news_service.create_news_for_task_and_comment(task_dict, comment)
        result = self.get(f"/data/entities/{self.asset.id}/news")
        self.assertEqual(len(result["data"]), 1)

    def test_get_entity_preview_files(self):
        result = self.get(f"/data/entities/{self.asset.id}/preview-files")
        self.assertIsInstance(result, list)
        self.assertEqual(result, [])

    def test_get_entity_preview_files_with_data(self):
        self.generate_fixture_preview_file()
        result = self.get(f"/data/entities/{self.asset.id}/preview-files")
        self.assertGreater(len(result), 0)

    def test_get_entity_time_spents(self):
        result = self.get(f"/data/entities/{self.asset.id}/time-spents")
        self.assertEqual(result, [])

    def test_get_entity_time_spents_with_data(self):
        TimeSpent.create(
            person_id=self.person.id,
            task_id=self.task.id,
            date="2024-01-15",
            duration=120,
        )
        result = self.get(f"/data/entities/{self.asset.id}/time-spents")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["duration"], 120)

    def test_get_entities_linked_with_tasks(self):
        result = self.get(
            f"/data/entities/{self.asset.id}/entities-linked/with-tasks"
        )
        self.assertEqual(result, [])

    def test_get_entities_linked_with_tasks_with_link(self):
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        EntityConceptLink.create(
            entity_in_id=self.shot.id,
            entity_out_id=self.asset.id,
        )
        result = self.get(
            f"/data/entities/{self.asset.id}/entities-linked/with-tasks"
        )
        self.assertGreater(len(result), 0)

    def test_linked_entities_with_tasks_are_closed_to_clients(self):
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        EntityConceptLink.create(
            entity_in_id=self.shot.id,
            entity_out_id=self.asset.id,
        )
        self.generate_fixture_user_client()
        projects_service.add_team_member(
            str(self.project.id), self.user_client["id"]
        )
        self.log_in_client()
        self.get(
            f"/data/entities/{self.asset.id}/entities-linked/with-tasks", 403
        )

    def test_a_vendor_gets_only_their_tasks_on_linked_entities(self):
        self.generate_fixture_sequence()
        for name in ["P01", "P02"]:
            shot = self.generate_fixture_shot(name)
            self.generate_fixture_shot_task(name="Main", shot_id=shot.id)
            self.generate_fixture_shot_task(name="Extra", shot_id=shot.id)
            EntityConceptLink.create(
                entity_in_id=shot.id, entity_out_id=self.asset.id
            )
        vendor_task = self.shot_task
        path = f"/data/entities/{self.asset.id}/entities-linked/with-tasks"
        result = self.get(path)
        self.assertEqual(sum(len(row["tasks"]) for row in result), 4)

        vendor_id = self.generate_fixture_user_vendor()["id"]
        projects_service.add_team_member(str(self.project.id), vendor_id)
        tasks_service.assign_task(self.task.id, vendor_id)
        tasks_service.assign_task(vendor_task.id, vendor_id)
        self.log_in_vendor()
        result = self.get(path)
        self.assertEqual(
            [row["id"] for row in result], [str(vendor_task.entity_id)]
        )
        self.assertEqual(
            [task["id"] for task in result[0]["tasks"]], [str(vendor_task.id)]
        )

    def test_linked_entities_with_tasks_stay_open_to_artists(self):
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            str(self.project.id), self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        self.get(
            f"/data/entities/{self.asset.id}/entities-linked/with-tasks", 200
        )

    def test_linked_entities_with_tasks_are_closed_to_a_project_client(self):
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            str(self.project.id), self.user_cg_artist["id"], role="client"
        )
        self.log_in_cg_artist()
        self.get(
            f"/data/entities/{self.asset.id}/entities-linked/with-tasks", 403
        )

    def test_delete_entities(self):
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        asset_id = str(self.asset.id)
        shot_id = str(self.shot.id)
        concept = concepts_service.create_concept(self.project.id, "Concept")
        entity_ids = [asset_id, shot_id, concept["id"]]
        path = f"/actions/projects/{self.project.id}/delete-entities"
        result = self.post(path, entity_ids, 200)
        self.assertEqual(result, entity_ids)
        # The asset has a task: it is canceled, not removed.
        asset = self.get(f"/data/assets/{asset_id}")
        self.assertTrue(asset["canceled"])
        # The shot and the concept have no task: they are removed for real.
        self.get(f"/data/shots/{shot_id}", 404)
        self.get(f"/data/concepts/{concept['id']}", 404)

    def test_delete_entities_keeps_canceled_entities(self):
        # Two persons can cancel the same entities, one after the other: the
        # second request must not remove the entities and their tasks.
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        self.generate_fixture_edit()
        self.generate_fixture_edit_task()
        asset_task = self.task
        concept_id, concept_task = self.a_concept_with_a_task()
        entity_ids = {
            "assets": str(self.asset.id),
            "shots": str(self.shot.id),
            "edits": str(self.edit.id),
            "concepts": concept_id,
        }
        path = f"/actions/projects/{self.project.id}/delete-entities"
        for _ in range(2):
            result = self.post(path, list(entity_ids.values()), 200)
            self.assertEqual(result, list(entity_ids.values()))
            for name, entity_id in entity_ids.items():
                entity = self.get(f"/data/{name}/{entity_id}")
                self.assertTrue(entity["canceled"])
        for task in (asset_task, self.shot_task, self.edit_task, concept_task):
            self.get(f"/data/tasks/{task.id}")

    def test_delete_entities_removes_canceled_asset_with_force(self):
        self.asset.update({"canceled": True})
        asset_id = str(self.asset.id)
        path = (
            f"/actions/projects/{self.project.id}"
            "/delete-entities?force=true"
        )
        self.post(path, [asset_id], 200)
        self.get(f"/data/assets/{asset_id}", 404)

    def test_delete_entities_with_force(self):
        # Force removes the entities and their tasks for real, even though
        # they have tasks and were never canceled before.
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        self.generate_fixture_edit()
        self.generate_fixture_edit_task()
        asset_id = str(self.asset.id)
        shot_id = str(self.shot.id)
        edit_id = str(self.edit.id)
        asset_task_id = str(self.task.id)
        shot_task_id = str(self.shot_task.id)
        edit_task_id = str(self.edit_task.id)
        concept_id, concept_task = self.a_concept_with_a_task()
        concept_task_id = str(concept_task.id)
        path = (
            f"/actions/projects/{self.project.id}"
            "/delete-entities?force=true"
        )
        entity_ids = [asset_id, shot_id, edit_id, concept_id]
        result = self.post(path, entity_ids, 200)
        self.assertEqual(result, entity_ids)
        self.get(f"/data/assets/{asset_id}", 404)
        self.get(f"/data/shots/{shot_id}", 404)
        self.get(f"/data/edits/{edit_id}", 404)
        self.get(f"/data/concepts/{concept_id}", 404)
        self.get(f"/data/tasks/{asset_task_id}", 404)
        self.get(f"/data/tasks/{shot_task_id}", 404)
        self.get(f"/data/tasks/{edit_task_id}", 404)
        self.get(f"/data/tasks/{concept_task_id}", 404)

    def test_delete_entities_ignores_absent_entities(self):
        # An id that no longer exists (e.g. deleted by someone else) must not
        # fail the whole batch: it is skipped and the others are processed.
        asset_id = str(self.asset.id)
        missing_id = str(fields.gen_uuid())
        path = f"/actions/projects/{self.project.id}/delete-entities"
        result = self.post(path, [missing_id, asset_id], 200)
        self.assertEqual(result, [asset_id])
        self.assertTrue(self.get(f"/data/assets/{asset_id}")["canceled"])

    def test_delete_entities_skips_unsupported_entity_type(self):
        self.generate_fixture_sequence()
        sequence_id = str(self.sequence.id)
        path = f"/actions/projects/{self.project.id}/delete-entities"
        result = self.post(path, [sequence_id], 200)
        # A sequence is not a deletable type: it is skipped, not deleted.
        self.assertEqual(result, [])
        self.get(f"/data/entities/{sequence_id}")

    def test_delete_entities_skips_entity_from_other_project(self):
        asset_id = str(self.asset.id)
        other_project = self.generate_fixture_project(name="Other Project")
        path = f"/actions/projects/{other_project.id}/delete-entities"
        result = self.post(path, [asset_id], 200)
        # The asset belongs to another project: it is skipped, not deleted.
        self.assertEqual(result, [])
        self.get(f"/data/assets/{asset_id}")

    def test_delete_entities_as_creator(self):
        # A member of the team can cancel the entities they created. Only a
        # manager of the project can use force.
        artist_id = self.generate_fixture_user_cg_artist()["id"]
        projects_service.add_team_member(str(self.project.id), artist_id)
        concept_id, _ = self.a_concept_with_a_task()
        entity_ids = [str(self.asset.id), concept_id]
        for entity_id in entity_ids:
            Entity.get(entity_id).update({"created_by": artist_id})
            entities_service.clear_entity_cache(entity_id)
        self.log_in_cg_artist()
        path = f"/actions/projects/{self.project.id}/delete-entities"
        self.post(f"{path}?force=true", entity_ids, 403)
        self.post(path, entity_ids, 200)
        for entity_id in entity_ids:
            self.assertTrue(Entity.get(entity_id).canceled)

    def test_delete_entities_as_artist_is_forbidden(self):
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        path = f"/actions/projects/{self.project.id}/delete-entities"
        self.post(path, [str(self.asset.id)], 403)
