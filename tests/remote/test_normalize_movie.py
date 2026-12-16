import os
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import ffmpeg

from zou.remote import normalize_movie as remote_normalize_movie

FIXTURE_MOVIE = "./tests/fixtures/videos/test_preview_small.mp4"


class FakeStorage:
    """
    A storage that serves the source movie for any key and keeps the
    keys written to it.
    """

    encryptor = None

    def __init__(self, source=FIXTURE_MOVIE):
        self.source = source
        self.written = []
        self.backend = self

    def read_chunks(self, filename):
        with open(self.source, "rb") as f:
            yield f.read()

    def write(self, filename, content):
        self.written.append(filename)


class NormalizeMovieTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir)
        tempdir = patch.object(tempfile, "tempdir", self.tmpdir)
        tempdir.start()
        self.addCleanup(tempdir.stop)

    def run_main(self, config, source=FIXTURE_MOVIE):
        """
        Run the job with the given payload and one fake storage per bucket.
        Return the exit code and the storages by bucket.
        """
        storages = {
            "movies": FakeStorage(source),
            "pictures": FakeStorage(source),
        }
        with patch.object(
            remote_normalize_movie,
            "get_config_from_payload",
            return_value=config,
        ), patch.object(
            remote_normalize_movie,
            "get_storage",
            side_effect=lambda config, bucket: storages[bucket],
        ):
            try:
                remote_normalize_movie.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, storages

    def make_config(self, version=2, **kwargs):
        return {
            "version": version,
            "preview_file_id": "abc",
            "fps": 5,
            "width": 320,
            "height": 180,
            **kwargs,
        }

    def test_the_job_leaves_no_temporary_file(self):
        code, storages = self.run_main(self.make_config())

        self.assertEqual(code, 0)
        self.assertIn("previews-abc", storages["movies"].written)
        self.assertIn("lowdef-abc", storages["movies"].written)
        self.assertIn("tiles-abc", storages["pictures"].written)
        self.assertEqual(os.listdir(self.tmpdir), [])

    def test_a_failed_normalization_exits_1_and_uploads_nothing(self):
        # A movie without soundtrack, on which ffmpeg cannot add one.
        source = os.path.join(self.tmpdir, "no_audio.mp4")
        ffmpeg.input(
            "testsrc=size=320x180:rate=25:duration=1", f="lavfi"
        ).output(
            source, vcodec="libx264", pix_fmt="yuv420p", an=None
        ).overwrite_output().run(
            quiet=True
        )
        popen = subprocess.Popen

        def failing_soundtrack_run(args, **kwargs):
            if "anullsrc" not in args:
                return popen(args, **kwargs)
            return SimpleNamespace(
                returncode=1, communicate=lambda timeout: (b"", b"failure")
            )

        with patch.object(
            subprocess, "Popen", side_effect=failing_soundtrack_run
        ):
            code, storages = self.run_main(self.make_config(), source)

        self.assertEqual(code, 1)
        self.assertEqual(storages["movies"].written, [])
        self.assertEqual(storages["pictures"].written, [])

    def test_skip_high_def_uploads_the_low_def_movie_only(self):
        code, storages = self.run_main(
            self.make_config(version=1, skip_high_def=True)
        )

        self.assertEqual(code, 0)
        self.assertEqual(storages["movies"].written, ["lowdef-abc"])

    def test_skip_normalization_uploads_the_pictures_only(self):
        code, storages = self.run_main(
            self.make_config(skip_normalization=True)
        )

        self.assertEqual(code, 0)
        self.assertEqual(storages["movies"].written, [])
        self.assertIn("thumbnails-abc", storages["pictures"].written)
        self.assertIn("tiles-abc", storages["pictures"].written)
