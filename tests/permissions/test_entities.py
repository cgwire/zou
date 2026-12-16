import json

from tests.permissions.cases import DemotedRoleTestCase
from zou.app.models.department import Department
from zou.app.models.entity import EntityVersion
from zou.app.services import metadata_descriptors_service, tasks_service


class AllShotsRoleTestCase(DemotedRoleTestCase):
    """
    Coverage audit fix: shots/resources.py AllShotsResource.get moves
    check_project_access above the vendor filter so a project-scoped
    vendor demotion is honored.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()

    def test_demoted_vendor_scoped_to_assigned_shots(self):
        manager_id = self.demote_manager("vendor")
        shots = self.get(f"data/shots?project_id={self.project.id}")
        self.assertEqual(shots, [])
        tasks_service.assign_task(str(self.shot_task.id), manager_id)
        shots = self.get(f"data/shots?project_id={self.project.id}")
        self.assertEqual(len(shots), 1)


class AllEditsRoleTestCase(DemotedRoleTestCase):
    """
    Coverage audit fix: edits/resources.py AllEditsResource.get moves
    check_project_access above the vendor filter so a project-scoped
    vendor demotion is honored.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_edit()
        self.generate_fixture_edit_task()

    def test_demoted_vendor_scoped_to_assigned_edits(self):
        manager_id = self.demote_manager("vendor")
        edits = self.get(f"data/edits?project_id={self.project.id}")
        self.assertEqual(edits, [])
        tasks_service.assign_task(str(self.edit_task.id), manager_id)
        edits = self.get(f"data/edits?project_id={self.project.id}")
        self.assertEqual(len(edits), 1)


class ProjectPersonQuotasRoleTestCase(DemotedRoleTestCase):
    """
    Coverage audit fix: shots/resources.py ProjectPersonQuotasResource.get
    resolves the project role before branching, so a demoted manager falls
    to the person-access branch instead of the project-wide one.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_person()

    def test_demoted_manager_cannot_view_other_person_quotas(self):
        self.demote_manager("user")
        self.get(
            f"data/projects/{self.project.id}/quotas/persons/"
            f"{self.person.id}",
            403,
        )


class HiddenMetadataTestCase(DemotedRoleTestCase):
    """
    A metadata field restricted to a department or not published to clients
    stays hidden on every route that serves an entity: the listings, the
    boards, the single routes, the generic routes and the CSV exports.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_asset()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        self.generate_fixture_edit()
        self.generate_fixture_edit_task()
        self.task = self.generate_fixture_task()
        self.project_id = str(self.project.id)
        department = Department.create(name="Rigging", color="#000000")
        for entity_type, entity in [
            ("Asset", self.asset),
            ("Shot", self.shot),
            ("Sequence", self.sequence),
            ("Episode", self.episode),
            ("Edit", self.edit),
        ]:
            metadata_descriptors_service.add_metadata_descriptor(
                self.project_id,
                entity_type,
                "Rig Notes",
                "string",
                [],
                False,
                departments=[str(department.id)],
            )
            metadata_descriptors_service.add_metadata_descriptor(
                self.project_id, entity_type, "Delivery", "string", [], True
            )
            data = {"rig_notes": "secret", "delivery": "ok"}
            entity.update({"data": data})
            EntityVersion.create(
                entity_id=entity.id, name=entity.name, data=data
            )
        self.common_paths = [
            f"data/tasks/{self.task.id}/full",
            f"data/tasks/{self.shot_task.id}/full",
            f"data/tasks/{self.edit_task.id}/full",
            f"data/shots/{self.shot.id}/versions",
            f"data/edits/{self.edit.id}/versions",
            f"data/assets/{self.asset.id}",
            f"data/shots/{self.shot.id}",
            f"data/edits/{self.edit.id}",
            f"data/entities/{self.asset.id}",
            f"data/entities/{self.shot.id}",
            "data/entities",
            f"data/assets?project_id={self.project_id}",
            f"data/assets/with-tasks?project_id={self.project_id}",
            f"data/shots?project_id={self.project_id}",
            f"data/shots/with-tasks?project_id={self.project_id}",
            f"data/edits?project_id={self.project_id}",
            f"data/edits/with-tasks?project_id={self.project_id}",
            f"data/projects/{self.project_id}/shots",
        ]
        self.parent_paths = [
            f"data/sequences/{self.sequence.id}",
            f"data/episodes/{self.episode.id}",
            f"data/sequences?project_id={self.project_id}",
            f"data/episodes?project_id={self.project_id}",
            f"data/episodes/{self.episode.id}/sequences",
            f"data/sequences/with-tasks?project_id={self.project_id}",
            f"data/episodes/with-tasks?project_id={self.project_id}",
        ]

    def assert_hidden(self, paths):
        for path in paths:
            with self.subTest(path=path):
                body = json.dumps(self.get(path))
                self.assertIn("delivery", body)
                self.assertNotIn("rig_notes", body)

    def test_a_client_reads_the_published_metadata_only(self):
        self.demote_manager("client")
        self.assert_hidden(self.common_paths + self.parent_paths)

    def test_a_vendor_reads_the_metadata_of_their_departments_only(self):
        manager_id = self.demote_manager("vendor")
        for task in (self.task, self.shot_task, self.edit_task):
            tasks_service.assign_task(str(task.id), manager_id)
        self.assert_hidden(
            self.common_paths
            + [
                f"data/user/projects/{self.project_id}/sequences",
                f"data/user/projects/{self.project_id}/episodes",
                f"data/user/sequences/{self.sequence.id}/shots",
            ]
        )

    def test_a_client_exports_the_published_metadata_only(self):
        self.demote_manager("client")
        for kind in ("assets", "shots", "edits"):
            with self.subTest(kind=kind):
                content = self.get_raw(
                    f"export/csv/projects/{self.project_id}/{kind}.csv"
                )
                self.assertIn("Delivery", content)
                self.assertNotIn("Rig Notes", content)
                self.assertNotIn("secret", content)

    def test_a_manager_reads_all_the_metadata(self):
        for path in self.common_paths + self.parent_paths:
            with self.subTest(path=path):
                self.assertIn("rig_notes", json.dumps(self.get(path)))


class AssetInstanceListingsRoleTestCase(DemotedRoleTestCase):
    """
    A vendor lists the instances of an asset and the asset types of a shot
    only if they work on them, as they read the asset and the shot.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.task = self.generate_fixture_task()
        self.generate_fixture_shot_task()

    def test_a_vendor_needs_a_task_on_the_entity(self):
        paths = [
            f"data/assets/{self.asset.id}/shot-asset-instances",
            f"data/assets/{self.asset.id}/scene-asset-instances",
            f"data/assets/{self.asset.id}/asset-asset-instances",
            f"data/shots/{self.shot.id}/asset-types",
        ]
        manager_id = self.demote_manager("vendor")
        for path in paths:
            with self.subTest(path=path):
                self.get(path, 403)
        for task in (self.task, self.shot_task):
            tasks_service.assign_task(str(task.id), manager_id)
        for path in paths:
            with self.subTest(path=path):
                self.get(path)
