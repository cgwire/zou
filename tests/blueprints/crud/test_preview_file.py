import json

from tests.base import ApiDBTestCase
from zou.app.models.comment import Comment
from zou.app.models.task import Task, TaskPersonLink
from zou.app.services import (
    persons_service,
    projects_service,
    tasks_service,
)
from zou.app.utils import fields


class PreviewFileTestCase(ApiDBTestCase):
    """
    Two productions, four tasks and six preview files, so that a listing
    has something of every shape to leave out.

        project1  task1_1  one preview   assigned to the artist
                  task1_2  one preview
        project2  task2_1  one preview
                  task2_2  three previews, assigned to the vendor

    The artist and the vendor are each on one production only, which is
    what the permission tests below read.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_user_cg_artist()
        self.user_cg_artist_id = self.user_cg_artist["id"]
        self.generate_fixture_user_vendor()
        self.user_vendor_id = self.user_vendor["id"]
        self.generate_fixture_person()

        self.project1 = self.generate_fixture_project()
        self.generate_fixture_shot()
        self.task1_1 = self.generate_fixture_task(name="PROJ1_TASK1")
        self.generate_fixture_file_status()
        self.generate_fixture_output_type()
        self.generate_fixture_output_file()
        self.preview_file1_1 = self.generate_fixture_preview_file(
            name="PROJ1_TASK1_PF1"
        )
        self.task1_2 = self.generate_fixture_task(name="PROJ1_TASK2")
        self.preview_file1_2 = self.generate_fixture_preview_file(
            name="PROJ1_TASK2_PF1"
        )

        self.project2 = self.generate_fixture_project("test")
        self.task2_1 = self.generate_fixture_task(name="PROJ2_TASK1")
        self.preview_file2_1 = self.generate_fixture_preview_file(
            name="PROJ2_TASK1_PF1"
        )
        self.task2_2 = self.generate_fixture_task(name="PROJ2_TASK2")
        self.preview_file2_2 = self.generate_fixture_preview_file(
            name="PROJ2_TASK2_PF1"
        )
        self.generate_fixture_preview_file(name="PROJ2_TASK2_PF2")
        self.generate_fixture_preview_file(name="PROJ2_TASK2_PF3")

        projects_service.add_team_member(
            self.project1.id, self.user_cg_artist_id
        )
        tasks_service.assign_task(self.task1_1.id, self.user_cg_artist_id)
        projects_service.add_team_member(self.project2.id, self.user_vendor_id)
        tasks_service.assign_task(self.task2_2.id, self.user_vendor_id)

    def test_task_id_is_protected(self):
        path = f"data/preview-files/{self.preview_file1_1.id}"
        self.put(path, {"task_id": str(self.task2_1.id)})
        self.assertEqual(self.get(path)["task_id"], str(self.task1_1.id))

    def test_get_preview_files(self):
        preview_files = self.get("data/preview-files")
        self.assertEqual(len(preview_files), 6)

    def test_get_preview_files_by_project(self):
        preview_files = self.get(
            f"data/preview-files?project_id={self.project1.id}"
        )
        self.assertEqual(
            sorted(preview_file["name"] for preview_file in preview_files),
            ["PROJ1_TASK1_PF1", "PROJ1_TASK2_PF1"],
        )
        preview_files = self.get(
            f"data/preview-files?project_id={self.project2.id}&page=1"
        )
        self.assertEqual(preview_files["total"], 4)
        self.get("data/preview-files?project_id=not-an-id", 400)

    def test_get_preview_files_by_project_for_artist(self):
        self.log_in_cg_artist()
        preview_files = self.get(
            f"data/preview-files?project_id={self.project1.id}"
        )
        self.assertEqual(len(preview_files), 2)
        preview_files = self.get(
            f"data/preview-files?project_id={self.project2.id}"
        )
        self.assertEqual(preview_files, [])

    def test_get_preview_files_for_artist(self):
        """
        Test route data/preview-files for artist.
        Artists can only access previews linked to projects he works on.
        """
        route = "data/preview-files"
        project1_id = str(self.project1.id)

        self.log_in_cg_artist()
        preview_files_artist = self.get(route)
        for preview_file in preview_files_artist:
            task = tasks_service.get_task(preview_file["task_id"])
            self.assertEqual(task["project_id"], project1_id)
        self.assertEqual(len(preview_files_artist), 2)

    def test_a_page_has_each_preview_file_one_time(self):
        """
        A page, or a list with a limit, has each preview file once, even with
        several assignments in the database.
        """
        self.log_in_cg_artist()
        page = self.get("data/preview-files?page=1&limit=2")
        self.assertEqual(len(page["data"]), 2)
        self.assertEqual(page["total"], 2)
        self.assertEqual(len(self.get("data/preview-files?limit=2")), 2)

    def test_get_preview_files_without_an_assignment(self):
        """
        The list is not empty when the database has no assignment.
        """
        TaskPersonLink.query.delete()
        self.log_in_cg_artist()
        self.assertEqual(len(self.get("data/preview-files")), 2)

    def test_get_preview_files_for_a_vendor_of_another_project(self):
        """
        The artist joins the second production as a vendor. There, they read
        the previews of their tasks only.
        """
        projects_service.add_team_member(
            self.project2.id, self.user_cg_artist_id, "vendor"
        )
        self.log_in_cg_artist()
        page = self.get("data/preview-files?page=1&limit=50")
        self.assertEqual(len(page["data"]), 2)
        self.assertEqual(page["total"], 2)
        self.assign_task(self.task2_1.id, self.user_cg_artist_id)
        page = self.get("data/preview-files?page=1&limit=50")
        self.assertEqual(len(page["data"]), 3)
        self.assertEqual(page["total"], 3)

    def test_get_preview_files_for_vendor(self):
        """
        Test route data/preview-files for vendor.
        The vendor can only access the tasks he's working on.
        """
        route = "data/preview-files"

        self.log_in_vendor()
        preview_files_vendor = self.get(route)
        for preview_file in preview_files_vendor:
            # tasks_service.get_task doesn't contain assignees, thus we use
            # Task class
            task = Task.get(preview_file["task_id"])
            assignees_ids = [str(assignee.id) for assignee in task.assignees]
            self.assertIn(self.user_vendor_id, assignees_ids)
        self.assertEqual(len(preview_files_vendor), 3)

    def test_get_preview_file(self):
        preview_file = self.get_first("data/preview-files?relations=true")
        preview_file_again = self.get(
            f"data/preview-files/{preview_file['id']}"
        )
        self.assertEqual(preview_file, preview_file_again)
        self.get_404(f"data/preview-files/{fields.gen_uuid()}")

    def test_get_preview_file_for_artist(self):
        """
        Test route data/preview-files/<preview_file_id> for artist.
        Artists can only access previews linked to projects he works on.
        """
        route1_1 = f"data/preview-files/{self.preview_file1_1.id!s}"
        route2_1 = f"data/preview-files/{self.preview_file2_1.id!s}"
        project1_id = str(self.project1.id)

        self.log_in_cg_artist()
        preview_file_artist1_1 = self.get(route1_1)
        task_related = tasks_service.get_task(
            preview_file_artist1_1["task_id"]
        )
        self.assertEqual(task_related["project_id"], project1_id)
        self.get(route2_1, code=403)

    def test_get_preview_file_for_vendor(self):
        """
        Test route data/preview-files/<preview_file_id> for vendor.
        The vendor can only access the tasks he's working on.
        """
        route2_1 = f"data/preview-files/{self.preview_file2_1.id!s}"
        route2_2 = f"data/preview-files/{self.preview_file2_2.id!s}"

        self.log_in_vendor()
        preview_file_vendor = self.get(route2_2)
        # tasks_service.get_task doesn't contain assignees, thus we use Task
        # class
        task = Task.get(preview_file_vendor["task_id"])
        assignees_ids = [str(assignee.id) for assignee in task.assignees]
        self.assertIn(self.user_vendor_id, assignees_ids)
        self.get(route2_1, code=403)

        # Assigned but off the team: no more.
        projects_service.remove_team_member(
            self.project2.id, self.user_vendor_id
        )
        self.get(route2_2, code=403)

    def test_create_preview_file(self):
        data = {
            "name": "Modeling preview_file 1",
            "person_id": self.person.id,
            "task_id": self.task.id,
            "source_file_id": self.output_file.id,
        }
        self.file_status_id = self.file_status.id
        self.preview_file = self.post("data/preview-files", data)
        self.assertIsNotNone(self.preview_file["id"])

        preview_files = self.get("data/preview-files")
        self.assertEqual(len(preview_files), 7)

    def test_update_preview_file(self):
        preview_file = self.get_first("data/preview-files")
        data = {"name": "Super modeling preview_file 2"}
        self.put(f"data/preview-files/{preview_file['id']}", data)
        preview_file_again = self.get(
            f"data/preview-files/{preview_file['id']}"
        )
        self.assertEqual(data["name"], preview_file_again["name"])
        self.put_404(f"data/preview-files/{fields.gen_uuid()}", data)

    def test_update_preview_file_for_artist(self):
        """
        Test route PUT data/preview-files/<preview_file_id> for artist.
        The artist can update the previews of the tasks he is assigned
        to, and nothing else.
        """
        route1_1 = f"data/preview-files/{self.preview_file1_1.id!s}"
        route1_2 = f"data/preview-files/{self.preview_file1_2.id!s}"

        self.log_in_cg_artist()
        self.put(route1_1, {"name": "PROJ1_TASK1_PF1_EDIT"})
        preview_file = self.get(route1_1)
        self.assertEqual(preview_file["name"], "PROJ1_TASK1_PF1_EDIT")
        self.put(route1_2, {"name": "PROJ1_TASK2_PF1_EDIT"}, code=403)

    def test_an_assignee_does_not_review_their_own_preview(self):
        path = f"data/preview-files/{self.preview_file1_1.id!s}"
        self.log_in_cg_artist()
        for data in [
            {"validation_status": "validated"},
            {"annotations": []},
            {"person_id": str(self.user["id"])},
        ]:
            with self.subTest(data=data):
                self.put(path, data, 403)
        self.put(path, self.get(path))
        self.put(path, {"status": "broken"})

    def test_an_unknown_status_is_refused(self):
        """
        The column stores any code, then each read of the preview fails.
        """
        path = f"data/preview-files/{self.preview_file1_1.id!s}"
        for field in ["status", "validation_status"]:
            for value in ["done", None]:
                with self.subTest(field=field, value=value):
                    self.put(path, {field: value}, 400)
                    self.post(
                        "data/preview-files",
                        {
                            "name": "Unknown status",
                            "person_id": self.person.id,
                            "task_id": self.task.id,
                            field: value,
                        },
                        400,
                    )
        self.put(path, {"status": "ready", "validation_status": "validated"})
        self.assertEqual(self.get(path)["status"], "ready")

    def test_update_preview_file_for_vendor(self):
        """
        Test route PUT data/preview-files/<preview_file_id> for vendor.
        Same rule as the artist: only the previews of assigned tasks.
        """
        route2_1 = f"data/preview-files/{self.preview_file2_1.id!s}"
        route2_2 = f"data/preview-files/{self.preview_file2_2.id!s}"

        self.log_in_vendor()
        self.put(route2_2, {"name": "PROJ2_TASK2_PF1_EDIT"}, code=200)
        self.put(route2_1, {"name": "PROJ2_TASK1_PF1_EDIT"}, code=403)

    def test_update_preview_file_for_supervisor(self):
        """
        A supervisor validates the previews of the tasks of their
        departments, even when not assigned to them.
        """
        route1_1 = f"data/preview-files/{self.preview_file1_1.id!s}"
        data = {"validation_status": "validated"}
        self.generate_fixture_user_supervisor()
        projects_service.add_team_member(
            self.project1.id, self.user_supervisor["id"]
        )
        persons_service.add_to_department(
            str(self.department_animation.id), self.user_supervisor["id"]
        )

        self.log_in_supervisor()
        self.put(route1_1, data, code=403)

        persons_service.add_to_department(
            str(self.department.id), self.user_supervisor["id"]
        )
        self.put(route1_1, data)
        self.assertEqual(self.get(route1_1)["validation_status"], "validated")

    def test_delete_preview_file(self):
        preview_files = self.get("data/preview-files")
        self.assertEqual(len(preview_files), 6)
        preview_file = preview_files[0]
        self.delete(f"data/preview-files/{preview_file['id']}")
        preview_files = self.get("data/preview-files")
        self.assertEqual(len(preview_files), 5)
        self.delete_404(f"data/preview-files/{fields.gen_uuid()}")

    def test_delete_preview_file_referenced_by_a_comment(self):
        """
        The refusal of the database used to reach the client raw, SQL
        statement and values included.
        """
        self.generate_fixture_comment(task_id=self.task1_1.id)
        preview_file_id = str(self.preview_file1_1.id)
        Comment.get(self.comment["id"]).update(
            {"preview_file_id": preview_file_id}
        )
        result = json.loads(
            self.delete(f"data/preview-files/{preview_file_id}", 400)
        )
        self.assertEqual(
            result["message"],
            "The change conflicts with records referencing this one.",
        )
