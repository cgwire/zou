import base64
import json
import os
import shutil
import tempfile
import unittest
import zlib
from unittest.mock import patch

import ffmpeg

from zou.remote import config_payload
from zou.remote import playlist as remote_playlist
from zou.utils import movie

FIXTURE_MOVIE = "./tests/fixtures/videos/test_preview_small.mp4"


class FakeBackend:
    """
    A storage backend holding movies under the given keys only, like an
    instance that skipped the high def normalization. A key of `failing`
    raises a transient error.
    """

    encryptor = None

    def __init__(self, keys, failing=()):
        self.keys = keys
        self.failing = failing
        self.reads = []

    def read_chunks(self, filename):
        self.reads.append(filename)
        if filename in self.failing:
            raise ConnectionError("503 Service Unavailable")
        if filename not in self.keys:
            raise FileNotFoundError(filename)
        yield b"movie-bytes"


class FakeStorage:
    def __init__(self, keys, failing=()):
        self.backend = FakeBackend(keys, failing)

    @property
    def reads(self):
        return self.backend.reads


class FetchInputsTestCase(unittest.TestCase):
    def test_a_movie_stored_as_low_def_only_is_fetched(self):
        storage = FakeStorage({"lowdef-abc"})
        with tempfile.TemporaryDirectory() as outdir:
            inputs = remote_playlist._fetch_inputs(storage, outdir, ["abc"])
            path, filename = inputs[0]
            self.assertEqual(filename, "cache-lowdef-abc.mp4")
            with open(path, "rb") as fetched:
                self.assertEqual(fetched.read(), b"movie-bytes")
            # The failed attempt on the high def key left no empty file.
            self.assertEqual(os.listdir(outdir), [filename])
        self.assertEqual(storage.reads, ["previews-abc", "lowdef-abc"])

    def test_a_transient_error_does_not_fall_back_to_a_lower_version(self):
        storage = FakeStorage({"lowdef-abc"}, failing={"previews-abc"})
        with tempfile.TemporaryDirectory() as outdir:
            with self.assertRaises(ConnectionError):
                remote_playlist._fetch_inputs(storage, outdir, ["abc"])
            self.assertEqual(os.listdir(outdir), [])
        self.assertEqual(storage.reads, ["previews-abc"])

    def test_a_movie_stored_nowhere_fails_the_fetch(self):
        storage = FakeStorage(set())
        with tempfile.TemporaryDirectory() as outdir:
            with self.assertRaises(FileNotFoundError):
                remote_playlist._fetch_inputs(storage, outdir, ["abc"])
            self.assertEqual(os.listdir(outdir), [])


class FakeMovieStorage:
    """
    A storage that serves the movie of `sources` for each key and keeps a
    copy of each file written to it, by key.
    """

    encryptor = None

    def __init__(self, sources, outdir):
        self.sources = sources
        self.outdir = outdir
        self.written = {}
        self.backend = self

    def read_chunks(self, filename):
        with open(self.sources[filename], "rb") as f:
            yield f.read()

    def write(self, filename, content):
        path = os.path.join(self.outdir, filename)
        with open(path, "wb") as f:
            f.write(content.read())
        self.written[filename] = path


class PlaylistMainTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir)

    def make_config(self, preview_file_ids, **kwargs):
        input_bytes = zlib.compress(json.dumps(preview_file_ids).encode())
        return {
            "version": "1",
            "input": base64.b64encode(input_bytes).decode("ascii"),
            "output_filename": "playlist.mp4",
            "output_key": "playlists-job",
            "width": 320,
            "height": 180,
            "fps": 25,
            "full": "false",
            **kwargs,
        }

    def run_main(self, config, sources):
        """
        Run the job with the given payload and a fake storage that serves
        the given sources. Return the exit code and the storage.
        """
        storage = FakeMovieStorage(sources, self.tmpdir)
        with patch.object(
            remote_playlist, "get_config_from_payload", return_value=config
        ), patch.object(remote_playlist, "get_storage", return_value=storage):
            try:
                remote_playlist.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, storage

    def fixture_sources(self, *preview_file_ids):
        return {
            f"previews-{preview_file_id}": FIXTURE_MOVIE
            for preview_file_id in preview_file_ids
        }

    def test_a_built_playlist_is_uploaded_under_the_output_key(self):
        code, storage = self.run_main(
            self.make_config(["a", "b"]), self.fixture_sources("a", "b")
        )

        self.assertEqual(code, 0)
        self.assertEqual(list(storage.written), ["playlists-job"])
        self.assertEqual(
            movie.get_movie_size(storage.written["playlists-job"]),
            (320, 180),
        )

    def test_a_preview_listed_twice_is_built(self):
        # The concat filter refuses the same input path twice.
        code, storage = self.run_main(
            self.make_config(["a", "a"], full="true"),
            self.fixture_sources("a"),
        )

        self.assertEqual(code, 0)
        self.assertEqual(list(storage.written), ["playlists-job"])

    def test_a_failed_build_exits_1_and_uploads_nothing(self):
        # libx264 refuses an odd width, so the concat filter fails.
        code, storage = self.run_main(
            self.make_config(["a", "b"], full="true", width=321, height=241),
            self.fixture_sources("a", "b"),
        )

        self.assertEqual(code, 1)
        self.assertEqual(storage.written, {})

    def test_a_full_build_skips_the_concat_demuxer(self):
        # The demuxer copies the movie size, only the filter scales it.
        code, storage = self.run_main(
            self.make_config(["a", "b"], full="true", width=160, height=90),
            self.fixture_sources("a", "b"),
        )

        self.assertEqual(code, 0)
        self.assertEqual(
            movie.get_movie_size(storage.written["playlists-job"]),
            (160, 90),
        )

    def test_a_playlist_rejected_by_the_demuxer_is_built_by_the_filter(self):
        # The demuxer refuses movies with different stream layouts.
        audio_first = os.path.join(self.tmpdir, "audio_first.mp4")
        ffmpeg.output(
            ffmpeg.input("anullsrc=r=48000:cl=stereo:d=1", f="lavfi"),
            ffmpeg.input("testsrc=size=320x180:rate=25:duration=1", f="lavfi"),
            audio_first,
            vcodec="libx264",
            pix_fmt="yuv420p",
            acodec="aac",
            shortest=None,
        ).overwrite_output().run(quiet=True)
        sources = self.fixture_sources("a")
        sources["previews-b"] = audio_first

        code, storage = self.run_main(self.make_config(["a", "b"]), sources)

        self.assertEqual(code, 0)
        self.assertIn("playlists-job", storage.written)

    def test_an_unsupported_payload_version_is_refused(self):
        code, storage = self.run_main(
            self.make_config(["a"], version="3"), self.fixture_sources("a")
        )

        self.assertEqual(code, 1)
        self.assertEqual(storage.written, {})


class GetStorageTestCase(unittest.TestCase):
    def test_the_bucket_name_has_the_configured_prefix(self):
        storage = config_payload.get_storage(
            {
                "FS_BACKEND": "s3",
                "FS_BUCKET_PREFIX": "studio-",
                "FS_S3_REGION": "us-east-1",
                "FS_S3_ENDPOINT": "http://127.0.0.1:1",
                "FS_S3_ACCESS_KEY": "access",
                "FS_S3_SECRET_KEY": "secret",
            },
            "movies",
        )

        self.assertEqual(storage.backend.bucket.name, "studio-movies")
