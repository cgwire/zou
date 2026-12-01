import os
import shutil
import tempfile
import threading
import unittest
import uuid
from unittest import mock

import click
import gazu

from tests.base import ApiDBTestCase
from zou.app.commands import (
    sync_files_service,
)
from zou.app.models.preview_file_storage_state import (
    PreviewFileStorageState,
)
from zou.app.stores import file_store


class FileCallbackTestCase(ApiDBTestCase):
    """
    The listeners downloading what an event announced: a preview, a
    preview background, a thumbnail.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person_id = str(self.person.id)

    def test_a_thumbnail_event_carries_the_id_of_its_own_model(self):
        """
        person:set-thumbnail and its siblings are emitted with a
        <model>_id, never a preview_file_id: the thumbnail of a person is
        stored under the person id.
        """
        with mock.patch.object(
            sync_files_service, "download_thumbnail_from_another_instance"
        ) as download:
            sync_files_service.get_retrieve_thumbnail("person")(
                {"person_id": self.person_id}
            )
        download.assert_called_once_with("person", self.person_id)

    def test_a_downloaded_thumbnail_is_announced_locally(self):
        captured = self.capture_events("person:set-thumbnail")
        with mock.patch.object(
            sync_files_service, "download_thumbnail_from_another_instance"
        ):
            sync_files_service.get_retrieve_thumbnail("person")(
                {"person_id": self.person_id}
            )
        self.assertEqual(len(captured), 1)

    def test_a_downloaded_preview_is_announced_locally(self):
        self.generate_base_context()
        self.generate_fixture_asset()
        self.generate_fixture_task()
        preview_file = self.generate_fixture_preview_file()
        captured = self.capture_events("preview-file:add-file")
        with mock.patch.object(
            sync_files_service, "download_preview_from_another_instance"
        ):
            sync_files_service.retrieve_preview_file(
                {"preview_file_id": str(preview_file.id)}
            )
        self.assertEqual(len(captured), 1)

    def test_a_downloaded_preview_background_is_announced_locally(self):
        preview_background_file = (
            self.generate_fixture_preview_background_file()
        )
        captured = self.capture_events("preview-background-file:add-file")
        with mock.patch.object(
            sync_files_service,
            "download_preview_background_from_another_instance",
        ):
            sync_files_service.retrieve_preview_background_file(
                {"preview_background_file_id": str(preview_background_file.id)}
            )
        self.assertEqual(len(captured), 1)

    def test_a_preview_not_synced_yet_is_skipped(self):
        """
        The event can arrive before the row: the handler must not die on
        the missing row.
        """
        captured = self.capture_events("preview-file:add-file")
        with mock.patch.object(gazu.client, "download") as download:
            sync_files_service.retrieve_preview_file(
                {"preview_file_id": str(uuid.uuid4())}
            )
        download.assert_not_called()
        self.assertEqual(captured, [])

    def test_a_preview_background_not_synced_yet_is_skipped(self):
        captured = self.capture_events("preview-background-file:add-file")
        with mock.patch.object(gazu.client, "download") as download:
            sync_files_service.retrieve_preview_background_file(
                {"preview_background_file_id": str(uuid.uuid4())}
            )
        download.assert_not_called()
        self.assertEqual(captured, [])

    def test_a_file_event_this_instance_emitted_is_ignored(self):
        with mock.patch.object(
            sync_files_service, "download_preview_from_another_instance"
        ) as download_preview, mock.patch.object(
            sync_files_service,
            "download_preview_background_from_another_instance",
        ) as download_background, mock.patch.object(
            sync_files_service, "download_thumbnail_from_another_instance"
        ) as download_thumbnail:
            sync_files_service.retrieve_preview_file(
                {"preview_file_id": str(uuid.uuid4()), "sync": True}
            )
            sync_files_service.retrieve_preview_background_file(
                {
                    "preview_background_file_id": str(uuid.uuid4()),
                    "sync": True,
                }
            )
            sync_files_service.get_retrieve_thumbnail("person")(
                {"person_id": self.person_id, "sync": True}
            )
        download_background.assert_not_called()
        download_preview.assert_not_called()
        download_thumbnail.assert_not_called()

    def test_a_preview_event_without_its_row_does_not_stop_the_replay(self):
        """
        The rows of the last events can be missing here. The file events
        after them must still be downloaded.
        """
        with mock.patch.object(
            gazu.client,
            "fetch_all",
            return_value=[
                {
                    "id": "ev-2",
                    "name": "person:set-thumbnail",
                    "data": {"person_id": self.person_id},
                },
                {
                    "id": "ev-1",
                    "name": "preview-file:add-file",
                    "data": {"preview_file_id": str(uuid.uuid4())},
                },
            ],
        ), mock.patch.object(
            gazu.client,
            "download",
            return_value=mock.Mock(status_code=404),
        ) as download, mock.patch.object(
            sync_files_service.time, "sleep"
        ):
            sync_files_service.run_last_events_files()
        self.assertIn(
            f"/pictures/thumbnails/persons/{self.person_id}.png",
            [call.args[0] for call in download.call_args_list],
        )


class DownloadFileTestCase(unittest.TestCase):
    """
    The local copy of a file read from the object storage.
    """

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.file_path = os.path.join(self.folder, "preview.mp4")

    def test_partial_file_removed_on_error(self):
        def failing_dl_func(prefix, preview_file_id):
            yield b"partial content"
            raise RuntimeError("stream interrupted")

        with open(self.file_path, "wb") as previous:
            previous.write(b"previous complete content")

        sync_files_service.download_file(
            self.file_path, "previews", failing_dl_func, "preview-id"
        )
        # The previous download is not truncated either.
        with open(self.file_path, "rb") as downloaded:
            self.assertEqual(downloaded.read(), b"previous complete content")
        self.assertEqual(os.listdir(self.folder), ["preview.mp4"])

    def test_successful_download_keeps_file(self):
        def dl_func(prefix, preview_file_id):
            yield b"full content"

        sync_files_service.download_file(
            self.file_path, "previews", dl_func, "preview-id"
        )
        with open(self.file_path, "rb") as downloaded:
            self.assertEqual(downloaded.read(), b"full content")


class DownloadEntityThumbnailTestCase(ApiDBTestCase):
    """
    The local copy of an avatar read from the object storage. With the
    local backend, the storage file and the local copy are the same file.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person.update({"has_avatar": True})
        fixture = os.path.join(
            os.path.dirname(__file__),
            "..",
            "fixtures",
            "thumbnails",
            "th01.png",
        )
        with open(fixture, "rb") as fixture_file:
            self.content = fixture_file.read()
        file_store.add_picture("thumbnails", str(self.person.id), fixture)
        self.file_path = sync_files_service.local_picture.path(
            f"thumbnails-{self.person.id}"
        )

    def read_local_avatar(self):
        with open(self.file_path, "rb") as avatar:
            return avatar.read()

    def test_the_avatar_stored_locally_is_not_emptied(self):
        self.assertEqual(self.read_local_avatar(), self.content)
        sync_files_service.download_entity_thumbnail(self.person)
        self.assertEqual(self.read_local_avatar(), self.content)

    def test_a_failed_read_does_not_truncate_the_avatar(self):
        def failing_open_picture(prefix, id):
            yield b"partial"
            raise RuntimeError("stream interrupted")

        with mock.patch.object(
            file_store, "open_picture", failing_open_picture
        ):
            sync_files_service.download_entity_thumbnail(self.person)
        self.assertEqual(self.read_local_avatar(), self.content)


