import io
import os
import unittest
from contextlib import contextmanager
from unittest import mock
from unittest.mock import Mock

import pytest
from flask_fs.errors import FileNotFound

from zou.app import app
from zou.app.services import stored_files_service
from zou.app.stores import file_store
from zou.app.utils import fs


class FileStoreTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        app.app_context().push()
        self.preview_path = app.config["PREVIEW_FOLDER"]
        self.store = file_store
        self.store.clear()

    def tearDown(self):
        super().tearDown()
        self.store.clear()

    def get_fixture_file_path(self, relative_path):
        current_path = os.getcwd()
        file_path_fixture = os.path.join(
            current_path, "tests", "fixtures", relative_path
        )
        return file_path_fixture

    def test_path(self):
        file_name = "thumbnails-63e453f1-9655-49ad-acba-ff7f27c49e9d"
        self.assertEqual(
            file_store.path(file_store.pictures, file_name),
            os.path.join(
                self.preview_path,
                "pictures/thumbnails/63e/453/"
                "63e453f1-9655-49ad-acba-ff7f27c49e9d",
            ),
        )

    def test_path_dbbackup(self):
        file_name = "dbbackup-zou-db-backup-2026-02-24T09:42:21.sql.gz"
        result = file_store.path(file_store.files, file_name)
        self.assertTrue(
            result.endswith(
                os.path.join(
                    "files",
                    "dbbackup",
                    "zou-db-backup-2026-02-24T09:42:21.sql.gz",
                )
            )
        )
        self.assertNotIn("/-db/", result)

    def test_add_and_open_picture(self):
        file_path_fixture = self.get_fixture_file_path("thumbnails/th01.png")
        file_store.add_picture(
            "thumbnails",
            "63e453f1-9655-49ad-acba-ff7f27c49e9d",
            file_path_fixture,
        )
        file_name = "thumbnails-63e453f1-9655-49ad-acba-ff7f27c49e9d"
        result_path = file_store.path(file_store.pictures, file_name)
        self.assertTrue(os.path.exists(result_path))

    def test_a_local_write_copies_the_content_in_chunks(self):
        class Movie(io.BytesIO):
            def read(self, size=-1):
                assert size > 0, "the whole file is read in memory"
                return super().read(size)

        key = "previews-63e453f1-9655-49ad-acba-ff7f27c49e9d"
        written = file_store.movies.write(key, Movie(b"frames"))
        self.assertEqual(written, 6)
        self.assertEqual(file_store.movies.read(key), b"frames")

    def test_a_failed_local_write_keeps_the_previous_file(self):
        key = "thumbnails-63e453f1-9655-49ad-acba-ff7f27c49e9d"
        file_store.pictures.write(key, b"good")

        class Broken:
            def read(self, *_):
                raise OSError("disk full")

        with self.assertRaises(OSError):
            file_store.pictures.write(key, Broken())
        file_path = file_store.path(file_store.pictures, key)
        with open(file_path, "rb") as f:
            self.assertEqual(f.read(), b"good")
        self.assertEqual(os.listdir(os.path.dirname(file_path)), [key[11:]])
        self.assertEqual(
            os.stat(file_path).st_mode & 0o777, file_store._FILE_MODE
        )


class ReadGeneratorTestCase(unittest.TestCase):
    """
    flask_fs turns every backend error into FileNotFound because its
    existence check swallows them. The read generator has to keep a
    missing object and a transient failure apart: only the former is
    worth skipping the download retry for.
    """

    def make_bucket(self, error):
        bucket = Mock()
        bucket.backend.encryptor = None
        bucket.backend.read_chunks.side_effect = error
        return bucket

    def test_missing_object_is_a_file_not_found(self):
        error = Exception("Object GET failed")
        error.http_status = 404
        with pytest.raises(FileNotFound):
            file_store.make_read_generator(self.make_bucket(error), "key")

    def test_transient_failure_is_left_alone(self):
        error = Exception("Service Unavailable")
        error.http_status = 503
        with pytest.raises(Exception, match="Service Unavailable"):
            file_store.make_read_generator(self.make_bucket(error), "key")

    def test_missing_local_file_is_a_file_not_found(self):
        app.app_context().push()
        with pytest.raises(FileNotFound):
            list(file_store.open_picture("thumbnails", "does-not-exist"))


