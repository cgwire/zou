import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from zou.remote import normalize_movie as remote_normalize_movie


class FakeStorage:
    """
    A storage that serves the fixture movie for any key and keeps the
    keys written to it.
    """

    encryptor = None

    def __init__(self):
        self.written = []
        self.backend = self

    def read_chunks(self, filename):
        with open("./tests/fixtures/videos/test_preview_small.mp4", "rb") as f:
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

    def test_the_job_leaves_no_temporary_file(self):
        storage = FakeStorage()
        config = {
            "version": 2,
            "preview_file_id": "abc",
            "fps": 5,
            "width": 320,
            "height": 180,
        }
        with patch.object(
            remote_normalize_movie,
            "get_config_from_payload",
            return_value=config,
        ), patch.object(
            remote_normalize_movie, "get_storage", return_value=storage
        ):
            remote_normalize_movie.main()

        self.assertIn("previews-abc", storage.written)
        self.assertIn("lowdef-abc", storage.written)
        self.assertIn("tiles-abc", storage.written)
        self.assertEqual(os.listdir(self.tmpdir), [])
