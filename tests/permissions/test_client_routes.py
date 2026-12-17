import os

from tests.base import ApiDBTestCase
from zou.app.models.chat import Chat
from zou.app.models.playlist import Playlist
from zou.app.services import (
    chats_service,
    news_service,
    permissions_service,
    projects_service,
)


class ClientStudioRoutesTestCase(ApiDBTestCase):
    """
    How the studio runs a production (time spent, quotas, planning, news,
    retakes) stays out of a client's reach, while the status of the work
    stays open to them.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_person()
        self.generate_fixture_user_client()
        self.project_id = str(self.project.id)
        projects_service.add_team_member(
            self.project_id, self.user_client["id"]
        )

    def studio_paths(self):
        return [
            f"data/projects/{self.project_id}/time-spents",
            f"data/projects/{self.project_id}/milestones",
            f"data/projects/{self.project_id}/schedule-items",
            f"data/projects/{self.project_id}/schedule-items/task-types",
            *[
                f"data/projects/{self.project_id}/schedule-items"
                f"/{self.task_type.id}/{kind}"
                for kind in ["asset-types", "episodes", "sequences", "edits"]
            ],
            f"data/projects/{self.project_id}/news",
            f"data/projects/{self.project_id}/quotas/{self.task_type.id}",
            f"data/projects/{self.project_id}/quotas/persons/{self.person.id}",
            f"data/projects/{self.project_id}/episodes/retake-stats",
        ]

    def test_studio_routes_are_closed_to_clients(self):
        for path in self.studio_paths():
            self.get(path, 200)
        self.log_in_client()
        for path in self.studio_paths():
            self.get(path, 403)

    def test_work_status_stays_open_to_clients(self):
        self.log_in_client()
        self.get(f"data/projects/{self.project_id}/episodes/stats", 200)
        self.get(f"data/projects/{self.project_id}/playlists", 200)
        self.get(f"data/shots/with-tasks?project_id={self.project_id}", 200)


class ClientHiddenStatsTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_user_client()
        self.generate_fixture_user_cg_artist()
        self.generate_fixture_user_manager()
        self.project_id = str(self.project.id)
        self.path = f"data/projects/{self.project_id}/episodes/stats"
        projects_service.add_team_member(
            self.project_id, self.user_client["id"]
        )

    def hide_stats(self):
        self.project.update({"is_client_stats_visible": False})
        projects_service.clear_project_cache(self.project_id)

    def test_client_episode_stats_hidden(self):
        self.hide_stats()
        self.log_in_client()
        self.get(self.path, 403)

    def test_project_client_role_episode_stats_hidden(self):
        self.hide_stats()
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"], role="client"
        )
        self.log_in_cg_artist()
        self.get(self.path, 403)

    def test_client_episode_stats_visible(self):
        self.log_in_client()
        self.get(self.path, 200)

    def test_manager_sees_hidden_episode_stats(self):
        self.hide_stats()
        projects_service.add_team_member(
            self.project_id, self.user_manager["id"]
        )
        self.log_in_manager()
        self.get(self.path, 200)


class ClientHiddenTaskTypeTestCase(ApiDBTestCase):
    """
    A task type that the project hides from its clients is in no listing of
    the client. The studio still sees it, and a playlist still shows the
    preview that the studio put in it.
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_shot_suite()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_shot_task()
        self.preview_file = self.generate_fixture_preview_file(
            task_id=self.shot_task.id
        )
        # The preview fixture also creates the task of an asset.
        self.task.delete()
        self.generate_fixture_user_client()
        self.project_id = str(self.project.id)
        self.shot_id = str(self.shot.id)
        self.task_type_id = str(self.shot_task.task_type_id)
        projects_service.add_team_member(
            self.project_id, self.user_client["id"]
        )

    def set_visible(self, is_visible):
        projects_service.add_task_type_setting(
            self.project_id, self.task_type_id, is_client_visible=is_visible
        )

    def read_listings(self):
        shots = self.get(f"data/shots/with-tasks?project_id={self.project_id}")
        stats = self.get(f"data/projects/{self.project_id}/episodes/stats")
        tasks = self.get(f"data/projects/{self.project_id}/tasks")
        return {
            "shots with tasks": shots[0]["tasks"],
            "shot": self.get(f"data/shots/{self.shot_id}")["tasks"],
            "shot tasks": self.get(f"data/shots/{self.shot_id}/tasks"),
            "project tasks": tasks,
            "all tasks": self.get("data/tasks"),
            "episode stats": stats,
            "previews": self.get(f"data/shots/{self.shot_id}/preview-files"),
            "entity previews": self.get(
                f"data/entities/{self.shot_id}/preview-files"
            ),
            "all previews": self.get("data/preview-files"),
        }

    def test_the_client_sees_no_task_of_a_hidden_type(self):
        self.set_visible(True)
        self.log_in_client()
        for name, listing in self.read_listings().items():
            with self.subTest(visible=name):
                self.assertTrue(listing)

        self.set_visible(False)
        for name, listing in self.read_listings().items():
            with self.subTest(hidden=name):
                self.assertFalse(listing)

        self.log_in_admin()
        for name, listing in self.read_listings().items():
            with self.subTest(studio=name):
                self.assertTrue(listing)

    def test_the_client_opens_a_hidden_task_only_from_a_playlist(self):
        task_id = str(self.shot_task.id)
        paths = [
            f"data/tasks/{task_id}",
            f"data/tasks/{task_id}/full",
            f"data/tasks/{task_id}/comments",
            f"data/tasks/{task_id}/previews",
            f"data/preview-files/{self.preview_file.id}",
        ]

        def check(code):
            for path in paths:
                with self.subTest(path=path, code=code):
                    self.get(path, code)
            self.post(
                f"actions/tasks/{task_id}/comment",
                {
                    "task_status_id": str(self.shot_task.task_status_id),
                    "comment": "Nice",
                },
                201 if code == 200 else code,
            )
            self.assertEqual(
                permissions_service.can_access_task(
                    self.user_client["id"], self.shot_task.serialize()
                ),
                code == 200,
            )

        self.set_visible(True)
        self.log_in_client()
        check(200)
        self.set_visible(False)
        check(403)

        playlist = Playlist.get(
            self.generate_fixture_playlist("Dailies")["id"]
        )
        playlist.update(
            {
                "shots": [
                    {
                        "entity_id": self.shot_id,
                        "preview_file_id": str(self.preview_file.id),
                    }
                ]
            }
        )
        check(403)
        playlist.update({"for_client": True})
        check(200)

    def test_the_project_tasks_change_with_the_setting(self):
        self.set_visible(True)
        self.log_in_client()
        path = f"data/projects/{self.project_id}/tasks"
        etag = self.app.get(path, headers=self.auth_headers).headers["ETag"]
        self.set_visible(False)
        response = self.app.get(
            path, headers={**self.auth_headers, "If-None-Match": etag}
        )
        self.assertEqual(response.status_code, 200)

    def test_a_playlist_keeps_only_the_preview_it_shows(self):
        self.set_visible(False)
        for shown, expected in (
            (str(self.preview_file.id), [self.task_type_id]),
            (None, []),
        ):
            with self.subTest(shown=shown):
                playlist = self.generate_fixture_playlist(
                    f"Playlist {shown}", for_client=True
                )
                shot = {"entity_id": self.shot_id}
                if shown is not None:
                    shot["preview_file_id"] = shown
                Playlist.get(playlist["id"]).update({"shots": [shot]})
                path = (
                    f"data/projects/{self.project_id}"
                    f"/playlists/{playlist['id']}"
                )
                self.log_in_client()
                result = self.get(path)["shots"][0]["preview_files"]
                self.assertEqual(list(result), expected)
                self.log_in_admin()
                result = self.get(path)["shots"][0]["preview_files"]
                self.assertEqual(list(result), [self.task_type_id])


