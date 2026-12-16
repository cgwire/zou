import os
import shutil
import tempfile
import threading
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from tests.base import ApiDBTestCase
from zou.app import config
from zou.app.models.build_job import BuildJob
from zou.app.models.playlist import Playlist
from zou.app.services import (
    playlist_builds_service,
    playlists_service,
    preview_files_service,
)
from zou.app.stores import file_store
from zou.app.utils import fields, fs, remote_job
from zou.utils import movie
from zou.utils.movie import EncodingParameters


class PlaylistsServiceTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project_standard()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.episode_2 = self.generate_fixture_episode("E02")
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.sequence_dict = self.sequence.serialize()

    def generate_fixture_preview_files(self):
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.task = self.generate_fixture_shot_task()
        self.preview_file_1 = self.generate_fixture_preview_file(revision=1)
        # The latest revision, and the one self.preview_file points at.
        self.preview_file_2 = self.generate_fixture_preview_file(revision=2)

    def generate_fixture_playlists(self):
        Playlist.create(
            name="Playlist 1",
            shots={},
            project_id=self.project.id,
            episode_id=self.episode.id,
        )
        Playlist.create(
            name="Playlist 2", shots={}, project_id=self.project_standard.id
        )
        Playlist.create(
            name="Playlist 3",
            shots={},
            project_id=self.project.id,
            episode_id=self.episode_2.id,
        )
        self.playlist = Playlist.create(
            name="Playlist 4",
            shots={},
            project_id=self.project.id,
            episode_id=self.episode_2.id,
        )
        return self.playlist.serialize()

    def test_start_and_end_build_job(self):
        """
        The two ends of a playlist build: the row the clients poll while the
        movie is being encoded, then its final status.
        """
        playlist = self.generate_fixture_playlists()

        job = playlist_builds_service.start_build_job(playlist)
        self.assertEqual(job["status"], "running")
        self.assertEqual(job["playlist_id"], playlist["id"])
        self.assertIsNone(job["ended_at"])

        job = playlist_builds_service.end_build_job(playlist, job, False)
        self.assertEqual(job["status"], "failed")
        self.assertIsNotNone(job["ended_at"])

    def test_end_build_job_message(self):
        """
        The optional message explains a degraded build to whoever looks
        at the job afterwards.
        """
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)
        job = playlist_builds_service.end_build_job(
            playlist, job, True, message="built by the concat filter"
        )
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(job["message"], "built by the concat filter")

    def test_build_playlist_movie_file_reports_the_fallback(self):
        """
        When the concat demuxer rejects the previews and the re-encoding
        concat filter builds the movie instead, the job says so rather
        than reporting a plain success (cgwire/kitsu#2184).
        """
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)
        params = EncodingParameters(width=1920, height=1080, fps="25.00")

        def fake_build(mode, tmp_file_paths, movie_file_path, **kwargs):
            if mode is movie.concat_demuxer:
                return {
                    "success": False,
                    "message": "a.mp4 has an unexpected video/audio "
                    "stream number (3)",
                }
            open(movie_file_path, "w").close()
            return {"success": True}

        with (
            patch.object(
                playlists_service,
                "playlist_previews",
                return_value=[{"id": "a", "extension": "mp4"}],
            ),
            patch.object(
                playlist_builds_service,
                "retrieve_playlist_tmp_files",
                return_value=[("/tmp/a.mp4", "a.mp4")],
            ),
            patch.object(movie, "build_playlist_movie", fake_build),
            patch.object(playlist_builds_service.file_store, "add_movie"),
        ):
            job = playlist_builds_service.build_playlist_movie_file(
                playlist, job, [], params, False, False
            )

        self.assertEqual(job["status"], "succeeded")
        self.assertIn("concat filter", job["message"])
        self.assertIn("stream number", job["message"])

    def test_a_handed_over_remote_build_stays_running(self):
        """
        When the worker stops while Nomad builds the movie, the build goes
        on in the next worker: it is neither failed nor ended.
        """
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)
        params = EncodingParameters(width=1920, height=1080, fps="25.00")

        with (
            patch.object(
                playlists_service,
                "playlist_previews",
                return_value=[{"id": "a", "extension": "mp4"}],
            ),
            patch.object(
                playlist_builds_service,
                "_run_remote_job_build_playlist",
                side_effect=remote_job.NomadJobHandedOver(),
            ),
            patch.object(
                playlist_builds_service, "end_build_job"
            ) as end_build_job,
        ):
            self.assertRaises(
                remote_job.NomadJobHandedOver,
                playlist_builds_service.build_playlist_movie_file,
                playlist,
                job,
                [],
                params,
                False,
                True,
            )

        end_build_job.assert_not_called()

    def build_locally(self, playlist, job, full, demuxer_succeeds=True):
        """
        Run a local build where ffmpeg is faked. Return the ended job and
        the concatenation modes, in the order of the calls.
        """
        params = EncodingParameters(width=1920, height=1080, fps="25.00")
        modes = []

        def fake_build(mode, tmp_file_paths, movie_file_path, **kwargs):
            modes.append(mode)
            if mode is movie.concat_demuxer and not demuxer_succeeds:
                return {"success": False, "message": "rejected"}
            open(movie_file_path, "w").close()
            return {"success": True}

        with (
            patch.object(
                playlists_service,
                "playlist_previews",
                return_value=[{"id": "a", "extension": "mp4"}],
            ),
            patch.object(
                playlist_builds_service,
                "retrieve_playlist_tmp_files",
                return_value=[("/tmp/a.mp4", "a.mp4")],
            ),
            patch.object(movie, "build_playlist_movie", fake_build),
            patch.object(playlist_builds_service.file_store, "add_movie"),
        ):
            job = playlist_builds_service.build_playlist_movie_file(
                playlist, job, [], params, full, False
            )
        return job, modes

    def test_a_full_build_uses_the_concat_filter_only(self):
        """
        A full build encodes again: the demuxer is never tried, and no
        fallback is reported.
        """
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)

        job, modes = self.build_locally(playlist, job, full=True)

        self.assertEqual(modes, [movie.concat_filter])
        self.assertEqual(job["status"], "succeeded")
        self.assertIsNone(job["message"])

    def test_a_build_accepted_by_the_demuxer_encodes_nothing(self):
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)

        job, modes = self.build_locally(playlist, job, full=False)

        self.assertEqual(modes, [movie.concat_demuxer])
        self.assertEqual(job["status"], "succeeded")
        self.assertIsNone(job["message"])

    def test_a_failed_remote_build_fails_its_job(self):
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)
        params = EncodingParameters(width=1920, height=1080, fps="25.00")

        with (
            patch.object(
                playlists_service,
                "playlist_previews",
                return_value=[{"id": "a", "extension": "mp4"}],
            ),
            patch.object(
                playlist_builds_service,
                "_run_remote_job_build_playlist",
                side_effect=RuntimeError("nomad is down"),
            ),
        ):
            with self.assertRaisesRegex(
                Exception, "Failure while building playlist"
            ):
                playlist_builds_service.build_playlist_movie_file(
                    playlist, job, [], params, False, True
                )

        self.assertEqual(BuildJob.get(job["id"]).status.code, "failed")

    def test_a_remote_build_downloads_no_preview(self):
        """
        The remote runner fetches the previews itself: the worker neither
        downloads them nor checks them.
        """
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)
        params = EncodingParameters(width=1920, height=1080, fps="25.00")
        previews = [{"id": "preview-1", "extension": "mp4"}]

        with (
            patch.object(
                playlists_service, "playlist_previews", return_value=previews
            ),
            patch.object(
                playlist_builds_service, "retrieve_playlist_tmp_files"
            ) as retrieve,
            patch.object(
                playlist_builds_service, "_run_remote_job_build_playlist"
            ) as run_remote,
        ):
            job = playlist_builds_service.build_playlist_movie_file(
                playlist, job, [], params, False, True
            )

        retrieve.assert_not_called()
        self.assertEqual(run_remote.call_args.args[2], previews)
        self.assertEqual(job["status"], "succeeded")

    def test_a_remote_build_without_movie_dispatches_nothing(self):
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)
        params = EncodingParameters(width=1920, height=1080, fps="25.00")

        with (
            patch.object(
                playlists_service, "playlist_previews", return_value=[]
            ),
            patch.object(
                playlist_builds_service, "_run_remote_job_build_playlist"
            ) as run_remote,
        ):
            with self.assertRaisesRegex(
                Exception, "Failure while building playlist"
            ):
                playlist_builds_service.build_playlist_movie_file(
                    playlist, job, [], params, False, True
                )

        run_remote.assert_not_called()
        self.assertEqual(BuildJob.get(job["id"]).status.code, "failed")

    def test_a_remote_build_warms_the_download_cache(self):
        """
        The built movie is fetched right after the remote job, into the
        cache entry the download route reads.
        """
        job = {"id": fields.gen_uuid()}
        params = EncodingParameters(width=1920, height=1080, fps="25.00")
        movie_file_path = playlist_builds_service.get_playlist_movie_file_path(
            job
        )
        self.addCleanup(fs.rm_file, movie_file_path)

        with (
            patch.object(playlist_builds_service.remote_job, "run_job"),
            patch.object(
                playlist_builds_service.config_store,
                "get_nomad_playlist_job",
                return_value="zou-playlist",
            ),
            patch.object(
                playlist_builds_service.file_store,
                "open_movie",
                return_value=iter([b"built ", b"movie"]),
            ),
        ):
            playlist_builds_service._run_remote_job_build_playlist(
                MagicMock(), job, [], params, movie_file_path, False
            )

        self.assertEqual(
            movie_file_path,
            fs.get_cache_file_path(config, "playlists", job["id"], "mp4"),
        )
        with open(movie_file_path, "rb") as movie_file:
            self.assertEqual(movie_file.read(), b"built movie")

    def test_an_interrupted_download_leaves_no_truncated_movie(self):
        job = {"id": fields.gen_uuid()}
        params = EncodingParameters(width=1920, height=1080, fps="25.00")
        movie_file_path = playlist_builds_service.get_playlist_movie_file_path(
            job
        )
        self.addCleanup(fs.rm_file, movie_file_path)

        def interrupted(*_):
            yield b"built "
            raise ConnectionError("reset")

        with (
            patch.object(playlist_builds_service.remote_job, "run_job"),
            patch.object(
                playlist_builds_service.config_store,
                "get_nomad_playlist_job",
                return_value="zou-playlist",
            ),
            patch.object(
                playlist_builds_service.file_store, "open_movie", interrupted
            ),
        ):
            self.assertRaises(
                ConnectionError,
                playlist_builds_service._run_remote_job_build_playlist,
                MagicMock(),
                job,
                [],
                params,
                movie_file_path,
                False,
            )

        self.assertFalse(os.path.exists(movie_file_path))

    def test_build_playlist_job_mails_the_finished_build(self):
        # The job dict handed to the queue says "running" for ever: the
        # status to test is the one the build returns.
        self.generate_fixture_preview_files()
        self.generate_fixture_playlists()
        playlist = self.playlist.serialize()
        job = playlist_builds_service.start_build_job(playlist)
        finished = {**job, "status": "succeeded"}

        with (
            patch.object(
                playlist_builds_service,
                "build_playlist_movie_file",
                return_value=finished,
            ),
            patch.object(
                playlist_builds_service.emails, "send_email"
            ) as send_email,
        ):
            playlist_builds_service.build_playlist_job(
                playlist, job, [], None, self.user["id"], False, False
            )

        send_email.assert_called_once()
        self.assertIn(job["id"], send_email.call_args.args[1])

    def test_a_mail_failure_does_not_fail_a_finished_build(self):
        self.generate_fixture_playlists()
        playlist = self.playlist.serialize()
        job = playlist_builds_service.start_build_job(playlist)
        with (
            patch.object(
                playlist_builds_service,
                "build_playlist_movie_file",
                return_value={**job, "status": "succeeded"},
            ),
            patch.object(
                playlist_builds_service.emails,
                "send_email",
                side_effect=OSError("smtp"),
            ) as send_email,
        ):
            playlist_builds_service.build_playlist_job(
                playlist, job, [], None, self.user["id"], False, False
            )
        send_email.assert_called_once()

    def test_a_killed_worker_ends_the_build(self):
        self.generate_fixture_playlists()
        playlist = self.playlist.serialize()
        for ended, expected in [
            (False, "The build was interrupted."),
            (True, "codec"),
        ]:
            with self.subTest(ended=ended):
                job = playlist_builds_service.start_build_job(playlist)
                if ended:
                    playlist_builds_service.end_build_job(
                        playlist, job, False, "codec"
                    )
                playlist_builds_service.end_build_on_job_failure(
                    MagicMock(args=(playlist, job, [])), None, None, None, None
                )
                build_job = BuildJob.get(job["id"])
                self.assertEqual(build_job.status, "failed")
                self.assertEqual(build_job.message, expected)

    def test_the_build_mail_escapes_the_playlist_name(self):
        self.generate_fixture_preview_files()
        self.generate_fixture_playlists()
        self.playlist.update({"name": '<a href="https://evil">x</a>'})
        playlist = self.playlist.serialize()
        job = playlist_builds_service.start_build_job(playlist)
        finished = {**job, "status": "succeeded"}

        with (
            patch.object(
                playlist_builds_service,
                "build_playlist_movie_file",
                return_value=finished,
            ),
            patch.object(
                playlist_builds_service.emails, "send_email"
            ) as send_email,
        ):
            playlist_builds_service.build_playlist_job(
                playlist, job, [], None, self.user["id"], False, False
            )

        body = send_email.call_args.args[1]
        self.assertNotIn('<a href="https://evil">', body)
        self.assertIn("&lt;a href=", body)

    def test_build_playlist_job_mails_outside_the_app_context(self):
        # KITSU-API-52H: the RQ worker runs the job without app context. A
        # new thread has none either, unlike the test itself.
        self.generate_fixture_preview_files()
        self.generate_fixture_playlists()
        playlist = self.playlist.serialize()
        job = playlist_builds_service.start_build_job(playlist)
        finished = {**job, "status": "succeeded"}
        person_id = self.user["id"]
        errors = []

        def run_job():
            try:
                playlist_builds_service.build_playlist_job(
                    playlist, job, [], None, person_id, False, False
                )
            except Exception as exception:
                errors.append(exception)

        with (
            patch.object(
                playlist_builds_service,
                "build_playlist_movie_file",
                return_value=finished,
            ),
            patch.object(
                playlist_builds_service.emails, "send_email"
            ) as send_email,
        ):
            thread = threading.Thread(target=run_job)
            thread.start()
            thread.join()

        self.assertEqual(errors, [])
        send_email.assert_called_once()

    def test_playlist_tmp_copies_keep_their_own_file(self):
        """
        Two previews of a playlist may carry the same display name (the
        original file name option): their local copies used to overwrite
        each other, and pile up in TMP_DIR.
        """
        self.generate_fixture_preview_files()
        movie_fixture = self.get_fixture_file_path(
            os.path.join("videos", "test_preview_tiles.mp4")
        )
        previews = [
            self.preview_file_1.serialize(),
            self.preview_file_2.serialize(),
        ]
        for preview in previews:
            file_store.add_movie("previews", preview["id"], movie_fixture)
        tmp_dir = tempfile.mkdtemp()
        try:
            with patch.object(
                preview_files_service,
                "get_preview_file_name",
                return_value="render.mp4",
            ):
                copies = playlist_builds_service.retrieve_playlist_tmp_files(
                    previews, tmp_dir=tmp_dir
                )
            paths = [path for path, _ in copies]
            self.assertEqual(len(set(paths)), 2)
            self.assertTrue(all(path.startswith(tmp_dir) for path in paths))
            self.assertEqual([name for _, name in copies], ["render.mp4"] * 2)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            for preview in previews:
                file_store.remove_movie("previews", preview["id"], force=True)

    def test_a_movie_stored_as_low_def_only_is_found(self):
        self.generate_fixture_preview_files()
        movie_fixture = self.get_fixture_file_path(
            os.path.join("videos", "test_preview_tiles.mp4")
        )
        preview = self.preview_file_1.serialize()
        file_store.add_movie("lowdef", preview["id"], movie_fixture)
        tmp_dir = tempfile.mkdtemp()
        try:
            path, _ = playlist_builds_service.retrieve_playlist_tmp_file(
                preview, tmp_dir
            )
            self.assertTrue(os.path.exists(path))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            file_store.remove_movie("lowdef", preview["id"], force=True)

    def test_a_picture_preview_is_copied_from_its_original(self):
        self.generate_fixture_preview_files()
        self.preview_file_1.update({"extension": "png"})
        preview = self.preview_file_1.serialize()
        picture_fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png")
        )
        file_store.add_picture("original", preview["id"], picture_fixture)
        tmp_dir = tempfile.mkdtemp()
        try:
            path, _ = playlist_builds_service.retrieve_playlist_tmp_file(
                preview, tmp_dir
            )
            with (
                open(path, "rb") as copy,
                open(picture_fixture, "rb") as original,
            ):
                self.assertEqual(copy.read(), original.read())
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            file_store.remove_picture("original", preview["id"], force=True)

    def test_a_movie_missing_from_every_version_is_not_found(self):
        self.generate_fixture_preview_files()
        preview = self.preview_file_1.serialize()
        self.assertRaises(
            fs.ConfirmedFileNotFound,
            playlist_builds_service._retrieve_playlist_movie,
            preview,
        )

    def test_a_transient_failure_does_not_switch_movie_version(self):
        # Only a confirmed absence sends the build to the next version: a
        # storage hiccup must not concatenate the low def movie instead.
        self.generate_fixture_preview_files()
        preview = self.preview_file_1.serialize()
        with patch.object(
            playlist_builds_service.fs,
            "get_file_path_and_file",
            side_effect=playlist_builds_service.fs.FileNotFound("previews-x"),
        ) as get_file:
            with self.assertRaises(playlist_builds_service.fs.FileNotFound):
                playlist_builds_service._retrieve_playlist_movie(preview)
        self.assertEqual(get_file.call_count, 1)

    def test_playlist_zip_keeps_the_previews_sharing_a_name(self):
        tmp_dir = tempfile.mkdtemp()
        copies = []
        for index in range(2):
            path = os.path.join(tmp_dir, f"{index:04d}_render.mp4")
            with open(path, "w") as copy:
                copy.write(str(index))
            copies.append((path, "render.mp4"))
        playlist = {"id": "zip-names", "shots": []}
        try:
            with patch.object(
                playlist_builds_service,
                "retrieve_playlist_tmp_files",
                return_value=copies,
            ):
                zip_path = playlist_builds_service.build_playlist_zip_file(
                    playlist
                )
            with ZipFile(zip_path) as archive:
                self.assertEqual(
                    archive.namelist(), ["render.mp4", "0001_render.mp4"]
                )
            os.remove(zip_path)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_the_zip_lists_the_missing_files(self):
        # No file of these previews is in the storage.
        self.generate_fixture_preview_files()
        zip_path = playlist_builds_service.build_playlist_zip_file(
            {
                "id": "zip-missing",
                "shots": [{"preview_file_id": str(self.preview_file_1.id)}],
            }
        )
        try:
            with ZipFile(zip_path) as archive:
                self.assertEqual(archive.namelist(), ["missing.txt"])
                names = archive.read("missing.txt").decode().splitlines()
            self.assertEqual(
                names,
                [
                    preview_files_service.get_preview_file_name(
                        str(self.preview_file_1.id)
                    )
                ],
            )
        finally:
            os.remove(zip_path)

    def test_a_build_without_tmp_dir_still_ends_its_job(self):
        # The working directory was created before the try: a full or
        # missing TMP_DIR left the job "running" for ever.
        with (
            patch.object(
                playlist_builds_service.tempfile,
                "mkdtemp",
                side_effect=OSError("No space left on device"),
            ),
            patch.object(
                playlist_builds_service, "end_build_job", return_value={}
            ) as end_build_job,
        ):
            with self.assertRaises(Exception):
                playlist_builds_service.build_playlist_movie_file(
                    {"id": "playlist"}, {"id": "job"}, [], None, False, False
                )
        end_build_job.assert_called_once()

    def test_a_failed_concatenation_is_logged(self):
        # The log call used to hand a tuple to two placeholders: the
        # logging module reported its own error and the trace was lost.
        from zou.app import app

        def broken_mode(*args, **kwargs):
            raise RuntimeError("ffmpeg exploded")

        with self.assertLogs(app.logger, level="ERROR") as logs:
            success, _ = playlist_builds_service._run_concatenation(
                {"id": "pl-1"},
                {"id": "job-1"},
                [],
                "/tmp/out.mp4",
                None,
                broken_mode,
            )
        self.assertFalse(success)
        self.assertTrue(
            any("Unable to build playlist" in line for line in logs.output)
        )

    def test_end_build_job_of_a_deleted_job(self):
        # The job row may be gone by the time the build ends: its files
        # were removed before the build stored the movie, so they must
        # not stay orphaned, and the caller gets an empty dict rather
        # than a crash inside the queue worker.
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)
        movie_file_path = playlist_builds_service.get_playlist_movie_file_path(
            job
        )
        with open(movie_file_path, "w") as movie_file:
            movie_file.write("movie")
        BuildJob.get(job["id"]).delete()

        with (
            patch.object(playlist_builds_service.events, "emit") as emit,
            patch.object(
                playlist_builds_service.file_store, "remove_movie"
            ) as remove_movie,
        ):
            self.assertEqual(
                playlist_builds_service.end_build_job(playlist, job, True),
                {},
            )

        emit.assert_not_called()
        remove_movie.assert_called_once_with("playlists", job["id"])
        self.assertFalse(os.path.exists(movie_file_path))

    def test_build_playlist_job_of_a_deleted_job(self):
        # KITSU-API-52Q: a build deleted while running ended in a KeyError
        # that flagged the queue job as failed.
        playlist = self.generate_fixture_playlists()
        job = playlist_builds_service.start_build_job(playlist)

        with (
            patch.object(
                playlist_builds_service,
                "build_playlist_movie_file",
                return_value={},
            ),
            patch.object(
                playlist_builds_service.emails, "send_email"
            ) as send_email,
        ):
            playlist_builds_service.build_playlist_job(
                playlist, job, [], None, self.user["email"], False, False
            )

        send_email.assert_not_called()

    def test_remove_an_unknown_build_job(self):
        playlist = self.generate_fixture_playlists()
        self.assertIsNone(
            playlist_builds_service.remove_build_job(
                playlist, fields.gen_uuid()
            )
        )

    def test_remove_a_build_job_already_deleted(self):
        """
        The files and the event go even when the row is already gone, so
        that the clients drop the job.
        """
        playlist = self.generate_fixture_playlists()
        job = {"id": fields.gen_uuid()}

        with (
            patch.object(playlist_builds_service.file_store, "remove_movie"),
            patch.object(playlist_builds_service.events, "emit") as emit,
        ):
            playlist_builds_service.remove_build_job_impl(playlist, job)

        emit.assert_called_once_with(
            "build-job:delete",
            {"build_job_id": job["id"], "playlist_id": playlist["id"]},
            project_id=playlist["project_id"],
        )