class SwiftPooledReadTestCase(unittest.TestCase):
    """
    Against flask_fs's real SwiftBackend: a Mock backend grows whatever
    attribute it is asked for, which is how a read through a `conn`
    attribute the pinned flask-fs2 no longer has reached production.
    The pool holds one connection, so a slot that is not handed back
    fails the next read.
    """

    def setUp(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        import swiftclient
        from flask_fs.backends.swift import SwiftBackend

        self.calls = []
        self.missing = False
        test = self

        class FakeConnection:
            def __init__(self, **kwargs):
                pass

            def get_object(self, container, key, **kwargs):
                test.calls.append((container, key, kwargs))
                if test.missing:
                    raise swiftclient.ClientException(
                        "not found", http_status=404
                    )
                return (
                    {
                        "content-length": "4",
                        "content-range": "bytes 10-13/100",
                    },
                    iter([b"ab", b"cd"]),
                )

            def close(self):
                pass

        self.enterContext(patch("swiftclient.Connection", FakeConnection))
        backend = SwiftBackend(
            "movies",
            SimpleNamespace(
                user="user",
                key="key",
                authurl="url",
                pool_size=1,
                pool_timeout=0.1,
            ),
        )
        self.enterContext(
            patch.object(
                file_store, "movies", SimpleNamespace(backend=backend)
            )
        )
        self.enterContext(
            patch.object(file_store.config, "FS_BACKEND", "swift")
        )

    def test_range_read_goes_through_the_pool(self):
        length, content_range, generator = file_store.read_movie_range(
            "lowdef", "1", "bytes=10-13"
        )
        self.assertEqual(b"".join(generator), b"abcd")
        self.assertEqual((length, content_range), (4, "bytes 10-13/100"))
        self.assertEqual(self.calls[0][2]["headers"], {"Range": "bytes=10-13"})
        # The slot came back: the cache fill reads through the same pool.
        self.assertEqual(
            b"".join(file_store.open_movie("lowdef", "1")), b"abcd"
        )

    def test_missing_movie_hands_the_slot_back(self):
        self.missing = True
        with pytest.raises(FileNotFound):
            file_store.read_movie_range("lowdef", "1", "bytes=0-1")
        self.missing = False
        _, _, generator = file_store.read_movie_range(
            "lowdef", "1", "bytes=10-13"
        )
        self.assertEqual(b"".join(generator), b"abcd")


class ReadMovieRangeTestCase(unittest.TestCase):
    def test_s3_range_is_forwarded_and_the_body_closed(self):
        from unittest.mock import patch

        body = Mock()
        body.iter_chunks.return_value = iter([b"ab", b"cd"])
        s3_object = Mock()
        s3_object.get.return_value = {
            "Body": body,
            "ContentLength": 4,
            "ContentRange": "bytes 10-13/100",
        }
        movies = Mock()
        movies.backend.encryptor = None
        movies.backend.bucket.Object.return_value = s3_object

        with (
            patch.object(file_store, "movies", movies),
            patch.object(file_store.config, "FS_BACKEND", "s3"),
        ):
            self.assertTrue(file_store.can_stream_movie_ranges())
            length, content_range, generator = file_store.read_movie_range(
                "lowdef", "1", "bytes=10-13"
            )
            self.assertEqual(b"".join(generator), b"abcd")

        movies.backend.bucket.Object.assert_called_once_with("lowdef-1")
        s3_object.get.assert_called_once_with(Range="bytes=10-13")
        self.assertEqual((length, content_range), (4, "bytes 10-13/100"))
        body.close.assert_called_once()

    def test_missing_object_is_file_not_found(self):
        from unittest.mock import patch

        class ClientError(Exception):
            response = {"Error": {"Code": "NoSuchKey"}}

        movies = Mock()
        movies.backend.bucket.Object.return_value.get.side_effect = (
            ClientError()
        )
        with (
            patch.object(file_store, "movies", movies),
            patch.object(file_store.config, "FS_BACKEND", "s3"),
        ):
            with pytest.raises(FileNotFound):
                file_store.read_movie_range("lowdef", "1", "bytes=0-1")

    def test_refused_range_is_a_416(self):
        from unittest.mock import patch

        from werkzeug.exceptions import RequestedRangeNotSatisfiable

        class ClientError(Exception):
            response = {"Error": {"Code": "InvalidRange"}}

        movies = Mock()
        movies.backend.bucket.Object.return_value.get.side_effect = (
            ClientError()
        )
        with (
            patch.object(file_store, "movies", movies),
            patch.object(file_store.config, "FS_BACKEND", "s3"),
        ):
            with pytest.raises(RequestedRangeNotSatisfiable):
                file_store.read_movie_range("lowdef", "1", "bytes=999-")


class ExistsConfirmedTestCase(unittest.TestCase):
    """
    Both the S3 and the Swift flask_fs backends answer False to any
    backend error, a transient one included: exists_confirmed must tell
    a confirmed absence (404) apart from a failure it has to raise
    instead of reporting as missing.
    """

    def test_local_checks_existence_directly(self):
        from unittest.mock import patch

        pictures = Mock()
        pictures.exists.return_value = True
        with (
            patch.object(file_store, "pictures", pictures),
            patch.object(file_store.config, "FS_BACKEND", "local"),
        ):
            self.assertTrue(
                file_store.exists_confirmed("pictures", "tiles", "1")
            )
        pictures.exists.assert_called_once_with("tiles-1")

    def test_s3_confirmed_missing_is_false(self):
        from unittest.mock import patch

        class ClientError(Exception):
            response = {"ResponseMetadata": {"HTTPStatusCode": 404}}

        movies = Mock()
        movies.backend.bucket.Object.return_value.load.side_effect = (
            ClientError()
        )
        with (
            patch.object(file_store, "movies", movies),
            patch.object(file_store.config, "FS_BACKEND", "s3"),
        ):
            self.assertFalse(
                file_store.exists_confirmed("movies", "lowdef", "1")
            )

    def test_s3_transient_failure_raises(self):
        from unittest.mock import patch

        class ClientError(Exception):
            response = {"ResponseMetadata": {"HTTPStatusCode": 503}}

        movies = Mock()
        movies.backend.bucket.Object.return_value.load.side_effect = (
            ClientError()
        )
        with (
            patch.object(file_store, "movies", movies),
            patch.object(file_store.config, "FS_BACKEND", "s3"),
        ):
            with pytest.raises(ClientError):
                file_store.exists_confirmed("movies", "lowdef", "1")

    def test_swift_confirmed_missing_is_false(self):
        from contextlib import contextmanager
        from unittest.mock import patch

        class SwiftClientException(Exception):
            def __init__(self, http_status):
                super().__init__(f"status {http_status}")
                self.http_status = http_status

        conn = Mock()
        conn.head_object.side_effect = SwiftClientException(404)

        @contextmanager
        def borrow():
            yield conn

        pictures = Mock()
        pictures.backend._borrow = borrow
        pictures.backend.name = "pictures"
        with (
            patch.object(file_store, "pictures", pictures),
            patch.object(file_store.config, "FS_BACKEND", "swift"),
        ):
            self.assertFalse(
                file_store.exists_confirmed("pictures", "tiles", "1")
            )

    def test_swift_transient_failure_raises(self):
        from contextlib import contextmanager
        from unittest.mock import patch

        class SwiftClientException(Exception):
            def __init__(self, http_status):
                super().__init__(f"status {http_status}")
                self.http_status = http_status

        conn = Mock()
        conn.head_object.side_effect = SwiftClientException(503)

        @contextmanager
        def borrow():
            yield conn

        pictures = Mock()
        pictures.backend._borrow = borrow
        pictures.backend.name = "pictures"
        with (
            patch.object(file_store, "pictures", pictures),
            patch.object(file_store.config, "FS_BACKEND", "swift"),
        ):
            with pytest.raises(SwiftClientException):
                file_store.exists_confirmed("pictures", "tiles", "1")


class SharedSwiftAuthTestCase(unittest.TestCase):
    """
    Against a real SwiftBackend and swiftclient.Connection, the Keystone
    call itself stubbed out, and the Redis store the jobs share.
    """

    CATALOG_URL = "https://swift/v1/AUTH_x"

    def setUp(self):
        from unittest.mock import patch

        from zou.app.stores import swift_auth_store

        self.auth_calls = 0
        self.auth_failures = []
        test = self

        def get_auth(*args, **kwargs):
            test.auth_calls += 1
            if test.auth_failures:
                raise test.auth_failures.pop(0)
            # As swiftclient.client.get_auth: a storage URL set in the
            # options wins over the one of the Keystone catalog.
            url = kwargs["os_options"].get("object_storage_url")
            return url or test.CATALOG_URL, f"token-{test.auth_calls}"

        patcher = patch("swiftclient.client.get_auth", get_auth)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(file_store.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)
        self.store = swift_auth_store
        self.backend = self.make_backend()

    def make_backend(self, **options):
        from types import SimpleNamespace

        from flask_fs.backends.swift import SwiftBackend

        backend = SwiftBackend(
            "pictures",
            SimpleNamespace(
                user="user",
                key="key",
                authurl="https://keystone/v3",
                tenant_name="tenant",
                pool_size=1,
                **options,
            ),
        )
        self.cache_key = self.store.make_key(
            backend._authurl, backend._user, backend._os_options
        )
        self.store.swift_auth_store.delete(self.cache_key)
        self.addCleanup(self.store.swift_auth_store.delete, self.cache_key)
        file_store._setup_swift_auth(backend)
        return backend

    @staticmethod
    def auth_failure():
        import swiftclient

        return swiftclient.ClientException(
            "Authorization Failure. Authorization failed: "
            "Gateway Timeout (HTTP 504)"
        )

    def test_token_is_shared_between_connections(self):
        first = self.backend._new_connection()
        self.assertEqual(first.get_auth()[1], "token-1")
        # A connection opened by another job reuses it: no Keystone call.
        second = self.backend._new_connection()
        self.assertEqual(
            (second.url, second.token), (self.CATALOG_URL, "token-1")
        )
        self.assertEqual(self.auth_calls, 1)

    def test_new_token_replaces_the_shared_one(self):
        self.store.add(self.cache_key, self.CATALOG_URL, "stale", 60)
        conn = self.backend._new_connection()
        self.assertEqual(conn.token, "stale")
        # What swiftclient does on a 401: authenticate again.
        conn.get_auth()
        self.assertEqual(
            self.store.get(self.cache_key), (self.CATALOG_URL, "token-1")
        )

    def test_new_token_comes_with_the_catalog_storage_url(self):
        # The shared URL is pinned on the connection: authenticating
        # again must not publish it once more, or it would outlive an
        # endpoint change.
        self.store.add(self.cache_key, "https://old/v1/AUTH_x", "stale", 60)
        conn = self.backend._new_connection()
        self.assertEqual(conn.get_auth(), (self.CATALOG_URL, "token-1"))
        self.assertEqual(
            self.store.get(self.cache_key), (self.CATALOG_URL, "token-1")
        )

    def test_configured_storage_url_is_kept(self):
        backend = self.make_backend(
            os_options={"object_storage_url": "https://fixed/v1/AUTH_x"}
        )
        self.store.add(self.cache_key, "https://old/v1/AUTH_x", "stale", 60)
        conn = backend._new_connection()
        self.assertEqual(conn.get_auth()[0], "https://fixed/v1/AUTH_x")

    def test_auth_is_retried_on_keystone_failure(self):
        self.auth_failures = [self.auth_failure()]
        conn = self.backend._new_connection()
        self.assertEqual(conn.get_auth(), (self.CATALOG_URL, "token-2"))
        self.sleep.assert_called_once_with(file_store.AUTH_RETRY_DELAYS[0])
        self.assertEqual(
            self.store.get(self.cache_key), (self.CATALOG_URL, "token-2")
        )

    def test_auth_gives_up_after_the_last_attempt(self):
        self.auth_failures = [
            self.auth_failure()
            for _ in range(len(file_store.AUTH_RETRY_DELAYS) + 1)
        ]
        conn = self.backend._new_connection()
        with pytest.raises(Exception, match="Authorization Failure"):
            conn.get_auth()
        self.assertEqual(
            self.auth_calls, len(file_store.AUTH_RETRY_DELAYS) + 1
        )

    def test_other_auth_errors_are_not_retried(self):
        import swiftclient

        self.auth_failures = [
            swiftclient.ClientException(
                "Unauthorized. Check username, password and tenant name/id."
            )
        ]
        conn = self.backend._new_connection()
        with pytest.raises(swiftclient.ClientException):
            conn.get_auth()
        self.assertEqual(self.auth_calls, 1)
        self.sleep.assert_not_called()

    def test_auth_is_not_retried_in_a_request(self):
        # An API request fails fast instead of holding its worker for
        # several Keystone timeouts.
        self.auth_failures = [self.auth_failure()]
        conn = self.backend._new_connection()
        with app.test_request_context():
            with pytest.raises(Exception, match="Authorization Failure"):
                conn.get_auth()
        self.assertEqual(self.auth_calls, 1)
        self.sleep.assert_not_called()

    def test_storage_operations_go_through_the_retry(self):
        # A read, like an upload or an exists(), authenticates through
        # the connection of the pool: no wrapper needed around them.
        from unittest.mock import patch

        self.auth_failures = [self.auth_failure()]
        with patch(
            "swiftclient.client.get_object",
            return_value=({}, b"data"),
        ):
            self.assertEqual(self.backend.read("thumbnails-1"), b"data")
        self.assertEqual(self.auth_calls, 2)

    def test_no_token_shared_when_ttl_is_zero(self):
        from unittest.mock import patch

        with patch.object(file_store.config, "FS_SWIFT_TOKEN_CACHE_TTL", 0):
            backend = self.make_backend()
            self.store.add(self.cache_key, "https://old", "stale", 60)
            conn = backend._new_connection()
            self.assertIsNone(conn.token)
            self.auth_failures = [self.auth_failure()]
            # The retry does not depend on the sharing.
            self.assertEqual(conn.get_auth()[1], "token-2")
        self.assertEqual(
            self.store.get(self.cache_key), ("https://old", "stale")
        )

    def test_redis_failure_falls_back_to_keystone(self):
        from unittest.mock import patch

        import redis

        with patch.object(
            self.store.swift_auth_store,
            "get",
            side_effect=redis.ConnectionError(),
        ):
            conn = self.backend._new_connection()
        self.assertIsNone(conn.token)


class FileStoreConfirmedFileNotFoundTestCase(unittest.TestCase):
    def test_backend_404_is_confirmed(self):
        class SwiftClientException(Exception):
            http_status = 404

        bucket = mock.MagicMock()
        bucket.backend.read_chunks.side_effect = SwiftClientException("404")
        with pytest.raises(fs.ConfirmedFileNotFound):
            file_store._read_chunks(bucket, "tiles-some-id")

    def test_local_file_vanishing_on_read_is_confirmed(self):
        def read_stream():
            raise FileNotFoundError("gone")
            yield b""

        with pytest.raises(fs.ConfirmedFileNotFound):
            list(file_store._measured_read(read_stream(), "tiles-some-id"))


class SwiftError(Exception):
    def __init__(self, http_status):
        super().__init__(f"status {http_status}")
        self.http_status = http_status


class RemoveFilesTestCase(unittest.TestCase):
    """
    On S3 and Swift, Storage.delete also removes the keys that start with
    the given key: the removal must delete the exact key. The registry is
    unreachable here, so the removal runs without it.
    """

    def setUp(self):
        super().setUp()
        self.deleted = []
        self.errors = {}
        self.patch(
            stored_files_service, "_session", side_effect=RuntimeError("db")
        )

    def delete_object(self, key):
        if key in self.errors:
            raise self.errors[key]
        self.deleted.append(key)

    def patch(self, *args, **kwargs):
        patcher = mock.patch.object(*args, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def use_swift(self):
        conn = Mock()
        conn.delete_object.side_effect = lambda container, key: (
            self.delete_object(key)
        )

        @contextmanager
        def borrow():
            yield conn

        pictures = Mock()
        pictures.backend._borrow = borrow
        pictures.backend.name = "pictures"
        self.patch(file_store, "pictures", pictures)
        self.patch(file_store.config, "FS_BACKEND", "swift")

    def test_swift_removal_deletes_the_exact_key(self):
        self.use_swift()
        file_store.remove_picture("thumbnails", "1", force=True)
        self.assertEqual(self.deleted, ["thumbnails-1"])

    def test_s3_removal_deletes_the_exact_key(self):
        movies = Mock()
        movies.backend.bucket.Object.side_effect = lambda key: Mock(
            delete=lambda: self.delete_object(key)
        )
        self.patch(file_store, "movies", movies)
        self.patch(file_store.config, "FS_BACKEND", "s3")
        file_store.remove_movie("lowdef", "1", force=True)
        self.assertEqual(self.deleted, ["lowdef-1"])

    def test_every_object_is_tried_and_the_first_failure_raised(self):
        """
        A missing object counts as removed. A failure does not stop the
        removal of the next objects.
        """
        self.errors = {
            "thumbnails-1": SwiftError(404),
            "thumbnails-2": SwiftError(503),
        }
        files = [("pictures", "thumbnails", i) for i in ("1", "2", "3")]
        self.use_swift()
        with pytest.raises(SwiftError) as error:
            file_store.remove_files(files, force=True)
        self.assertEqual(error.value.http_status, 503)
        self.assertEqual(self.deleted, ["thumbnails-3"])

    def test_files_stay_until_remove_files_or_force(self):
        self.use_swift()
        self.patch(file_store.config, "REMOVE_FILES", False)
        file_store.remove_picture("thumbnails", "1")
        self.assertEqual(self.deleted, [])
