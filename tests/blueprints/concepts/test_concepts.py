from tests.base import ApiDBTestCase
from zou.app.services import concepts_service, projects_service


class ConceptRoutesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()

    def create_concept(self, name="Test Concept"):
        return concepts_service.create_concept(str(self.project.id), name)

    def create_concept_with_task(self, name):
        """
        A concept and one task on it, with the whole chain a task needs.
        """
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        concept = self.create_concept(name)
        task = self.generate_fixture_task(
            entity_id=concept["id"], task_type_id=self.task_type.id
        )
        return concept, task

    def test_get_all_concepts(self):
        self.create_concept("Concept A")
        self.create_concept("Concept B")
        result = self.get("/data/concepts")
        self.assertEqual(len(result), 2)

    def test_concepts_are_listed_by_cursor_or_by_page(self):
        self.create_concept("First")
        self.create_concept("Second")
        for path in [
            "data/concepts",
            f"data/projects/{self.project.id}/concepts",
        ]:
            with self.subTest(path=path):
                self.assert_listed_by_cursor_or_by_page(path)

    def test_get_all_concepts_empty(self):
        result = self.get("/data/concepts")
        self.assertEqual(result, [])

    def test_get_concepts_with_tasks(self):
        self.create_concept("Concept With Tasks")
        result = self.get("/data/concepts/with-tasks")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["name"], "Concept With Tasks")
        self.assertEqual(result[0]["tasks"], [])

    def test_get_concept(self):
        concept = self.create_concept("Single Concept")
        result = self.get(f"/data/concepts/{concept['id']}")
        self.assertEqual(result["name"], "Single Concept")
        self.assertEqual(result["project_id"], str(self.project.id))

    def test_get_concept_not_found(self):
        self.get_404("/data/concepts/00000000-0000-0000-0000-000000000000")

    def test_delete_concept(self):
        concept = self.create_concept("To Delete")
        self.delete(f"/data/concepts/{concept['id']}")
        concepts = self.get("/data/concepts")
        self.assertEqual(concepts, [])

    def test_delete_concept_with_task_cancels(self):
        concept, _ = self.create_concept_with_task("Cancel Me")
        self.delete(f"/data/concepts/{concept['id']}")
        all_concepts = self.get("/data/concepts")
        self.assertEqual(len(all_concepts), 1)
        self.assertTrue(all_concepts[0]["canceled"])

    def test_get_concept_task_types_with_task(self):
        concept, _ = self.create_concept_with_task("With Task Types")
        result = self.get(f"/data/concepts/{concept['id']}/task-types")
        self.assertEqual(
            [task_type["id"] for task_type in result],
            [str(self.task_type.id)],
        )

    def test_get_concept_tasks_with_task(self):
        concept, task = self.create_concept_with_task("With Tasks")
        result = self.get(f"/data/concepts/{concept['id']}/tasks")
        self.assertEqual([t["id"] for t in result], [str(task.id)])

    def test_get_concept_preview_files(self):
        # Keyed by task type, and a task type is there only once it has a
        # preview: a concept with no preview answers nothing at all.
        concept, _ = self.create_concept_with_task("Preview Concept")
        self.assertEqual(
            self.get(f"/data/concepts/{concept['id']}/preview-files"), {}
        )

    def test_get_project_concepts(self):
        self.create_concept("Project Concept")
        result = self.get(f"/data/projects/{self.project.id}/concepts")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["name"], "Project Concept")

    def test_get_project_concepts_empty(self):
        result = self.get(f"/data/projects/{self.project.id}/concepts")
        self.assertEqual(result, [])

    def test_create_concept(self):
        result = self.post(
            f"/data/projects/{self.project.id}/concepts",
            {"name": "New Concept"},
        )
        self.assertEqual(result["name"], "New Concept")
        self.assertEqual(result["project_id"], str(self.project.id))
        fetched = self.get(f"/data/concepts/{result['id']}")
        self.assertEqual(fetched["name"], "New Concept")

    def add_to_team(self, *persons):
        for person in persons:
            projects_service.add_team_member(self.project.id, person["id"])

    def test_vendor_and_client_cannot_list_the_concepts(self):
        self.create_concept("Hidden")
        self.add_to_team(
            self.generate_fixture_user_vendor(),
            self.generate_fixture_user_client(),
        )
        project_id = str(self.project.id)
        paths = [
            f"data/concepts?project_id={project_id}",
            f"data/concepts/with-tasks?project_id={project_id}",
            f"data/projects/{project_id}/concepts",
        ]
        for log_in in [self.log_in_vendor, self.log_in_client]:
            log_in()
            for path in paths:
                with self.subTest(role=log_in.__name__, path=path):
                    self.get(path, 403)

    def test_client_cannot_read_a_concept(self):
        concept, _ = self.create_concept_with_task("Hidden")
        self.add_to_team(self.generate_fixture_user_client())
        self.log_in_client()
        for suffix in ["", "/task-types", "/tasks", "/preview-files"]:
            with self.subTest(suffix=suffix):
                self.get(f"data/concepts/{concept['id']}{suffix}", 403)

    def test_the_generic_routes_hide_the_concepts_from_a_client(self):
        concept, task = self.create_concept_with_task("Hidden")
        self.generate_fixture_asset()
        asset_task = self.generate_fixture_task()
        self.add_to_team(self.generate_fixture_user_client())
        self.log_in_client()
        self.assertEqual(
            [entity["id"] for entity in self.get("data/entities")],
            [str(self.asset.id)],
        )
        self.assertEqual(
            [task["id"] for task in self.get("data/tasks")],
            [str(asset_task.id)],
        )
        self.get(f"data/entities/{concept['id']}", 403)
        self.get(f"data/entities/{concept['id']}/preview-files", 403)
        self.get(f"data/tasks/{task.id}", 403)
        self.get(f"data/tasks/{task.id}/comments", 403)
        self.get(f"data/entities/{self.asset.id}")

    def test_vendor_and_client_cannot_create_a_concept(self):
        self.add_to_team(
            self.generate_fixture_user_vendor(),
            self.generate_fixture_user_client(),
        )
        path = f"data/projects/{self.project.id}/concepts"
        for log_in in [self.log_in_vendor, self.log_in_client]:
            with self.subTest(role=log_in.__name__):
                log_in()
                self.post(path, {"name": "Intruder"}, 403)
        self.log_in_admin()
        self.assertEqual(self.get(path), [])

    def test_artist_cannot_delete_the_concept_of_another(self):
        concept = self.create_concept("Not mine")
        self.add_to_team(self.generate_fixture_user_cg_artist())
        self.log_in_cg_artist()
        self.delete(f"data/concepts/{concept['id']}", 403)
        self.log_in_admin()
        self.assertFalse(
            self.get(f"data/concepts/{concept['id']}")["canceled"]
        )

    def test_create_a_concept_with_links(self):
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        path = f"data/projects/{self.project.id}/concepts"
        links = [str(self.asset.id)]
        concept = self.post(
            path, {"name": "Linked", "entity_concept_links": links}
        )
        self.assertEqual(concept["entity_concept_links"], links)
        self.post(
            path, {"name": "Bad", "entity_concept_links": ["not-an-id"]}, 400
        )
