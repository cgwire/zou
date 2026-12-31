from tests.base import ApiDBTestCase
from zou.app.models.day_off import DayOff
from zou.app.models.milestone import Milestone
from zou.app.models.preview_background_file import PreviewBackgroundFile
from zou.app.models.project import ProjectTaskTypeLink
from zou.app.models.task_type import TaskType
from zou.app.services import (
    comments_service,
    projects_service,
    tasks_service,
    time_spents_service,
)
from zou.app.utils import events, fields


class ProjectSettingsRoutesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.project_id = str(self.project.id)

    # --- Asset type settings ---

    def test_add_project_asset_type(self):
        result = self.post(
            f"/data/projects/{self.project_id}/settings/asset-types",
            {"asset_type_id": str(self.asset_type.id)},
        )
        self.assertIsNotNone(result.get("id"))
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertIn(str(self.asset_type.id), project.get("asset_types", []))

    def test_delete_project_asset_type(self):
        self.post(
            f"/data/projects/{self.project_id}/settings/asset-types",
            {"asset_type_id": str(self.asset_type.id)},
        )
        self.delete(
            f"/data/projects/{self.project_id}"
            f"/settings/asset-types/{self.asset_type.id}"
        )
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertNotIn(
            str(self.asset_type.id), project.get("asset_types", [])
        )

    # --- Task type settings ---

    def test_add_project_task_type(self):
        result = self.post(
            f"/data/projects/{self.project_id}/settings/task-types",
            {"task_type_id": str(self.task_type.id)},
        )
        self.assertIsNotNone(result.get("id"))
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertIn(str(self.task_type.id), project.get("task_types", []))

    def test_task_type_link_bitrates(self):
        path = f"/data/projects/{self.project_id}/settings/task-types"
        task_type_id = str(self.task_type.id)
        self.post(path, {"task_type_id": task_type_id, "priority": 3})
        # A second call keeps the priority and sets the bitrates.
        self.post(
            path,
            {
                "task_type_id": task_type_id,
                "hd_bitrate_compression": 20,
                "ld_bitrate_compression": 4,
            },
        )
        # The link maps ride along the project lists, not the single GET.
        project = next(
            project
            for project in self.get("/data/projects/open")
            if project["id"] == self.project_id
        )
        self.assertEqual(
            project["task_type_links"][task_type_id],
            {
                "priority": 3,
                "hd_bitrate_compression": 20,
                "ld_bitrate_compression": 4,
                "is_client_visible": True,
                "task_status_ids": [],
            },
        )
        self.assertEqual(project["task_types_priority"][task_type_id], 3)
        # A call without bitrates leaves them alone.
        self.post(path, {"task_type_id": task_type_id, "priority": 4})
        link = ProjectTaskTypeLink.get_by(
            project_id=self.project_id, task_type_id=task_type_id
        )
        self.assertEqual(link.hd_bitrate_compression, 20)
        self.post(
            path,
            {"task_type_id": task_type_id, "ld_bitrate_compression": 0},
            400,
        )
        # A link low def above the project high def is refused.
        self.put(
            f"/data/projects/{self.project_id}", {"hd_bitrate_compression": 10}
        )
        self.post(
            path,
            {"task_type_id": task_type_id, "ld_bitrate_compression": 12},
            400,
        )
        self.post(
            path,
            {
                "task_type_id": task_type_id,
                "hd_bitrate_compression": 14,
                "ld_bitrate_compression": 12,
            },
        )
        # A link high def below the low def it inherits is fine: the
        # encoder caps that low def.
        self.put(
            f"/data/projects/{self.project_id}", {"ld_bitrate_compression": 6}
        )
        self.post(
            path,
            {
                "task_type_id": task_type_id,
                "hd_bitrate_compression": 4,
                "ld_bitrate_compression": None,
            },
        )
        link = ProjectTaskTypeLink.get_by(
            project_id=self.project_id, task_type_id=task_type_id
        )
        self.assertEqual(
            (link.hd_bitrate_compression, link.ld_bitrate_compression),
            (4, None),
        )

    def _open_project_link(self, task_type_id):
        project = next(
            project
            for project in self.get("/data/projects/open")
            if project["id"] == self.project_id
        )
        return project["task_type_links"][task_type_id]

    def test_set_task_type_client_visibility(self):
        path = f"/data/projects/{self.project_id}/settings/task-types"
        task_type_id = str(self.task_type.id)
        self.post(
            path,
            {
                "task_type_id": task_type_id,
                "priority": 3,
                "hd_bitrate_compression": 20,
            },
        )
        self.post(
            path, {"task_type_id": task_type_id, "is_client_visible": False}
        )
        link = self._open_project_link(task_type_id)
        self.assertIs(link["is_client_visible"], False)
        self.assertEqual(link["priority"], 3)
        self.assertEqual(link["hd_bitrate_compression"], 20)

    def test_task_type_setting_without_visibility_keeps_it(self):
        path = f"/data/projects/{self.project_id}/settings/task-types"
        task_type_id = str(self.task_type.id)
        self.post(path, {"task_type_id": task_type_id, "priority": 3})
        self.assertIs(
            self._open_project_link(task_type_id)["is_client_visible"], True
        )
        self.post(
            path, {"task_type_id": task_type_id, "is_client_visible": False}
        )
        self.post(
            path, {"task_type_id": task_type_id, "hd_bitrate_compression": 20}
        )
        self.assertIs(
            self._open_project_link(task_type_id)["is_client_visible"], False
        )

    def test_delete_project_task_type(self):
        self.post(
            f"/data/projects/{self.project_id}/settings/task-types",
            {"task_type_id": str(self.task_type.id)},
        )
        self.delete(
            f"/data/projects/{self.project_id}"
            f"/settings/task-types/{self.task_type.id}"
        )
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertNotIn(str(self.task_type.id), project.get("task_types", []))

    # --- Task status settings ---

    def test_add_project_task_status(self):
        result = self.post(
            f"/data/projects/{self.project_id}/settings/task-status",
            {"task_status_id": str(self.task_status.id)},
        )
        self.assertIsNotNone(result.get("id"))
        statuses = self.get(
            f"/data/projects/{self.project_id}/settings/task-status"
        )
        status_ids = [s["id"] for s in statuses]
        self.assertIn(str(self.task_status.id), status_ids)

    def test_delete_project_task_status(self):
        self.post(
            f"/data/projects/{self.project_id}/settings/task-status",
            {"task_status_id": str(self.task_status.id)},
        )
        self.delete(
            f"/data/projects/{self.project_id}"
            f"/settings/task-status/{self.task_status.id}"
        )
        statuses = self.get(
            f"/data/projects/{self.project_id}/settings/task-status"
        )
        status_ids = [s["id"] for s in statuses]
        self.assertNotIn(str(self.task_status.id), status_ids)

    def _task_status_path(self):
        return (
            f"/data/projects/{self.project_id}"
            f"/settings/task-status/{self.task_status.id}"
        )

    def _open_project_status_link(self):
        project = next(
            project
            for project in self.get("/data/projects/open")
            if project["id"] == self.project_id
        )
        return project["task_statuses_link"][str(self.task_status.id)]

    def test_set_task_status_client_allowed(self):
        self.post(
            f"/data/projects/{self.project_id}/settings/task-status",
            {"task_status_id": str(self.task_status.id)},
        )
        self.assertIsNone(
            self._open_project_status_link()["is_client_allowed"]
        )
        for value in (False, True, None):
            link = self.put(
                self._task_status_path(), {"is_client_allowed": value}
            )
            self.assertIs(link["is_client_allowed"], value)
            self.assertIs(
                self._open_project_status_link()["is_client_allowed"], value
            )

    def test_set_task_status_client_allowed_requires_the_field(self):
        self.post(
            f"/data/projects/{self.project_id}/settings/task-status",
            {"task_status_id": str(self.task_status.id)},
        )
        self.put(self._task_status_path(), {}, 400)

    def test_set_client_allowed_of_an_unlinked_task_status(self):
        self.put(self._task_status_path(), {"is_client_allowed": False}, 404)

    def test_set_task_status_client_allowed_as_artist_is_forbidden(self):
        self.post(
            f"/data/projects/{self.project_id}/settings/task-status",
            {"task_status_id": str(self.task_status.id)},
        )
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        self.put(self._task_status_path(), {"is_client_allowed": False}, 403)

    def test_an_artist_of_the_team_cannot_change_the_settings(self):
        projects_service.add_asset_type_setting(
            self.project_id, str(self.asset_type.id)
        )
        projects_service.add_task_type_setting(
            self.project_id, str(self.task_type.id)
        )
        projects_service.add_task_status_setting(
            self.project_id, str(self.task_status.id)
        )
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"]
        )
        path = f"/data/projects/{self.project_id}/settings"
        self.log_in_cg_artist()

        for route in (
            f"asset-types/{self.asset_type.id}",
            f"task-types/{self.task_type.id}",
            f"task-status/{self.task_status.id}",
        ):
            with self.subTest(route=route):
                self.delete(f"{path}/{route}", 403)
        self.post(
            f"{path}/task-types",
            {"task_type_id": str(self.task_type_animation.id)},
            403,
        )

        self.log_in_admin()
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertEqual(project["asset_types"], [str(self.asset_type.id)])
        self.assertEqual(project["task_types"], [str(self.task_type.id)])
        statuses = self.get(path + "/task-status")
        self.assertEqual(
            [s["id"] for s in statuses], [str(self.task_status.id)]
        )

    # --- Batch settings ---

    def test_add_project_settings_batch(self):
        result = self.post(
            f"/data/projects/{self.project_id}/settings/batch",
            {
                "task_types": [
                    {"task_type_id": str(self.task_type.id), "priority": 1},
                    {
                        "task_type_id": str(self.task_type_modeling.id),
                        "priority": 2,
                    },
                ],
                "task_status_ids": [str(self.task_status.id)],
                "asset_type_ids": [str(self.asset_type.id)],
            },
            200,
        )
        self.assertIsNotNone(result.get("id"))
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertIn(str(self.task_type.id), project["task_types"])
        self.assertIn(str(self.task_type_modeling.id), project["task_types"])
        self.assertIn(str(self.asset_type.id), project["asset_types"])
        statuses = self.get(
            f"/data/projects/{self.project_id}/settings/task-status"
        )
        self.assertIn(str(self.task_status.id), [s["id"] for s in statuses])
        link = ProjectTaskTypeLink.get_by(
            project_id=self.project_id, task_type_id=str(self.task_type.id)
        )
        self.assertEqual(link.priority, 1)

    def test_project_settings_batch_applies_client_visibility(self):
        path = f"/data/projects/{self.project_id}/settings/batch"
        type_id = str(self.task_type.id)

        def visible():
            return ProjectTaskTypeLink.get_by(
                project_id=self.project_id, task_type_id=type_id
            ).is_client_visible

        self.post(
            path,
            {
                "task_types": [
                    {"task_type_id": type_id, "is_client_visible": False}
                ]
            },
            200,
        )
        self.assertFalse(visible())
        self.post(path, {"task_types": [{"task_type_id": type_id}]}, 200)
        self.assertFalse(visible())
        self.post(
            path,
            {
                "task_types": [
                    {"task_type_id": type_id, "is_client_visible": True}
                ]
            },
            200,
        )
        self.assertTrue(visible())

    def test_set_client_allowed_with_malformed_status_id(self):
        self.put(
            f"/data/projects/{self.project_id}/settings/task-status/nope",
            {"is_client_allowed": False},
            404,
        )

    def test_project_settings_batch_is_idempotent(self):
        data = {
            "task_types": [{"task_type_id": str(self.task_type.id)}],
            "task_status_ids": [
                str(self.task_status.id),
                str(self.task_status.id),
            ],
            "asset_type_ids": [str(self.asset_type.id)],
        }
        self.post(
            f"/data/projects/{self.project_id}/settings/batch", data, 200
        )
        self.post(
            f"/data/projects/{self.project_id}/settings/batch", data, 200
        )
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertEqual(
            project["task_types"].count(str(self.task_type.id)), 1
        )
        self.assertEqual(
            project["asset_types"].count(str(self.asset_type.id)), 1
        )
        statuses = self.get(
            f"/data/projects/{self.project_id}/settings/task-status"
        )
        status_ids = [s["id"] for s in statuses]
        self.assertEqual(status_ids.count(str(self.task_status.id)), 1)

    def test_project_settings_batch_replace_task_types(self):
        self.post(
            f"/data/projects/{self.project_id}/settings/batch",
            {
                "task_types": [
                    {"task_type_id": str(self.task_type.id), "priority": 1},
                    {
                        "task_type_id": str(self.task_type_concept.id),
                        "priority": 2,
                    },
                ]
            },
            200,
        )
        self.post(
            f"/data/projects/{self.project_id}/settings/batch",
            {
                "task_types": [
                    {"task_type_id": str(self.task_type.id), "priority": 2},
                    {
                        "task_type_id": str(self.task_type_modeling.id),
                        "priority": 1,
                    },
                ],
                "replace_task_types": True,
            },
            200,
        )
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertIn(str(self.task_type.id), project["task_types"])
        self.assertIn(str(self.task_type_modeling.id), project["task_types"])
        self.assertNotIn(str(self.task_type_concept.id), project["task_types"])
        link = ProjectTaskTypeLink.get_by(
            project_id=self.project_id, task_type_id=str(self.task_type.id)
        )
        self.assertEqual(link.priority, 2)

    def test_project_settings_batch_skips_unknown_ids(self):
        self.post(
            f"/data/projects/{self.project_id}/settings/batch",
            {
                "task_types": [{"task_type_id": fields.gen_uuid()}],
                "task_status_ids": [fields.gen_uuid()],
                "asset_type_ids": [fields.gen_uuid()],
            },
            200,
        )
        project = self.get(f"/data/projects/{self.project_id}")
        self.assertEqual(project["task_types"], [])
        self.assertEqual(project["asset_types"], [])

    def test_project_settings_batch_as_artist_is_forbidden(self):
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        self.post(
            f"/data/projects/{self.project_id}/settings/batch",
            {"task_types": [{"task_type_id": str(self.task_type.id)}]},
            403,
        )

    # --- Status automations settings ---

    def test_add_project_status_automation(self):
        self.generate_fixture_status_automation_to_status()
        result = self.post(
            f"/data/projects/{self.project_id}"
            f"/settings/status-automations",
            {"status_automation_id": str(self.status_automation_to_status.id)},
        )
        self.assertIsNotNone(result.get("id"))
        automations = self.get(
            f"/data/projects/{self.project_id}" f"/settings/status-automations"
        )
        automation_ids = [a["id"] for a in automations]
        self.assertIn(str(self.status_automation_to_status.id), automation_ids)

    def test_project_status_automations_carry_their_conditions(self):
        self.generate_fixture_status_automation_to_status()
        group = {
            "operator": "and",
            "conditions": [
                {
                    "task_type_id": str(self.task_type_concept.id),
                    "task_status_ids": [str(self.task_status_done.id)],
                }
            ],
        }
        self.status_automation_to_status.update({"in_conditions": group})

        automations = self.get(
            f"/data/projects/{self.project_id}/settings/status-automations"
        )

        self.assertEqual(automations[0]["in_conditions"], group)

    def test_delete_project_status_automation(self):
        self.generate_fixture_status_automation_to_status()
        self.post(
            f"/data/projects/{self.project_id}"
            f"/settings/status-automations",
            {"status_automation_id": str(self.status_automation_to_status.id)},
        )
        self.delete(
            f"/data/projects/{self.project_id}"
            f"/settings/status-automations"
            f"/{self.status_automation_to_status.id}"
        )
        automations = self.get(
            f"/data/projects/{self.project_id}" f"/settings/status-automations"
        )
        automation_ids = [a["id"] for a in automations]
        self.assertNotIn(
            str(self.status_automation_to_status.id), automation_ids
        )

    # --- Preview background file settings ---

    def test_add_project_preview_background_file(self):
        self.generate_fixture_preview_background_file()
        result = self.post(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files",
            {
                "preview_background_file_id": str(
                    self.preview_background_file.id
                )
            },
        )
        self.assertIsNotNone(result.get("id"))
        files = self.get(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files"
        )
        file_ids = [f["id"] for f in files]
        self.assertIn(str(self.preview_background_file.id), file_ids)

    def test_delete_project_preview_background_file(self):
        self.generate_fixture_preview_background_file()
        self.post(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files",
            {
                "preview_background_file_id": str(
                    self.preview_background_file.id
                )
            },
        )
        self.delete(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files"
            f"/{self.preview_background_file.id}"
        )
        files = self.get(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files"
        )
        file_ids = [f["id"] for f in files]
        self.assertNotIn(str(self.preview_background_file.id), file_ids)

    def add_default_preview_background_file(self):
        """
        Link a preview background file to the project as its default one, and
        return its ID.
        """
        self.generate_fixture_preview_background_file()
        background_id = str(self.preview_background_file.id)
        self.post(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files",
            {"preview_background_file_id": background_id},
        )
        self.put(
            f"/data/projects/{self.project_id}",
            {"default_preview_background_file_id": background_id},
        )
        return background_id

    def test_delete_project_default_preview_background_file(self):
        """
        The project drops its default with the link: the background can then
        be deleted from the studio.
        """
        background_id = self.add_default_preview_background_file()

        self.delete(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files/{background_id}"
        )

        project = self.get(f"/data/projects/{self.project_id}")
        self.assertIsNone(project["default_preview_background_file_id"])
        self.delete(f"/data/preview-background-files/{background_id}")
        self.assertIsNone(PreviewBackgroundFile.get(background_id))

    def test_delete_other_preview_background_file_keeps_the_default(self):
        background_id = self.add_default_preview_background_file()
        other = PreviewBackgroundFile.create(name="Other", extension="hdr")
        self.post(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files",
            {"preview_background_file_id": str(other.id)},
        )

        self.delete(
            f"/data/projects/{self.project_id}"
            f"/settings/preview-background-files/{other.id}"
        )

        project = self.get(f"/data/projects/{self.project_id}")
        self.assertEqual(
            project["default_preview_background_file_id"], background_id
        )


class ProjectDataRoutesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_task()
        self.project_id = str(self.project.id)

    def test_get_project_time_spents(self):
        """
        Every time spent logged on the production, whoever logged it.
        """
        self.assertEqual(
            self.get(f"/data/projects/{self.project_id}/time-spents"), []
        )
        time_spents_service.create_or_update_time_spent(
            str(self.task.id), str(self.person.id), "2024-06-12", 120
        )

        result = self.get(f"/data/projects/{self.project_id}/time-spents")

        self.assertEqual(
            [(spent["duration"], spent["date"]) for spent in result],
            [(120, "2024-06-12")],
        )

    def test_get_project_milestones(self):
        self.assertEqual(
            self.get(f"/data/projects/{self.project_id}/milestones"), []
        )
        milestone = Milestone.create(
            date=fields.get_date_object("2024-06-12"),
            name="Delivery",
            project_id=self.project.id,
            task_type_id=self.task_type.id,
        )

        result = self.get(f"/data/projects/{self.project_id}/milestones")

        self.assertEqual(
            [entry["id"] for entry in result], [str(milestone.id)]
        )

    def test_get_project_day_offs(self):
        """
        The leave of the production's team, keyed by person. Someone off the
        team is not the production's business.
        """
        projects_service.add_team_member(self.project_id, str(self.person.id))
        DayOff.create(
            date="2024-06-12",
            end_date="2024-06-12",
            person_id=self.person.id,
        )
        outsider = self.generate_fixture_user_cg_artist()
        DayOff.create(
            date="2024-06-12",
            end_date="2024-06-12",
            person_id=outsider["id"],
        )

        result = self.get(f"/data/projects/{self.project_id}/day-offs")

        self.assertEqual(list(result.keys()), [str(self.person.id)])
        self.assertEqual(len(result[str(self.person.id)]), 1)

    def test_get_project_task_type_time_spents(self):
        """
        The same time spents narrowed to one task type and grouped per
        person.
        """
        here = self.task
        for date, duration in [("2024-06-12", 120), ("2024-06-13", 300)]:
            time_spents_service.create_or_update_time_spent(
                str(here.id), str(self.person.id), date, duration
            )

        # The same person on the same asset, under another task type: the
        # narrowing is what has to keep this out.
        elsewhere = self.generate_fixture_task(
            name="Animation", task_type_id=self.task_type_animation.id
        )
        time_spents_service.create_or_update_time_spent(
            str(elsewhere.id), str(self.person.id), "2024-06-12", 999
        )
        self.task = here

        result = self.get(
            f"/data/projects/{self.project_id}"
            f"/task-types/{self.task_type.id}/time-spents"
        )

        self.assertEqual(list(result.keys()), [str(self.person.id)])
        self.assertEqual(
            sorted(
                (spent["date"], spent["duration"])
                for spent in result[str(self.person.id)]
            ),
            [("2024-06-12", 120), ("2024-06-13", 300)],
        )

    def test_project_day_offs_are_refused_to_clients_and_vendors(self):
        path = f"/data/projects/{self.project_id}/day-offs"
        for role in ("client", "vendor"):
            with self.subTest(role=role):
                user = getattr(self, f"generate_fixture_user_{role}")()
                projects_service.add_team_member(self.project_id, user["id"])
                self.log_in(user["email"])
                self.get(path, 403)

    def test_task_type_time_spents_need_a_manager_of_the_production(self):
        time_spents_service.create_or_update_time_spent(
            str(self.task.id), str(self.person.id), "2024-06-12", 120
        )
        self.generate_fixture_user_supervisor()
        projects_service.add_team_member(
            self.project_id, self.user_supervisor["id"]
        )
        self.log_in_supervisor()
        self.get(
            f"/data/projects/{self.project_id}"
            f"/task-types/{self.task_type.id}/time-spents",
            403,
        )


class ProjectBudgetRoutesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.project_id = str(self.project.id)

    def _create_budget(self, name="Test Budget"):
        return self.post(
            f"/data/projects/{self.project_id}/budgets",
            {"name": name},
            200,
        )

    def test_get_project_budgets(self):
        self.assertEqual(
            self.get(f"/data/projects/{self.project_id}/budgets"), []
        )
        budget = self._create_budget("Test Budget")

        result = self.get(f"/data/projects/{self.project_id}/budgets")

        self.assertEqual([entry["id"] for entry in result], [budget["id"]])

    def test_create_project_budget(self):
        result = self._create_budget("Test Budget")
        self.assertEqual(result["name"], "Test Budget")
        fetched = self.get(
            f"/data/projects/{self.project_id}" f"/budgets/{result['id']}"
        )
        self.assertEqual(fetched["name"], "Test Budget")

    def test_update_project_budget(self):
        budget = self._create_budget("Old Name")
        result = self.put(
            f"/data/projects/{self.project_id}" f"/budgets/{budget['id']}",
            {"name": "New Name"},
        )
        self.assertEqual(result["name"], "New Name")
        fetched = self.get(
            f"/data/projects/{self.project_id}" f"/budgets/{budget['id']}"
        )
        self.assertEqual(fetched["name"], "New Name")

    def test_delete_project_budget(self):
        budget = self._create_budget("To Delete")
        self.delete(
            f"/data/projects/{self.project_id}" f"/budgets/{budget['id']}"
        )
        budgets = self.get(f"/data/projects/{self.project_id}/budgets")
        self.assertEqual(budgets, [])

    def test_create_budget_entry(self):
        self.generate_fixture_department()
        budget = self._create_budget("Entry Budget")
        entry = self.post(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries",
            {
                "department_id": str(self.department.id),
                "start_date": "2024-01-01",
                "months_duration": 6,
                "daily_salary": 500,
            },
            200,
        )
        self.assertIsNotNone(entry.get("id"))
        entries = self.get(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries"
        )
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["department_id"], str(self.department.id))

    def test_budget_entry_with_a_malformed_id_is_refused(self):
        self.generate_fixture_department()
        budget = self._create_budget("Malformed")
        path = (
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries"
        )
        entry = {
            "department_id": str(self.department.id),
            "start_date": "2024-01-01",
            "months_duration": 6,
            "daily_salary": 500,
        }
        self.post(path, {**entry, "department_id": "not-an-id"}, 400)
        self.post(path, {**entry, "person_id": "not-an-id"}, 400)
        created = self.post(path, entry, 200)
        self.put(
            f"{path}/{created['id']}", {"department_id": "not-an-id"}, 400
        )
        self.put(f"{path}/{created['id']}", {"person_id": "not-an-id"}, 400)

    def test_budget_entry_without_required_fields_is_refused(self):
        self.generate_fixture_department()
        budget = self._create_budget("Entry Budget")
        path = (
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries"
        )
        entry_data = {
            "department_id": str(self.department.id),
            "start_date": "2024-01-01",
            "months_duration": 6,
            "daily_salary": 500,
        }
        for field in ["start_date", "months_duration", "daily_salary"]:
            self.post(path, {**entry_data, field: None}, 400)
            missing = {k: v for k, v in entry_data.items() if k != field}
            self.post(path, missing, 400)
        self.post(path, {**entry_data, "start_date": "not-a-date"}, 400)
        self.assertEqual(self.get(path), [])

        entry = self.post(path, entry_data, 200)
        self.put(f"{path}/{entry['id']}", {"start_date": None}, 400)
        self.put(f"{path}/{entry['id']}", {"start_date": "2024-02-01"})
        self.assertEqual(self.get(path)[0]["start_date"], "2024-02-01")

    def test_a_budget_answers_only_under_its_project_and_budget(self):
        self.generate_fixture_department()
        budget = self._create_budget()
        entry_data = {
            "department_id": str(self.department.id),
            "start_date": "2024-01-01",
            "months_duration": 6,
            "daily_salary": 500,
        }
        path = f"/data/projects/{self.project_id}/budgets/{budget['id']}"
        entry = self.post(f"{path}/entries", entry_data, 200)

        other_budget = self._create_budget("Other")
        wrong_budget = (
            f"/data/projects/{self.project_id}/budgets/{other_budget['id']}"
        )
        self.get(f"{wrong_budget}/entries/{entry['id']}", 404)
        self.put(f"{wrong_budget}/entries/{entry['id']}", entry_data, 404)
        self.delete(f"{wrong_budget}/entries/{entry['id']}", 404)

        other_project_id = self.generate_fixture_project("Other").id
        wrong_project = (
            f"/data/projects/{other_project_id}/budgets/{budget['id']}"
        )
        self.get(wrong_project, 404)
        self.put(wrong_project, {"name": "Taken"}, 404)
        self.delete(wrong_project, 404)
        self.get(f"{wrong_project}/entries", 404)
        self.post(f"{wrong_project}/entries", entry_data, 404)

        self.assertEqual(self.get(path)["name"], "Test Budget")
        self.assertEqual(len(self.get(f"{path}/entries")), 1)

    def test_update_budget_entry(self):
        self.generate_fixture_department()
        self.generate_fixture_person()
        budget = self._create_budget("Update Entry Budget")
        entry = self.post(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries",
            {
                "department_id": str(self.department.id),
                "start_date": "2024-01-01",
                "months_duration": 6,
                "daily_salary": 500,
            },
            200,
        )
        result = self.put(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries/{entry['id']}",
            {
                "department_id": str(self.department.id),
                "start_date": "2024-01-01",
                "months_duration": 6,
                "daily_salary": 700,
            },
        )
        self.assertEqual(result["daily_salary"], 700)
        fetched = self.get(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries"
        )
        self.assertEqual(fetched[0]["daily_salary"], 700)

        # A partial body leaves the other fields untouched.
        result = self.put(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries/{entry['id']}",
            {"daily_salary": 800},
        )
        self.assertEqual(result["daily_salary"], 800)
        self.assertEqual(result["months_duration"], 6)
        self.assertEqual(result["department_id"], str(self.department.id))

    def test_an_unknown_position_or_seniority_is_refused(self):
        self.generate_fixture_department()
        budget = self._create_budget("Unknown Codes")
        path = (
            f"/data/projects/{self.project_id}/budgets/{budget['id']}/entries"
        )
        data = {
            "department_id": str(self.department.id),
            "start_date": "2024-01-01",
            "months_duration": 6,
            "daily_salary": 500,
            "position": "lead",
            "seniority": None,
        }
        entry = self.post(path, data, 200)
        for field in ["position", "seniority"]:
            with self.subTest(field=field):
                self.post(path, {**data, field: "Lead"}, 400)
                self.put(f"{path}/{entry['id']}", {field: "Lead"}, 400)
        self.assertEqual(
            [held["position"] for held in self.get(path)], ["lead"]
        )

    def test_delete_budget_entry(self):
        self.generate_fixture_department()
        budget = self._create_budget("Delete Entry Budget")
        entry = self.post(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries",
            {
                "department_id": str(self.department.id),
                "start_date": "2024-01-01",
                "months_duration": 6,
                "daily_salary": 500,
            },
            200,
        )
        self.delete(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries/{entry['id']}"
        )
        entries = self.get(
            f"/data/projects/{self.project_id}"
            f"/budgets/{budget['id']}/entries"
        )
        self.assertEqual(entries, [])

    def test_get_budgets_time_spents(self):
        self.generate_fixture_task()
        time_spents_service.create_or_update_time_spent(
            str(self.task.id), str(self.person.id), "2018-06-04", 500
        )
        result = self.get(
            f"/data/projects/{self.project_id}/budgets/time-spents"
        )
        self.assertEqual(result[str(self.department.id)]["total"], 500)

        self.task_type.update({"department_id": None})
        result = self.get(
            f"/data/projects/{self.project_id}/budgets/time-spents"
        )
        self.assertEqual(result["null"]["total"], 500)

    def test_budgets_time_spents_are_for_admins(self):
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            self.project_id, self.user_manager["id"]
        )
        self.log_in_manager()
        self.get(f"/data/projects/{self.project_id}/budgets/time-spents", 403)

    def test_budgets_are_for_admins(self):
        self.generate_fixture_department()
        budget = self._create_budget()
        path = f"/data/projects/{self.project_id}/budgets"
        budget_path = f"{path}/{budget['id']}"
        entries_path = f"{budget_path}/entries"
        entry_data = {
            "department_id": str(self.department.id),
            "start_date": "2024-01-01",
            "months_duration": 6,
            "daily_salary": 500,
        }
        entry = self.post(entries_path, entry_data, 200)
        entry_path = f"{entries_path}/{entry['id']}"
        self.generate_fixture_user_manager()
        self.generate_fixture_user_supervisor()
        self.generate_fixture_user_cg_artist()
        for user in (self.user_manager, self.user_supervisor):
            projects_service.add_team_member(self.project_id, user["id"])
        # An artist who manages this production only.
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"], role="manager"
        )

        for log_in in (
            self.log_in_manager,
            self.log_in_cg_artist,
            self.log_in_supervisor,
        ):
            with self.subTest(user=log_in.__name__):
                log_in()
                self.get(path, 403)
                self.post(path, {"name": "Other"}, 403)
                self.get(budget_path, 403)
                self.put(budget_path, {"name": "Taken"}, 403)
                self.delete(budget_path, 403)
                self.get(entries_path, 403)
                self.post(entries_path, entry_data, 403)
                self.get(entry_path, 403)
                self.put(entry_path, {"daily_salary": 1}, 403)
                self.delete(entry_path, 403)
                # The answer does not tell whether an id exists.
                self.get(f"{path}/{fields.gen_uuid()}", 403)
                self.get(f"{entries_path}/{fields.gen_uuid()}", 403)

        self.log_in_admin()
        self.assertEqual([b["id"] for b in self.get(path)], [budget["id"]])
        self.assertEqual(self.get(budget_path)["name"], "Test Budget")
        self.assertEqual(
            [(e["id"], e["daily_salary"]) for e in self.get(entries_path)],
            [(entry["id"], 500)],
        )


