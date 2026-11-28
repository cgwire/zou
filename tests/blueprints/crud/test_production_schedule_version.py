from tests.base import ApiDBTestCase
from zou.app.models.production_schedule_version import (
    ProductionScheduleVersion,
    ProductionScheduleVersionTaskLink,
)
from zou.app.services import projects_service, schedule_service
from zou.app.services.exception import (
    ProductionScheduleVersionNotFoundException,
)
from zou.app.utils import fields


class ProductionScheduleVersionTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.project_id = str(self.project.id)
        for i in range(3):
            self.post(
                "data/production-schedule-versions",
                {
                    "name": f"Version {i}",
                    "project_id": self.project_id,
                },
            )

    def _list_url(self):
        return (
            f"data/production-schedule-versions?project_id={self.project_id}"
        )

    def test_get_production_schedule_versions(self):
        versions = self.get(self._list_url())
        self.assertEqual(len(versions), 3)

    def test_get_production_schedule_version(self):
        version = self.get_first(self._list_url())
        version_again = self.get(
            f"data/production-schedule-versions/{version['id']}"
        )
        self.assertEqual(version["id"], version_again["id"])
        self.get_404(f"data/production-schedule-versions/{fields.gen_uuid()}")

    def test_create_production_schedule_version(self):
        data = {
            "name": "Version 3",
            "project_id": self.project_id,
        }
        version = self.post("data/production-schedule-versions", data)
        self.assertIsNotNone(version["id"])
        versions = self.get(self._list_url())
        self.assertEqual(len(versions), 4)

    def test_update_production_schedule_version(self):
        version = self.get_first(self._list_url())
        data = {"name": "Updated Version"}
        self.put(
            f"data/production-schedule-versions/{version['id']}",
            data,
        )
        version_again = self.get(
            f"data/production-schedule-versions/{version['id']}"
        )
        self.assertEqual(data["name"], version_again["name"])
        self.put_404(
            f"data/production-schedule-versions/{fields.gen_uuid()}",
            data,
        )

    def test_delete_production_schedule_version(self):
        versions = self.get(self._list_url())
        self.assertEqual(len(versions), 3)
        version = versions[0]
        self.delete(f"data/production-schedule-versions/{version['id']}")
        versions = self.get(self._list_url())
        self.assertEqual(len(versions), 2)
        self.delete_404(
            f"data/production-schedule-versions/{fields.gen_uuid()}"
        )

    def test_project_manager_can_delete_version(self):
        # A manager role held on this production only is enough.
        version = self.get_first(self._list_url())
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project_id, artist["id"], role="manager"
        )
        self.log_in_cg_artist()
        self.delete(f"data/production-schedule-versions/{version['id']}")
        self.log_in_admin()
        self.assertEqual(len(self.get(self._list_url())), 2)

    def test_artist_cannot_delete_version(self):
        version = self.get_first(self._list_url())
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(self.project_id, artist["id"])
        self.log_in_cg_artist()
        self.delete(f"data/production-schedule-versions/{version['id']}", 403)

    def test_delete_version_applied_to_the_project(self):
        version = self.get_first(self._list_url())
        projects_service.update_project(
            self.project_id, {"from_schedule_version_id": version["id"]}
        )
        # Warm the memoized project: the route must drop it.
        projects_service.get_project(self.project_id)
        self.delete(f"data/production-schedule-versions/{version['id']}")
        project = projects_service.get_project(self.project_id)
        self.assertIsNone(project["from_schedule_version_id"])

    def test_delete_version_another_one_was_copied_from(self):
        source, derived = self.get(self._list_url())[:2]
        ProductionScheduleVersion.get(derived["id"]).update(
            {"production_schedule_from": source["id"]}
        )
        # Warm the memoized version the service actions read.
        schedule_service.get_production_schedule_version(derived["id"])
        self.delete(f"data/production-schedule-versions/{source['id']}")
        derived = schedule_service.get_production_schedule_version(
            derived["id"]
        )
        self.assertIsNone(derived["production_schedule_from"])

    def test_update_version_clears_its_cache(self):
        version = self.get_first(self._list_url())
        # Warm the memoized serialization the service actions read.
        schedule_service.get_production_schedule_version(version["id"])
        self.put(
            f"data/production-schedule-versions/{version['id']}",
            {"locked": True},
        )
        cached = schedule_service.get_production_schedule_version(
            version["id"]
        )
        self.assertTrue(cached["locked"])

    def test_delete_version_clears_its_cache(self):
        version = self.get_first(self._list_url())
        schedule_service.get_production_schedule_version(version["id"])
        self.delete(f"data/production-schedule-versions/{version['id']}")
        with self.assertRaises(ProductionScheduleVersionNotFoundException):
            schedule_service.get_production_schedule_version(version["id"])

    def test_task_link_list_is_scoped_to_the_project(self):
        self.generate_fixture_asset()
        self.generate_fixture_task()
        version = self.get_first(self._list_url())
        other_project = self.generate_fixture_project_standard()
        other_version = ProductionScheduleVersion.create(
            name="Other", project_id=other_project.id
        )
        link = ProductionScheduleVersionTaskLink.create(
            production_schedule_version_id=version["id"],
            task_id=self.task.id,
        )
        ProductionScheduleVersionTaskLink.create(
            production_schedule_version_id=other_version.id,
            task_id=self.task.id,
        )
        path = (
            "data/production-schedule-version-task-links"
            f"?project_id={self.project_id}"
        )

        links = self.get(path)
        self.assertEqual([row["id"] for row in links], [str(link.id)])

        manager = self.generate_fixture_user_manager()
        projects_service.add_team_member(self.project_id, manager["id"])
        self.log_in_manager()
        links = self.get(path)
        self.assertEqual([row["id"] for row in links], [str(link.id)])

    def test_task_link_list_refuses_a_malformed_project_id(self):
        path = "data/production-schedule-version-task-links?project_id="
        self.get(f"{path}not-a-uuid", 400)
        self.get(path, 400)

    def generate_task_link(self):
        self.generate_fixture_asset()
        self.generate_fixture_task()
        version = self.get_first(self._list_url())
        return ProductionScheduleVersionTaskLink.create(
            production_schedule_version_id=version["id"],
            task_id=self.task.id,
            estimation=2,
        )

    def log_in_team_artist(self):
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(self.project_id, artist["id"])
        self.log_in_cg_artist()

    def test_task_link_refuses_a_version_of_another_project(self):
        self.generate_fixture_asset()
        self.generate_fixture_task()
        other_project = self.generate_fixture_project_standard()
        other_version = ProductionScheduleVersion.create(
            name="Other", project_id=other_project.id
        )
        self.post(
            "data/production-schedule-version-task-links",
            {
                "production_schedule_version_id": str(other_version.id),
                "task_id": str(self.task.id),
            },
            400,
        )
        self.assertEqual(ProductionScheduleVersionTaskLink.query.count(), 0)

    def test_artist_cannot_update_a_task_link(self):
        link_id = str(self.generate_task_link().id)
        self.log_in_team_artist()
        self.put(
            f"data/production-schedule-version-task-links/{link_id}",
            {"estimation": 5},
            403,
        )
        self.assertEqual(
            ProductionScheduleVersionTaskLink.get(link_id).estimation, 2
        )

    def test_artist_cannot_delete_a_task_link(self):
        link_id = str(self.generate_task_link().id)
        self.log_in_team_artist()
        self.delete(
            f"data/production-schedule-version-task-links/{link_id}", 403
        )
        self.assertIsNotNone(ProductionScheduleVersionTaskLink.get(link_id))

    def test_vendor_cannot_list_the_task_links(self):
        self.generate_task_link()
        vendor = self.generate_fixture_user_vendor()
        projects_service.add_team_member(self.project_id, vendor["id"])
        self.log_in_vendor()
        self.get(
            "data/production-schedule-version-task-links"
            f"?project_id={self.project_id}",
            403,
        )