class PlaylistDownloadContextNameTestCase(ApiDBTestCase):
    """
    The slug that starts the file names of the playlist downloads.
    """

    tvshow = {"name": "My Show", "production_type": "tvshow"}

    def context_name(self, project, **playlist):
        return playlist_builds_service.get_playlist_download_context_name(
            project, playlist
        )

    def test_a_feature_film_is_named_after_its_production(self):
        self.assertEqual(
            self.context_name(
                {"name": "My Film", "production_type": "featurefilm"},
                episode_id=None,
            ),
            "my_film",
        )

    def test_a_tv_show_adds_the_episode(self):
        episode = self.generate_fixture_episode()
        self.assertEqual(
            self.context_name(self.tvshow, episode_id=str(episode.id)),
            "my_show_e01",
        )

    def test_a_tv_show_names_the_playlists_without_episode(self):
        self.assertEqual(
            self.context_name(
                self.tvshow,
                episode_id=None,
                is_for_all=True,
                for_entity="asset",
            ),
            "my_show_all_assets",
        )
        self.assertEqual(
            self.context_name(
                self.tvshow,
                episode_id=None,
                is_for_all=True,
                for_entity="shot",
            ),
            "my_show_all_shots",
        )
        self.assertEqual(
            self.context_name(self.tvshow, episode_id=None, is_for_all=False),
            "my_show_main_pack",
        )


class PlaylistZipBuildTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_episode("E01")
        self.project_id = str(self.project.id)
        self.serialized_episode = self.episode.serialize(obj_type="Episode")
        self.episode_id = str(self.episode.id)

        self.generate_fixture_sequence("SE01")
        self.serialized_sequence = self.sequence.serialize(obj_type="Sequence")

        self.generate_fixture_shot("SE01")
        self.generate_fixture_shot("SE02")
        self.generate_fixture_shot("SE03")

    def tearDown(self):
        super().tearDown()
        self.delete_test_folder()

    def test_concurrent_zip_builds_keep_their_own_file(self):
        # Two downloads of the same playlist: the second build must not
        # remove the archive the first one is about to send.
        playlist = self.generate_fixture_playlist("Playlist 1")
        first_path = playlist_builds_service.build_playlist_zip_file(playlist)
        second_path = playlist_builds_service.build_playlist_zip_file(playlist)
        try:
            self.assertNotEqual(first_path, second_path)
            self.assertTrue(os.path.exists(first_path))
        finally:
            for path in (first_path, second_path):
                if os.path.exists(path):
                    os.remove(path)