class ProjectSettingsEventsTestCase(ApiDBTestCase):
    """
    Linking a task type or a task status to a project, and reordering either
    list, change what the clients read through the project. They each emit
    project:update so the clients refetch it.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.project_id = str(self.project.id)
        self.events = []
        events.register("project:update", "handle_event", self)

    def handle_event(self, data={}):
        self.events.append(data)

    def test_task_type_link_notifies(self):
        self.post(
            "/data/task-type-links",
            {
                "project_id": self.project_id,
                "task_type_id": str(self.task_type.id),
                "priority": 1,
            },
        )
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.events[0]["project_id"], self.project_id)

    def test_task_status_link_notifies(self):
        self.post(
            "/data/task-status-links",
            {
                "project_id": self.project_id,
                "task_status_id": str(self.task_status.id),
                "priority": 1,
            },
        )
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.events[0]["project_id"], self.project_id)

    def test_reorder_notifies_once(self):
        """
        A reorder touches every link of the list but the clients only need to
        refetch the project once.
        """
        first = str(self.task_type.id)
        second = str(self.task_type_concept.id)
        projects_service.create_project_task_type_link(
            self.project_id, first, 1
        )
        projects_service.create_project_task_type_link(
            self.project_id, second, 2
        )
        self.events.clear()

        self.post(
            f"/actions/projects/{self.project_id}/task-type-links/reorder",
            {"task_type_ids": [second, first]},
            200,
        )
        self.assertEqual(len(self.events), 1)


class ProjectAssetTypeWorkflowTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.project_id = str(self.project.id)
        self.asset_type_id = str(self.asset_type.id)
        self.shaders_id = str(self.task_type.id)
        self.concept_id = str(self.task_type_concept.id)
        for task_type_id in [self.shaders_id, self.concept_id]:
            projects_service.add_task_type_setting(
                self.project_id, task_type_id
            )
        projects_service.add_asset_type_setting(
            self.project_id, self.asset_type_id
        )
        self.route = (
            f"/data/projects/{self.project_id}/settings/asset-types"
            f"/{self.asset_type_id}/task-types"
        )

    def workflows(self):
        projects = self.get("data/projects/open")
        return next(
            project for project in projects if project["id"] == self.project_id
        )["asset_type_workflows"]

    def created_task_type_ids(self):
        asset = self.asset.serialize(obj_type="Asset")
        return {
            task["task_type_id"]
            for task in tasks_service.create_tasks_for_entity(asset)
        }

    def test_set_and_reset_workflow(self):
        self.assertEqual(self.workflows(), {})
        self.put(self.route, {"task_type_ids": [self.shaders_id]})
        self.assertEqual(
            self.workflows(), {self.asset_type_id: [self.shaders_id]}
        )
        self.put(self.route, {"task_type_ids": []})
        self.assertEqual(self.workflows(), {})

    def test_a_project_without_asset_types_accepts_all_of_them(self):
        projects_service.remove_asset_type_setting(
            self.project_id, self.asset_type_id
        )
        TaskType.get(self.shaders_id).update({"for_entity": None})
        self.put(self.route, {"task_type_ids": [self.shaders_id]})
        self.assertEqual(
            self.workflows(), {self.asset_type_id: [self.shaders_id]}
        )

    def test_a_project_update_drops_the_workflows_it_does_not_list(self):
        self.put(self.route, {"task_type_ids": [self.shaders_id]})
        self.put(
            f"/data/projects/{self.project_id}",
            {"task_types": [self.concept_id]},
        )
        self.assertEqual(self.workflows(), {})
        self.assertEqual(self.created_task_type_ids(), {self.concept_id})

    def test_settings_of_an_unknown_project_are_not_found(self):
        for path in [
            f"asset-types/{self.asset_type_id}",
            f"task-types/{self.shaders_id}",
            f"task-status/{self.task_status.id}",
        ]:
            with self.subTest(path=path):
                self.delete(f"/data/projects/not-an-id/settings/{path}", 404)

    def test_set_workflow_refuses_invalid_ids(self):
        self.put(self.route, {"task_type_ids": ["not-a-task-type"]}, 400)
        other_type = TaskType.create(
            name="Layout", short_name="lay", for_entity="Shot"
        )
        projects_service.add_task_type_setting(
            self.project_id, str(other_type.id)
        )
        self.put(self.route, {"task_type_ids": [str(other_type.id)]}, 400)
        self.put(self.route, {}, 400)
        self.generate_fixture_asset_types()
        projects_service.add_asset_type_setting(
            self.project_id, str(self.asset_type_character.id)
        )
        projects_service.remove_asset_type_setting(
            self.project_id, self.asset_type_id
        )
        self.put(self.route, {"task_type_ids": [self.shaders_id]}, 400)

    def test_removing_a_task_type_removes_it_from_the_workflows(self):
        self.put(
            self.route, {"task_type_ids": [self.shaders_id, self.concept_id]}
        )
        self.delete(
            f"/data/projects/{self.project_id}/settings/task-types"
            f"/{self.shaders_id}"
        )
        self.assertEqual(
            self.workflows(), {self.asset_type_id: [self.concept_id]}
        )

    def test_removing_the_last_task_type_goes_back_to_studio_workflow(self):
        self.asset_type.update({"task_types": [self.concept_id]})
        self.put(self.route, {"task_type_ids": [self.shaders_id]})
        self.delete(
            f"/data/projects/{self.project_id}/settings/task-types"
            f"/{self.shaders_id}"
        )
        self.assertEqual(self.workflows(), {})
        self.assertEqual(self.created_task_type_ids(), {self.concept_id})

    def test_removing_an_asset_type_removes_its_workflow(self):
        self.put(self.route, {"task_type_ids": [self.shaders_id]})
        self.delete(
            f"/data/projects/{self.project_id}/settings/asset-types"
            f"/{self.asset_type_id}"
        )
        projects_service.add_asset_type_setting(
            self.project_id, self.asset_type_id
        )
        self.assertEqual(self.workflows(), {})

    def test_replacing_task_types_removes_them_from_the_workflows(self):
        self.put(
            self.route, {"task_type_ids": [self.shaders_id, self.concept_id]}
        )
        self.post(
            f"/data/projects/{self.project_id}/settings/batch",
            {
                "task_types": [{"task_type_id": self.concept_id}],
                "replace_task_types": True,
            },
            200,
        )
        self.assertEqual(
            self.workflows(), {self.asset_type_id: [self.concept_id]}
        )

    def test_removing_a_setting_with_a_malformed_id_is_refused(self):
        self.put(self.route, {"task_type_ids": [self.shaders_id]})
        for setting in [
            "settings/task-types",
            "settings/asset-types",
            "settings/task-status",
            "settings/status-automations",
            "settings/preview-background-files",
            "team",
        ]:
            self.delete(
                f"/data/projects/{self.project_id}/{setting}/not-an-id", 400
            )
        self.assertEqual(
            self.workflows(), {self.asset_type_id: [self.shaders_id]}
        )

    def test_adding_a_setting_with_a_malformed_id_is_refused(self):
        for setting, field in [
            ("settings/task-types", "task_type_id"),
            ("settings/asset-types", "asset_type_id"),
            ("settings/task-status", "task_status_id"),
            ("settings/status-automations", "status_automation_id"),
            (
                "settings/preview-background-files",
                "preview_background_file_id",
            ),
            ("team", "person_id"),
        ]:
            with self.subTest(setting=setting):
                self.post(
                    f"/data/projects/{self.project_id}/{setting}",
                    {field: "not-an-id"},
                    400,
                )
        self.post(
            f"/data/projects/{self.project_id}/settings/batch",
            {"task_status_ids": ["not-an-id"]},
            400,
        )

    def test_set_workflow_requires_manager(self):
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        self.put(self.route, {"task_type_ids": [self.shaders_id]}, 403)


class ProjectTaskTypeTaskStatusesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_task_status_wip()
        self.generate_fixture_task_status_done()
        self.generate_fixture_task()
        self.project_id = str(self.project.id)
        self.task_type_id = str(self.task_type.id)
        self.open_id = str(self.task_status.id)
        self.wip_id = str(self.task_status_wip.id)
        self.done_id = str(self.task_status_done.id)
        projects_service.add_task_type_setting(
            self.project_id, self.task_type_id
        )
        for task_status_id in [self.open_id, self.wip_id, self.done_id]:
            projects_service.add_task_status_setting(
                self.project_id, task_status_id
            )
        self.route = (
            f"/data/projects/{self.project_id}/settings/task-types"
            f"/{self.task_type_id}/task-statuses"
        )

    def task_status_ids(self):
        projects = self.get("data/projects/open")
        project = next(p for p in projects if p["id"] == self.project_id)
        return project["task_type_links"][self.task_type_id]["task_status_ids"]

    def comment(self, task_status_id, code=201):
        return self.post(
            f"/actions/tasks/{self.task.id}/comment",
            {"task_status_id": task_status_id, "comment": "note"},
            code,
        )

    def test_set_and_reset_task_statuses(self):
        self.assertEqual(self.task_status_ids(), [])
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        self.assertEqual(self.task_status_ids(), [self.wip_id])
        self.put(self.route, {"task_status_ids": []})
        self.assertEqual(self.task_status_ids(), [])

    def test_set_task_statuses_refuses_invalid_ids(self):
        self.put(self.route, {"task_status_ids": ["not-a-status"]}, 400)
        self.put(self.route, {}, 400)
        projects_service.remove_task_type_setting(
            self.project_id, self.task_type_id
        )
        self.put(self.route, {"task_status_ids": [self.wip_id]}, 400)

    def test_set_task_statuses_without_project_task_statuses(self):
        for task_status_id in [self.open_id, self.wip_id, self.done_id]:
            projects_service.remove_task_status_setting(
                self.project_id, task_status_id
            )
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        self.assertEqual(self.task_status_ids(), [self.wip_id])

    def test_set_task_statuses_requires_manager(self):
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        self.put(self.route, {"task_status_ids": [self.wip_id]}, 403)

    def test_comment_follows_the_task_statuses_of_the_task_type(self):
        self.comment(self.done_id)
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        # The task keeps its current status even if it is not available.
        self.comment(self.done_id)
        self.comment(self.open_id, 400)
        self.comment(self.wip_id)
        self.assertEqual(
            str(tasks_service.get_task_raw(self.task.id).task_status_id),
            self.wip_id,
        )

    def test_comment_many_refuses_the_whole_batch(self):
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        self.post(
            f"/actions/projects/{self.project_id}/tasks/comment-many",
            [
                {
                    "object_id": str(self.task.id),
                    "task_status_id": self.wip_id,
                    "comment": "ok",
                },
                {
                    "object_id": str(self.task.id),
                    "task_status_id": self.done_id,
                    "comment": "refused",
                },
            ],
            400,
        )
        self.assertEqual(self.get(f"data/tasks/{self.task.id}/comments"), [])

    def test_batch_comment_refuses_the_whole_batch(self):
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        self.post(
            f"/actions/tasks/{self.task.id}/batch-comment",
            {
                "comments": [
                    {"task_status_id": self.wip_id, "text": "ok"},
                    {"task_status_id": self.done_id, "text": "refused"},
                ]
            },
            400,
        )
        self.assertEqual(self.get(f"data/tasks/{self.task.id}/comments"), [])

    def test_task_update_follows_the_task_statuses_of_the_task_type(self):
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        self.put(
            f"data/tasks/{self.task.id}", {"task_status_id": self.done_id}, 400
        )
        self.put(f"data/tasks/{self.task.id}", {"task_status_id": self.wip_id})

    def test_task_creation_follows_the_task_statuses_of_the_task_type(self):
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        task = {
            "name": "second",
            "task_type_id": self.task_type_id,
            "entity_id": str(self.task.entity_id),
        }
        self.post("data/tasks", {**task, "task_status_id": self.done_id}, 400)
        self.post("data/tasks", {**task, "task_status_id": self.wip_id})

    def test_removing_a_task_status_removes_it_from_the_task_types(self):
        self.put(self.route, {"task_status_ids": [self.wip_id, self.done_id]})
        self.delete(
            f"/data/projects/{self.project_id}/settings/task-status"
            f"/{self.done_id}"
        )
        self.assertEqual(self.task_status_ids(), [self.wip_id])

    def test_removing_a_task_type_removes_its_task_statuses(self):
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        self.delete(
            f"/data/projects/{self.project_id}/settings/task-types"
            f"/{self.task_type_id}"
        )
        projects_service.add_task_type_setting(
            self.project_id, self.task_type_id
        )
        self.assertEqual(self.task_status_ids(), [])

    def test_comment_edit_follows_the_task_statuses_of_the_task_type(self):
        # The check applies to admins too, and lets a comment keep its own
        # status when only its text changes.
        old_comment = self.comment(self.done_id)
        last_comment = self.comment(self.wip_id)
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        self.put(
            f"data/comments/{last_comment['id']}",
            {"task_status_id": self.done_id},
            400,
        )
        self.put(
            f"data/comments/{old_comment['id']}",
            {"task_status_id": self.done_id, "text": "new text"},
        )
        self.put(
            f"data/comments/{old_comment['id']}",
            {"task_status_id": self.open_id},
            400,
        )
        self.assertEqual(
            str(tasks_service.get_task_raw(self.task.id).task_status_id),
            self.wip_id,
        )

    def test_comment_move_follows_the_task_statuses_of_the_task_type(self):
        modeling_id = str(self.task_type_modeling.id)
        projects_service.add_task_type_setting(self.project_id, modeling_id)
        task = self.task
        target = self.generate_fixture_task(
            name="Modeling", task_type_id=modeling_id
        )
        comment = self.post(
            f"/actions/tasks/{task.id}/comment",
            {"task_status_id": self.done_id, "comment": "note"},
        )
        self.put(
            self.route.replace(self.task_type_id, modeling_id),
            {"task_status_ids": [self.wip_id]},
        )
        move = f"/actions/tasks/{task.id}/comments/{comment['id']}/move"
        self.post(move, {"target_task_id": str(target.id)}, 400)
        self.put(
            self.route.replace(self.task_type_id, modeling_id),
            {"task_status_ids": []},
        )
        self.post(move, {"target_task_id": str(target.id)}, 200)

    def test_automations_can_use_any_task_status(self):
        self.put(self.route, {"task_status_ids": [self.wip_id]})
        comment = comments_service.create_comment(
            None,
            str(self.task.id),
            self.done_id,
            "automation",
            _automation_depth=1,
        )
        self.assertEqual(comment["task_status_id"], self.done_id)

    def test_listing_task_statuses_drops_the_unlisted_ones(self):
        # A project with no task status uses the studio ones. Once it lists
        # its own, the task types keep only those.
        for task_status_id in [self.open_id, self.wip_id, self.done_id]:
            projects_service.remove_task_status_setting(
                self.project_id, task_status_id
            )
        self.put(self.route, {"task_status_ids": [self.wip_id, self.done_id]})
        projects_service.add_task_status_setting(self.project_id, self.wip_id)
        self.assertEqual(self.task_status_ids(), [self.wip_id])
        self.put(
            f"data/projects/{self.project_id}",
            {"task_statuses": [self.open_id]},
        )
        self.assertEqual(self.task_status_ids(), [])