class ClientOpenTasksTestCase(ApiDBTestCase):
    """
    The open tasks pool and its burndown are planning views: clients and
    vendors are refused, by the role they hold on the project when the call
    names one.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_user_client()
        self.generate_fixture_user_cg_artist()
        self.project_id = str(self.project.id)
        projects_service.add_team_member(
            self.project_id, self.user_client["id"]
        )
        self.paths = [
            "data/tasks/open-tasks",
            "data/tasks/open-tasks/burndown",
        ]

    def test_clients_are_refused(self):
        self.log_in_client()
        for path in self.paths:
            self.get(path, 403)
            self.get(f"{path}?project_id={self.project_id}", 403)
        self.get("data/tasks/open-tasks/stats", 403)

    def test_vendors_are_refused(self):
        self.generate_fixture_user_vendor()
        projects_service.add_team_member(
            self.project_id, self.user_vendor["id"]
        )
        self.log_in_vendor()
        for path in self.paths:
            self.get(path, 403)
            self.get(f"{path}?project_id={self.project_id}", 403)
        self.get("data/tasks/open-tasks/stats", 403)

    def test_artists_keep_the_pool(self):
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        for path in self.paths:
            self.get(path, 200)
            self.get(f"{path}?project_id={self.project_id}", 200)

    def test_an_artist_sees_only_the_pool_of_their_productions(self):
        task_id = str(self.generate_fixture_task().id)
        self.generate_fixture_task_standard()
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()

        tasks = self.get("data/tasks/open-tasks")["data"]
        self.assertEqual([task["id"] for task in tasks], [task_id])
        stats = self.get("data/tasks/open-tasks/stats")
        self.assertEqual(list(stats.keys()), [self.project_id])

    def test_a_client_on_the_project_is_refused_its_pool(self):
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"], role="client"
        )
        self.log_in_cg_artist()
        for path in self.paths:
            self.get(f"{path}?project_id={self.project_id}", 403)

    def test_a_vendor_on_the_project_is_refused_its_pool(self):
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"], role="vendor"
        )
        self.log_in_cg_artist()
        for path in self.paths:
            self.get(f"{path}?project_id={self.project_id}", 403)


class ClientEntityChatTestCase(ApiDBTestCase):
    """
    The chat of an entity is a studio discussion: Kitsu never opens it to
    a client, and its routes refuse them, by the role on the project. The
    files attached to its messages follow the chat.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_user_client()
        self.generate_fixture_user_cg_artist()
        self.project_id = str(self.project.id)
        for user in (self.user_client, self.user_cg_artist):
            projects_service.add_team_member(self.project_id, user["id"])
        # A client who joined the chat before it closed to them.
        chats_service.join_chat(self.asset.id, self.user_client["id"])
        self.message = chats_service.create_chat_message(
            chats_service.get_chat(self.asset.id)["id"],
            self.user_client["id"],
            "Hello",
        )
        self.chat_path = f"data/entities/{self.asset.id}/chat"
        self.read_paths = [
            self.chat_path,
            f"{self.chat_path}/messages",
            f"{self.chat_path}/messages/{self.message['id']}",
        ]

    def generate_attachment(self):
        self.post(f"actions/user/chats/{self.asset.id}/join", {}, 200)
        message = self.upload_file(
            f"{self.chat_path}/messages",
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
            extra_fields={"message": "With a file"},
        )
        chat_message = chats_service.get_chat_message(message["id"])
        return chat_message["attachment_files"][0]

    def get_status(self, path):
        return self.app.get(path, headers=self.base_headers).status_code

    def test_the_chat_is_closed_to_clients(self):
        message_path = f"{self.chat_path}/messages/{self.message['id']}"
        self.log_in_client()
        for path in self.read_paths:
            self.get(path, 403)
        self.post(f"{self.chat_path}/messages", {"message": "Hi"}, 403)
        self.delete(message_path, 403)
        self.post(f"actions/user/chats/{self.asset.id}/join", {}, 403)
        self.assertEqual(self.get("data/user/chats"), [])

    def test_a_client_can_still_leave_the_chat(self):
        self.log_in_client()
        self.delete(f"actions/user/chats/{self.asset.id}/join")
        chat = chats_service.get_chat(self.asset.id)
        self.assertNotIn(self.user_client["id"], chat["participants"])

    def test_the_team_keeps_the_chat(self):
        self.log_in_cg_artist()
        for path in self.read_paths:
            self.get(path)

    def test_a_client_on_the_project_is_refused_the_chat(self):
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"], role="client"
        )
        self.log_in_cg_artist()
        for path in self.read_paths:
            self.get(path, 403)

    def test_the_attachments_follow_the_chat(self):
        attachment = self.generate_attachment()
        attachment_path = f"data/attachment-files/{attachment['id']}"
        paths = [
            attachment_path,
            f"{attachment_path}/file/{attachment['name']}",
            f"pictures/thumbnails/attachment-files/{attachment['id']}.png",
        ]
        self.log_in_cg_artist()
        self.assertEqual([self.get_status(path) for path in paths], [200] * 3)
        self.log_in_client()
        self.assertEqual([self.get_status(path) for path in paths], [403] * 3)

    def test_an_attachment_record_checks_the_project_of_its_chat(self):
        attachment = self.generate_attachment()
        chat_count = Chat.query.count()
        self.generate_fixture_user_supervisor()
        self.log_in_supervisor()
        status = self.get_status(f"data/attachment-files/{attachment['id']}")
        self.assertEqual(status, 403)
        self.assertEqual(Chat.query.count(), chat_count)


