import uuid

from tests.base import ApiDBTestCase
from zou.app.services import comments_service, projects_service


class PlaylistCsvExportTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_episode("E01")
        self.generate_fixture_sequence("SE01")
        self.generate_fixture_shot("SH01")
        self.generate_fixture_shot_task()
        self.generate_fixture_preview_file(task_id=self.shot_task.id)
        self.generate_fixture_playlist("Playlist 1")
        self.playlist.update(
            {
                "shots": [
                    {
                        "entity_id": str(self.shot.id),
                        "preview_file_id": str(self.preview_file.id),
                    }
                ]
            }
        )

    def test_get_playlist(self):
        csv_playlist = self.get_raw(
            f"/export/csv/playlists/{self.playlist.id}"
        )
        expected_result = "Playlist;Cosmos Landromat | for shots;Playlist 1;"
        self.assertTrue(csv_playlist.startswith(expected_result))
        row = csv_playlist.splitlines()[-1].split(";")
        self.assertEqual(row[0], "E01 / SE01 / SH01")
        self.assertEqual(row[2], self.task_type_animation.name)
        self.assertEqual(row[4], "1")

    def test_an_entry_without_preview_or_entity_gets_empty_columns(self):
        unknown_id = str(uuid.uuid4())
        shot_id = str(self.shot.id)
        self.playlist.update(
            {
                "shots": [
                    {"entity_id": shot_id},
                    {"entity_id": shot_id, "preview_file_id": unknown_id},
                    {"entity_id": unknown_id, "preview_file_id": None},
                ]
            }
        )
        rows = self.get_raw(
            f"/export/csv/playlists/{self.playlist.id}"
        ).splitlines()[-3:]
        name = "E01 / SE01 / SH01"
        self.assertEqual([row.split(";")[0] for row in rows], [name, name, ""])
        self.assertEqual([row.count(";") for row in rows], [8, 8, 8])

    def test_artist_of_the_project_cannot_export_a_playlist(self):
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project.id, self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        self.get_raw(f"/export/csv/playlists/{self.playlist.id}", 403)

    def test_a_client_reads_no_internal_comment(self):
        self.generate_fixture_user_client()
        self.playlist.update({"for_client": True})
        projects_service.add_team_member(
            self.project.id, self.user_client["id"]
        )
        for text, for_client in [("published", True), ("internal", False)]:
            comments_service.new_comment(
                self.shot_task.id,
                self.shot_task.task_status_id,
                self.user["id"],
                text,
                for_client=for_client,
            )
        path = f"/export/csv/playlists/{self.playlist.id}"
        self.assertIn("internal", self.get_raw(path))
        self.log_in_client()
        content = self.get_raw(path)
        self.assertIn("published", content)
        self.assertNotIn("internal", content)