class DownloadFromAnotherInstanceTestCase(unittest.TestCase):
    """
    The transfer of one stored file from the source instance: download to a
    temporary path, hand it to the local store, clean up either way.
    """

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.file_path = os.path.join(self.folder, "thumbnail.png")
        self.saved = []
        self.save_error = None
        self.errors = {}

    def save(self, prefix, id, file_path):
        if self.save_error is not None:
            raise self.save_error
        self.saved.append((prefix, id, file_path))

    def download(
        self,
        exists=False,
        force=False,
        status_code=200,
        attemps=3,
        error=None,
    ):
        def fake_download(path, file_path, **kwargs):
            with open(file_path, "wb") as downloaded:
                downloaded.write(b"content")
            if error is not None:
                raise error
            return mock.Mock(status_code=status_code)

        # A failed attempt waits half a second before the next one: the
        # waits are patched out.
        with mock.patch.object(
            sync_files_service.gazu.client,
            "download",
            side_effect=fake_download,
        ) as downloaded, mock.patch.object(sync_files_service.time, "sleep"):
            sync_files_service.download_file_from_another_instance(
                "/pictures/thumbnails/persons/id.png",
                self.file_path,
                lambda prefix, id: exists,
                self.save,
                "thumbnails",
                "person-id",
                number_attemps=attemps,
                force=force,
                dict_errors=self.errors,
            )
        return downloaded

    def test_a_downloaded_file_reaches_the_store(self):
        self.download()
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.saved[0][0], "thumbnails")

    def test_the_temporary_file_does_not_survive_the_transfer(self):
        self.download()
        self.assertFalse(os.path.exists(self.file_path))

    def test_a_file_already_in_the_store_is_not_downloaded_again(self):
        downloaded = self.download(exists=True)
        downloaded.assert_not_called()
        self.assertEqual(self.saved, [])

    def test_a_resync_downloads_it_anyway(self):
        downloaded = self.download(exists=True, force=True)
        self.assertEqual(downloaded.call_count, 1)

    def test_a_failed_download_is_retried(self):
        downloaded = self.download(status_code=500, attemps=3)
        self.assertEqual(downloaded.call_count, 3)
        self.assertIn("person-id", self.errors["thumbnails"])

    def test_an_interrupted_download_leaves_no_partial_file(self):
        self.download(error=ConnectionError("connection reset"))
        self.assertFalse(os.path.exists(self.file_path))
        self.assertEqual(self.saved, [])
        self.assertIn("person-id", self.errors["thumbnails"])

    def test_a_failed_upload_is_reported_and_cleaned_up(self):
        """
        The store can refuse the file: the sync goes on, the error reaches
        the report and the temporary file does not fill the disk.
        """
        self.save_error = OSError("bucket unreachable")
        self.download()
        self.assertIn("Upload failed", str(self.errors))
        self.assertFalse(os.path.exists(self.file_path))

    def test_a_file_the_source_does_not_have_is_not_an_error(self):
        """
        A 404 means the row exists without its file on the source side.
        Reporting it would drown the errors that need an operator.
        """
        self.download(status_code=404)
        self.assertEqual(self.errors, {})

    def test_does_not_wait_for_a_file_still_processing_on_the_source(self):
        """
        A sync has no reason to wait for a remote file to finish building:
        it should fail (and retry the outer loop) right away rather than
        inherit gazu's default processing budget.
        """
        downloaded = self.download()
        self.assertEqual(
            downloaded.call_args.kwargs.get("processing_timeout"), 0
        )