class ClientTimeSpentsTestCase(ApiDBTestCase):
    """
    The time logged on a task or an entity is how the studio runs a
    production: Kitsu shows it to no client, and its routes refuse them.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_asset()
        self.generate_fixture_task()
        self.generate_fixture_user_client()
        self.generate_fixture_user_cg_artist()
        self.project_id = str(self.project.id)
        projects_service.add_team_member(
            self.project_id, self.user_client["id"]
        )
        self.paths = [
            f"data/entities/{self.asset.id}/time-spents",
            f"actions/tasks/{self.task.id}/time-spents",
            f"actions/tasks/{self.task.id}/time-spents/2026-10-27",
        ]

    def test_time_spents_are_closed_to_clients(self):
        self.log_in_client()
        for path in self.paths:
            self.get(path, 403)

    def test_the_team_keeps_the_time_spents(self):
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        for path in self.paths:
            self.get(path)

    def test_a_client_on_the_project_is_refused_the_time_spents(self):
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"], role="client"
        )
        self.log_in_cg_artist()
        for path in self.paths:
            self.get(path, 403)


class ClientNewsTestCase(ApiDBTestCase):
    """
    The news feed tells who did what on a production, and when: Kitsu
    shows it to no client, and every route serving it refuses them, by the
    role on the project.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_commented_shot_task()
        news = news_service.create_news_for_task_and_comment(
            self.task_dict, self.comment
        )
        self.generate_fixture_user_client()
        self.generate_fixture_user_cg_artist()
        self.project_id = self.task_dict["project_id"]
        projects_service.add_team_member(
            self.project_id, self.user_client["id"]
        )
        self.paths = [
            f"data/projects/news?project_id={self.project_id}",
            f"data/projects/{self.project_id}/news/{news['id']}",
            f"data/entities/{self.shot.id}/news",
        ]

    def test_the_news_are_closed_to_clients(self):
        self.log_in_client()
        self.get("data/projects/news", 403)
        for path in self.paths:
            self.get(path, 403)

    def test_the_team_keeps_the_news(self):
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        for path in self.paths:
            self.get(path)

    def test_a_client_on_the_project_is_refused_its_news(self):
        projects_service.add_team_member(
            self.project_id, self.user_cg_artist["id"], role="client"
        )
        self.log_in_cg_artist()
        for path in self.paths:
            self.get(path, 403)


