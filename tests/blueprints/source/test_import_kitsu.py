from tests.base import ApiDBTestCase
from zou.app.models.attachment_file import AttachmentFile
from zou.app.models.build_job import BuildJob
from zou.app.models.entity import Entity, EntityLink
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.models.milestone import Milestone
from zou.app.models.news import News
from zou.app.models.notification import Notification
from zou.app.models.playlist import Playlist
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import Project
from zou.app.models.schedule_item import ScheduleItem
from zou.app.models.subscription import Subscription
from zou.app.models.task import Task
from zou.app.models.time_spent import TimeSpent
from zou.app.services import projects_service
from zou.app.utils import fields


class ImportKitsuRoutesTestCase(ApiDBTestCase):
    """
    Exercise the /import/kitsu/* routes — they back the sync-push workflow
    (CLI sync-push posts serialized local rows to these routes on the
    target instance).
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_person()
        self.generate_fixture_asset()
        self.generate_fixture_task()
        self.generate_fixture_comment()
        self.task_id = str(self.task.id)
        self.project_id = str(self.project.id)

    def _post_kitsu(self, path, payload, code=200):
        return self.post(path, payload, code=code)

    def test_import_metadata_descriptors(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "project_id": self.project_id,
                "name": "Vendor",
                "field_name": "vendor",
                "data_type": "string",
                "entity_type": "Asset",
                "choices": [],
                "for_client": False,
                "departments": [str(self.department.id)],
            }
        ]
        self._post_kitsu("/import/kitsu/metadata-descriptors", payload)
        self.assertIsNotNone(MetadataDescriptor.get(new_id))

        # Idempotent: same payload again is an update path.
        self._post_kitsu("/import/kitsu/metadata-descriptors", payload)

    def test_import_milestones(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "project_id": self.project_id,
                "task_type_id": str(self.task_type.id),
                "name": "Pitch",
                "date": "2026-06-01",
            }
        ]
        self._post_kitsu("/import/kitsu/milestones", payload)
        self.assertIsNotNone(Milestone.get(new_id))
        self._post_kitsu("/import/kitsu/milestones", payload)
        milestone = Milestone.get(new_id)
        self.assertEqual(milestone.milestone_type.code, "other")

    def test_import_milestones_with_type_and_color(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "project_id": self.project_id,
                "name": "Delivery",
                "date": "2026-06-01",
                "color": "#ff0000",
                "milestone_type": "delivery",
            }
        ]
        self._post_kitsu("/import/kitsu/milestones", payload)
        milestone = Milestone.get(new_id).serialize()
        self.assertEqual(milestone["color"], "#ff0000")
        self.assertEqual(milestone["milestone_type"], "delivery")
        payload[0]["milestone_type"] = "review"
        self._post_kitsu("/import/kitsu/milestones", payload)
        self.assertEqual(Milestone.get(new_id).milestone_type.code, "review")

    def test_import_milestones_rejects_invalid_values(self):
        for invalid in [
            {"milestone_type": "party"},
            {"color": "#ff00000000"},
        ]:
            payload = [
                {
                    "id": str(fields.gen_uuid()),
                    "project_id": self.project_id,
                    "name": "Bad",
                    "date": "2026-06-01",
                    **invalid,
                }
            ]
            self._post_kitsu("/import/kitsu/milestones", payload, 400)
        self.assertEqual(
            self.get(f"data/projects/{self.project_id}/milestones"), []
        )

    def test_import_schedule_items(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "project_id": self.project_id,
                "task_type_id": str(self.task_type.id),
                "object_id": str(self.asset.id),
                "start_date": "2026-06-01",
                "end_date": "2026-06-30",
            }
        ]
        self._post_kitsu("/import/kitsu/schedule-items", payload)
        self.assertIsNotNone(ScheduleItem.get(new_id))
        self._post_kitsu("/import/kitsu/schedule-items", payload)

    def test_import_playlists(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "project_id": self.project_id,
                "name": "Daily",
                "for_entity": "shot",
                "for_client": False,
                "is_for_all": False,
                "shots": [],
                "build_jobs": [],
            }
        ]
        self._post_kitsu("/import/kitsu/playlists", payload)
        self.assertIsNotNone(Playlist.get(new_id))
        self._post_kitsu("/import/kitsu/playlists", payload)

    def test_import_playlists_names_the_client_flag(self):
        # A Kitsu client skips the playlists it cannot read. An imported
        # update may leave the flag out: the event gives it as stored.
        new_id = str(fields.gen_uuid())
        entry = {
            "id": new_id,
            "project_id": self.project_id,
            "name": "Daily",
            "for_entity": "shot",
            "is_for_all": False,
            "shots": [],
            "build_jobs": [],
        }
        added = self.capture_events("playlist:new")
        self._post_kitsu(
            "/import/kitsu/playlists", [{**entry, "for_client": True}]
        )
        updates = self.capture_events("playlist:update")
        self._post_kitsu(
            "/import/kitsu/playlists", [{**entry, "name": "Renamed"}]
        )
        self._post_kitsu(
            "/import/kitsu/playlists", [{**entry, "for_client": False}]
        )

        for event in added + updates:
            event.pop("id")
        event = {"playlist_id": new_id, "project_id": self.project_id}
        self.assertEqual(added, [{**event, "for_client": True}])
        self.assertEqual(
            updates,
            [{**event, "for_client": True}, {**event, "for_client": False}],
        )

    def test_import_subscriptions(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "task_id": self.task_id,
                "entity_id": str(self.asset.id),
                "task_type_id": str(self.task_type.id),
                "person_id": self.user["id"],
            }
        ]
        self._post_kitsu("/import/kitsu/subscriptions", payload)
        self.assertIsNotNone(Subscription.get(new_id))
        self._post_kitsu("/import/kitsu/subscriptions", payload)

    def test_import_notifications(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "notification_type": "comment",
                "task_id": self.task_id,
                "comment_id": self.comment["id"],
                "person_id": self.user["id"],
                "author_id": str(self.person.id),
                "read": False,
                "change": False,
            }
        ]
        self._post_kitsu("/import/kitsu/notifications", payload)
        self.assertIsNotNone(Notification.get(new_id))
        self._post_kitsu("/import/kitsu/notifications", payload)

    def test_import_time_spents(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "task_id": self.task_id,
                "person_id": str(self.person.id),
                "date": "2026-05-20",
                "duration": 480,
            }
        ]
        self._post_kitsu("/import/kitsu/time-spents", payload)
        self.assertIsNotNone(TimeSpent.get(new_id))
        self._post_kitsu("/import/kitsu/time-spents", payload)

    def test_import_news(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "task_id": self.task_id,
                "comment_id": self.comment["id"],
                "preview_file_id": None,
                "author_id": str(self.person.id),
                "change": False,
                "created_at": "2026-05-20T10:00:00",
            }
        ]
        self._post_kitsu("/import/kitsu/news", payload)
        self.assertEqual(str(News.get(new_id).comment_id), self.comment["id"])
        self._post_kitsu("/import/kitsu/news", payload)

    def test_import_preview_files_flags_imported_only(self):
        """
        Imported previews are flagged so frame/tile extraction skips them
        — the push only sends metadata, not the binary.
        """
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "task_id": self.task_id,
                "name": "v002",
                "revision": 1,
                "position": 1,
                "extension": "mp4",
                "status": "ready",
                "validation_status": "neutral",
            }
        ]
        self._post_kitsu("/import/kitsu/preview-files", payload)
        stored = PreviewFile.get(new_id)
        self.assertIsNotNone(stored)
        self.assertTrue((stored.data or {}).get("imported_only"))
        self._post_kitsu("/import/kitsu/preview-files", payload)

    def test_import_build_jobs(self):
        playlist = Playlist.create(
            name="Build job test",
            project_id=self.project.id,
            for_entity="shot",
            shots=[],
        )
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "playlist_id": str(playlist.id),
                "status": "succeeded",
                "job_type": "movie",
            }
        ]
        self._post_kitsu("/import/kitsu/build-jobs", payload)
        self.assertIsNotNone(BuildJob.get(new_id))
        self._post_kitsu("/import/kitsu/build-jobs", payload)

    def test_import_attachment_files(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "name": "bug.png",
                "size": 42,
                "extension": "png",
                "mimetype": "image/png",
                "comment_id": self.comment["id"],
            }
        ]
        self._post_kitsu("/import/kitsu/attachment-files", payload)
        self.assertIsNotNone(AttachmentFile.get(new_id))
        self._post_kitsu("/import/kitsu/attachment-files", payload)

    def test_import_comments_names_the_task_the_author_and_the_flags(self):
        # Kitsu reloads an imported comment from its task, and a client
        # skips the ones it cannot read.
        payload = [
            {
                "id": str(fields.gen_uuid()),
                "object_id": self.task_id,
                "object_type": "Task",
                "text": "Imported comment",
                "person_id": str(self.person.id),
                "task_status_id": str(self.task_status.id),
                "for_client": True,
                "is_draft": True,
            }
        ]
        added = self.capture_events("comment:new")

        self._post_kitsu("/import/kitsu/comments", payload)

        self.assertEqual(
            [
                (
                    event["task_id"],
                    event["person_id"],
                    event["for_client"],
                    event["is_draft"],
                )
                for event in added
            ],
            [(self.task_id, str(self.person.id), True, True)],
        )

    def test_non_admin_is_denied(self):
        """
        Every /import/kitsu/* route is admin-only: a non-admin caller
        gets a 403 and no row gets created.
        """
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()

        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "project_id": self.project_id,
                "task_type_id": str(self.task_type.id),
                "name": "Should not import",
                "date": "2026-06-01",
            }
        ]
        self._post_kitsu("/import/kitsu/milestones", payload, code=403)
        self.assertIsNone(Milestone.get(new_id))

    def test_project_manager_is_denied(self):
        """
        A manager of the project is not an admin either: the import writes
        the rows without the checks of the regular routes.
        """
        manager = self.generate_fixture_user_manager()
        projects_service.add_team_member(self.project_id, manager["id"])
        self.log_in_manager()

        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "project_id": self.project_id,
                "task_type_id": str(self.task_type.id),
                "name": "Should not import",
                "date": "2026-06-01",
            }
        ]
        self._post_kitsu("/import/kitsu/milestones", payload, code=403)
        self.assertIsNone(Milestone.get(new_id))

    def test_silent_flag_skips_event_emission(self):
        """
        ``?silent=true`` is what sync-push uses to dodge the per-row
        events.emit storm: no api_event row is written and no Redis
        publish happens. The Milestone itself still gets created.
        """
        from zou.app.models.event import ApiEvent

        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "project_id": self.project_id,
                "task_type_id": str(self.task_type.id),
                "name": "Silent milestone",
                "date": "2026-06-01",
            }
        ]
        events_before = ApiEvent.query.count()
        self._post_kitsu("/import/kitsu/milestones?silent=true", payload)
        self.assertIsNotNone(Milestone.get(new_id))
        self.assertEqual(ApiEvent.query.count(), events_before)

        # And the noisy default still does emit.
        noisy_id = str(fields.gen_uuid())
        payload[0]["id"] = noisy_id
        payload[0]["name"] = "Noisy milestone"
        self._post_kitsu("/import/kitsu/milestones", payload)
        self.assertGreater(ApiEvent.query.count(), events_before)

    def test_import_projects(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "name": "Imported Production",
                "project_status_id": str(self.open_status.id),
                "production_type": "short",
                "team": [],
            }
        ]
        self._post_kitsu("/import/kitsu/projects", payload)
        self.assertEqual(Project.get(new_id).name, "Imported Production")
        self._post_kitsu("/import/kitsu/projects", payload)

    def test_import_entities(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "name": "Imported Asset",
                "project_id": self.project_id,
                "entity_type_id": str(self.asset_type.id),
                "entities_in": [],
                "entities_out": [],
            }
        ]
        self._post_kitsu("/import/kitsu/entities", payload)
        self.assertEqual(Entity.get(new_id).name, "Imported Asset")
        self._post_kitsu("/import/kitsu/entities", payload)

    def test_an_import_removes_the_memoized_rows(self):
        # Memoize the project under its first name.
        projects_service.get_project(self.project_id)
        payload = [{**self.project.serialize(), "name": "Renamed", "team": []}]
        self._post_kitsu("/import/kitsu/projects?silent=true", payload)
        self.assertEqual(
            projects_service.get_project(self.project_id)["name"], "Renamed"
        )

    def test_import_entity_links(self):
        other_asset = self.generate_fixture_asset(
            "Linked Tree", "Another asset"
        )
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "entity_in_id": str(self.asset.id),
                "entity_out_id": str(other_asset.id),
                "nb_occurences": 1,
                "label": "animation",
                # EntityLink.create_from_import deletes this key without
                # checking it is there, unlike every other model. The sync
                # push always sends it, so the payload does too.
                "type": "EntityLink",
            }
        ]
        self._post_kitsu("/import/kitsu/entity-links", payload)
        # EntityLink has a composite primary key, get(id) cannot serve it.
        self.assertEqual(EntityLink.get_by(id=new_id).label, "animation")
        self._post_kitsu("/import/kitsu/entity-links", payload)

    def test_import_tasks(self):
        new_id = str(fields.gen_uuid())
        payload = [
            {
                "id": new_id,
                "name": "imported",
                "project_id": self.project_id,
                "task_type_id": str(self.task_type.id),
                "task_status_id": str(self.task_status.id),
                "entity_id": str(self.asset.id),
                "assignees": [],
            }
        ]
        self._post_kitsu("/import/kitsu/tasks", payload)
        self.assertEqual(Task.get(new_id).name, "imported")
        self._post_kitsu("/import/kitsu/tasks", payload)

    def test_import_refuses_a_relation_that_is_not_a_list_of_ids(self):
        new_id = str(fields.gen_uuid())
        self.spare_fixtures_from_rollbacks()
        for value in ("", {}, [5]):
            with self.subTest(value=value):
                payload = [
                    {
                        "id": new_id,
                        "name": "Imported Asset",
                        "project_id": self.project_id,
                        "entity_type_id": str(self.asset_type.id),
                        "entity_concept_links": value,
                    }
                ]
                result = self._post_kitsu(
                    "/import/kitsu/entities", payload, code=400
                )
                self.assertIn("entity_concept_links", result["message"])
                self.assertIsNone(Entity.get(new_id))

    def test_a_malformed_entry_is_refused_by_name(self):
        self.spare_fixtures_from_rollbacks()
        asset = {
            "name": "Imported Asset",
            "project_id": self.project_id,
            "entity_type_id": str(self.asset_type.id),
        }
        for entry in (asset, {**asset, "id": "not-an-id"}):
            with self.subTest(entry=entry):
                result = self._post_kitsu(
                    "/import/kitsu/entities", [entry], code=400
                )
                self.assertIn(f"Entry {entry.get('id')}", result["message"])

    def test_import_rejects_a_body_that_is_not_a_list(self):
        self._post_kitsu("/import/kitsu/entities", {"id": "nope"}, code=400)