class UnknownSourceProjectTestCase(ApiDBTestCase):
    def test_a_production_unknown_to_the_source_is_named(self):
        """
        Not reported as the TypeError of a lookup on None.
        """
        with mock.patch.object(
            sync_files_service.gazu.project,
            "get_project_by_name",
            return_value=None,
        ), self.assertRaises(click.ClickException) as context:
            sync_files_service.download_preview_files_from_another_instance(
                project="Elsewhere"
            )
        self.assertEqual(
            context.exception.message,
            "Project Elsewhere not found on the source instance.",
        )


class MultithreadErrorsTestCase(unittest.TestCase):
    """
    The error report the file sync fills from its worker pool.
    """

    def test_the_errors_are_nested_by_prefix(self):
        errors = {}
        sync_files_service.write_multithread_dict_errors(
            errors, "previews", "id-1", "boom"
        )
        sync_files_service.write_multithread_dict_errors(
            errors, "previews", "id-2", "bang"
        )
        sync_files_service.write_multithread_dict_errors(
            errors, "thumbnails", "id-1", "thud"
        )
        self.assertEqual(
            errors,
            {
                "previews": {"id-1": "boom", "id-2": "bang"},
                "thumbnails": {"id-1": "thud"},
            },
        )


class PoolWorkerErrorTestCase(ApiDBTestCase):
    """
    A multithreaded sync runs each download in a pool worker: an error
    raised outside the download retries must still reach the report.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person.update({"has_avatar": True})

    def test_a_worker_error_is_recorded(self):
        # The workers close the session: read the ID before.
        person_id = str(self.person.id)
        errors = {}
        pool = sync_files_service.Pool(2)
        with mock.patch.object(
            file_store,
            "exists_picture",
            side_effect=RuntimeError("storage down"),
        ), mock.patch.object(gazu.client, "download") as download:
            sync_files_service.download_thumbnails_from_another_instance(
                "person", pool=pool, dict_errors=errors
            )
            pool.close()
            pool.join()
        download.assert_not_called()
        thumbnail_errors = {
            str(id): error for id, error in errors["thumbnails"].items()
        }
        self.assertIn("storage down", thumbnail_errors[person_id])


class SyncSourceMovieTestCase(ApiDBTestCase):
    """
    Which movie prefixes are pulled from the other instance.
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_asset()
        self.generate_fixture_task()
        self.preview_file = self.generate_fixture_preview_file()

    def fetched_paths(self, sync_source_movie_files):
        with mock.patch.object(
            sync_files_service.config,
            "SYNC_SOURCE_MOVIE_FILES",
            sync_source_movie_files,
        ), mock.patch.object(
            sync_files_service, "download_file_from_another_instance"
        ) as download:
            sync_files_service.download_preview_from_another_instance(
                self.preview_file
            )
        return [call.args[0] for call in download.mock_calls]

    def test_the_source_movie_is_left_out_by_default(self):
        paths = self.fetched_paths(False)
        self.assertIn(
            f"/movies/originals/preview-files/{self.preview_file.id}.mp4",
            paths,
        )
        self.assertNotIn(
            f"/movies/source/preview-files/{self.preview_file.id}.mp4",
            paths,
        )

    def test_the_source_movie_is_pulled_when_asked_for(self):
        """
        An instance skipping the normalization stores its movie under the
        source prefix: without it the copy would hold no movie at all.
        """
        paths = self.fetched_paths(True)
        self.assertIn(
            f"/movies/source/preview-files/{self.preview_file.id}.mp4",
            paths,
        )


class RecordSyncedPreviewStatesTestCase(ApiDBTestCase):
    """
    download_preview_from_another_instance runs in a ThreadPool worker
    when the sync is multithreaded (download_files_from_another_instance
    with multithreaded=True), which carries no Flask app context.
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_asset()
        self.generate_fixture_task()
        self.preview_file = self.generate_fixture_preview_file()
        self.preview_file_id = str(self.preview_file.id)

    def test_records_states_when_called_without_an_app_context(self):
        errors = []

        def run():
            try:
                with mock.patch.object(
                    file_store, "exists_confirmed", return_value=True
                ):
                    sync_files_service._record_synced_preview_states(
                        self.preview_file_id, "mp4"
                    )
            except Exception as e:
                errors.append(e)

        thread = threading.Thread(target=run)
        thread.start()
        thread.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertGreater(
            PreviewFileStorageState.query.filter_by(
                preview_file_id=self.preview_file_id
            ).count(),
            0,
        )