class ClientRejectedPreviewsTestCase(ApiDBTestCase):
    """
    The listing of a task hides the rejected previews from the clients. The
    other listings of the same previews follow the same rule, with the role
    held on the production.
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.task_id = str(self.generate_fixture_task().id)
        self.good = str(self.generate_fixture_preview_file().id)
        rejected = self.generate_fixture_preview_file(name="v2", revision=2)
        rejected.update({"validation_status": "rejected"})
        self.rejected = str(rejected.id)
        self.paths = [
            "data/preview-files",
            f"data/tasks/{self.task_id}/previews",
            f"data/entities/{self.asset.id}/preview-files",
            f"data/playlists/entities/{self.asset.id}/preview-files",
        ]

    def check_listings(self, is_rejected_visible):
        for path in self.paths:
            with self.subTest(path=path):
                body = str(self.get(path))
                self.assertIn(self.good, body)
                self.assertEqual(self.rejected in body, is_rejected_visible)

    def test_a_client_reads_no_rejected_preview(self):
        self.generate_fixture_user_client()
        projects_service.add_team_member(
            self.project.id, self.user_client["id"]
        )
        self.log_in_client()
        self.check_listings(False)
        self.get(f"data/preview-files/{self.good}")
        self.get(f"data/preview-files/{self.rejected}", 403)

    def test_a_client_of_the_project_reads_no_rejected_preview(self):
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            self.project.id, self.user_manager["id"], role="client"
        )
        self.log_in_manager()
        self.check_listings(False)

    def test_the_team_reads_them(self):
        self.check_listings(True)
