import io
import json
import os
import shutil
import tempfile
from unittest.mock import MagicMock, patch

from tests.base import ApiDBTestCase
from zou.app.models.news import News
from zou.app.models.preview_file import PreviewFile
from zou.app.services import (
    files_service,
    news_service,
    preview_files_service,
    tasks_service,
)
from zou.app.stores import file_store, queue_store


class BasePreviewDispatchTestCase(ApiDBTestCase):
    """
    A task to attach preview files to and a picture to upload, shared by
    the dispatch test cases without running each other's tests.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_task_status_wip()
        self.generate_fixture_task()

        self.task_id = str(self.task.id)
        self.wip_status_id = str(self.task_status_wip.id)
        self.picture_path = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png")
        )

    def tearDown(self):
        super().tearDown()
        self.delete_test_folder()

    def create_preview_file(self, **comment_fields):
        comment = self.post(
            f"/actions/tasks/{self.task_id}/comment/",
            {
                "task_status_id": self.wip_status_id,
                "comment": "c",
                **comment_fields,
            },
        )
        preview_file = self.post(
            f"/actions/tasks/{self.task_id}"
            f"/comments/{comment['id']}/add-preview",
            {},
        )
        return preview_file["id"]


class PictureUploadDispatchTestCase(BasePreviewDispatchTestCase):
    """
    How a picture upload is handed over: to the RQ queue by default, in
    the request thread when asked for.
    """

    def test_upload_queues_the_variants_and_answers_processing(self):
        preview_file_id = self.create_preview_file()
        job_queue = MagicMock()
        with patch.object(
            preview_files_service.config, "ENABLE_JOB_QUEUE", True
        ), patch.object(queue_store, "job_queue", job_queue):
            self.upload_file(
                f"/pictures/preview-files/{preview_file_id}",
                self.picture_path,
            )

        job_queue.enqueue.assert_called_once()
        self.assertEqual(
            job_queue.enqueue.call_args.kwargs["args"][0], preview_file_id
        )
        preview_file = files_service.get_preview_file(preview_file_id)
        # The metadata is read in the request: only the variants wait.
        self.assertEqual(preview_file["status"], "processing")
        self.assertEqual(preview_file["extension"], "png")
        self.assertEqual(preview_file["width"], 180)
        self.assertEqual(preview_file["height"], 101)
        # The size of the stored picture: the job converts the upload first.
        self.assertEqual(preview_file["file_size"], 0)
        self.assertFalse(
            file_store.exists_picture("thumbnails", preview_file_id)
        )

    def test_the_job_stores_the_variants_and_marks_the_preview_ready(self):
        preview_file_id = self.create_preview_file()
        job_queue = MagicMock()
        with patch.object(
            preview_files_service.config, "ENABLE_JOB_QUEUE", True
        ), patch.object(queue_store, "job_queue", job_queue):
            self.upload_file(
                f"/pictures/preview-files/{preview_file_id}",
                self.picture_path,
            )
        args = job_queue.enqueue.call_args.kwargs["args"]
        tmp_path = args[1]
        self.assertTrue(os.path.exists(tmp_path))

        preview_files_service.prepare_and_store_picture(*args)

        preview_file = files_service.get_preview_file(preview_file_id)
        self.assertEqual(preview_file["status"], "ready")
        for prefix in [
            "original",
            "thumbnails",
            "thumbnails-square",
            "previews",
        ]:
            self.assertTrue(file_store.exists_picture(prefix, preview_file_id))
        self.assertEqual(
            preview_file["file_size"],
            os.path.getsize(
                file_store.get_local_picture_path("original", preview_file_id)
            ),
        )
        self.assertFalse(os.path.exists(tmp_path))

    def test_no_job_keeps_the_upload_synchronous(self):
        preview_file_id = self.create_preview_file()
        job_queue = MagicMock()
        with patch.object(
            preview_files_service.config, "ENABLE_JOB_QUEUE", True
        ), patch.object(queue_store, "job_queue", job_queue):
            self.upload_file(
                f"/pictures/preview-files/{preview_file_id}?no_job=true",
                self.picture_path,
            )
        job_queue.enqueue.assert_not_called()
        preview_file = files_service.get_preview_file(preview_file_id)
        self.assertEqual(preview_file["status"], "ready")
        self.assertTrue(
            file_store.exists_picture("thumbnails", preview_file_id)
        )

    def test_without_a_job_queue_the_upload_stays_synchronous(self):
        preview_file_id = self.create_preview_file()
        self.upload_file(
            f"/pictures/preview-files/{preview_file_id}", self.picture_path
        )
        preview_file = files_service.get_preview_file(preview_file_id)
        self.assertEqual(preview_file["status"], "ready")

    def test_an_uploaded_picture_reaches_the_memoized_news(self):
        # The previews mode of the feed loads the news again once the file
        # is in: the news memoized before has no extension yet.
        preview_file_id = self.create_preview_file()
        news_id = str(News.get_by(preview_file_id=preview_file_id).id)
        project_id = str(self.task.project_id)
        news_service.get_news(project_id, news_id)

        self.upload_file(
            f"/pictures/preview-files/{preview_file_id}", self.picture_path
        )

        single_news = news_service.get_news(project_id, news_id)["data"][0]
        self.assertEqual(single_news["preview_file_extension"], "png")

    def test_an_uploaded_picture_names_the_task_of_its_comment(self):
        # Kitsu reloads an updated comment from the comments of its task:
        # without the task, only a side panel showing the comment can.
        preview_file_id = self.create_preview_file()
        updates = self.capture_events("comment:update")

        self.upload_file(
            f"/pictures/preview-files/{preview_file_id}", self.picture_path
        )

        self.assertEqual(
            [update["task_id"] for update in updates], [self.task_id]
        )

    def test_a_picture_upload_names_its_comment_author_and_client_flag(self):
        # A client may read only some comments: from the author and the
        # client flag, Kitsu skips reloading the others. Someone other
        # than the author uploads the picture.
        author_id = str(self.person.id)
        preview_file_id = self.create_preview_file(
            person_id=author_id, for_client=True
        )
        updates = self.capture_events("comment:update")

        self.upload_file(
            f"/pictures/preview-files/{preview_file_id}", self.picture_path
        )

        self.assertEqual(
            [(event["person_id"], event["for_client"]) for event in updates],
            [(author_id, True)],
        )

    def test_a_synchronous_upload_updates_the_task_info_once(self):
        preview_file_id = self.create_preview_file()
        with patch.object(
            tasks_service, "update_preview_file_info"
        ) as update_preview_file_info:
            self.upload_file(
                f"/pictures/preview-files/{preview_file_id}",
                self.picture_path,
            )
        update_preview_file_info.assert_called_once()

    def test_a_jpeg_upload_keeps_its_dimensions(self):
        preview_file_id = self.create_preview_file()
        jpeg_path = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.jpg")
        )
        self.upload_file(
            f"/pictures/preview-files/{preview_file_id}", jpeg_path
        )
        preview_file = files_service.get_preview_file(preview_file_id)
        self.assertEqual(preview_file["extension"], "png")
        self.assertGreater(preview_file["width"], 0)
        self.assertGreater(preview_file["height"], 0)

    def test_a_job_for_a_deleted_preview_gives_up(self):
        preview_file_id = self.create_preview_file()
        job_queue = MagicMock()
        with patch.object(
            preview_files_service.config, "ENABLE_JOB_QUEUE", True
        ), patch.object(queue_store, "job_queue", job_queue):
            self.upload_file(
                f"/pictures/preview-files/{preview_file_id}",
                self.picture_path,
            )
        args = job_queue.enqueue.call_args.kwargs["args"]
        self.delete(f"data/preview-files/{preview_file_id}?force=true")

        # No exception: a preview deleted while its job waited is not a
        # worker crash. update_preview_file waits 1 then 5 seconds for the
        # missing row to show up: the waits are skipped.
        with patch.object(preview_files_service.time, "sleep"):
            preview_files_service.prepare_and_store_picture(*args)

    def test_an_inline_failure_marks_the_preview_broken(self):
        preview_file_id = self.create_preview_file()
        tmp_path = tempfile.mktemp(suffix=".png")
        shutil.copy(self.picture_path, tmp_path)

        with patch.object(
            preview_files_service,
            "save_variants",
            side_effect=RuntimeError("boom"),
        ):
            self.assertRaises(
                RuntimeError,
                preview_files_service.prepare_and_store_picture,
                preview_file_id,
                tmp_path,
            )

        preview_file = files_service.get_preview_file(preview_file_id)
        self.assertEqual(preview_file["status"], "broken")
        self.assertFalse(os.path.exists(tmp_path))


class UnreadablePictureUploadTestCase(BasePreviewDispatchTestCase):
    """
    A file named as a picture that Pillow cannot read, such as an empty
    export or another format under a .png name. Left in place, its preview
    file would show as processing for good.
    """

    def setUp(self):
        super().setUp()
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.unreadable_path = os.path.join(folder, "broken.png")
        with open(self.unreadable_path, "w") as unreadable:
            unreadable.write("<svg xmlns='http://www.w3.org/2000/svg'/>")

    def test_an_unreadable_picture_takes_its_preview_file_away(self):
        preview_file_id = self.create_preview_file()

        response = self.upload_file(
            f"/pictures/preview-files/{preview_file_id}",
            self.unreadable_path,
            code=400,
        )

        self.assertEqual(
            response["message"], "Uploaded file is not a readable picture."
        )
        self.assertIsNone(PreviewFile.get(preview_file_id))

    def test_a_batch_keeps_the_comment_of_an_unreadable_picture(self):
        # Like a movie that cannot be read: the comment goes on without
        # the file, and the next comments of the batch too.
        comments = [
            {"task_status_id": self.wip_status_id, "text": text}
            for text in ["a", "b"]
        ]
        with open(self.unreadable_path, "rb") as unreadable:
            response = self.app.post(
                f"/actions/tasks/{self.task_id}/batch-comment",
                data={
                    "comments": json.dumps(comments),
                    "preview_file-0": (unreadable, "broken.png"),
                },
                headers=self.base_headers,
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            [
                (comment["text"], comment["preview_files"])
                for comment in response.json
            ],
            [("a", []), ("b", [])],
        )
        self.assertEqual(
            files_service.get_preview_files_for_task(self.task_id), []
        )

    def test_a_batch_gives_each_comment_its_own_files(self):
        """
        The names of the files of the comment 10 start like the ones of the
        comment 1, which used to get them.
        """
        comments = [
            {"task_status_id": self.wip_status_id, "text": str(i)}
            for i in range(11)
        ]
        with open(self.picture_path, "rb") as picture:
            content = picture.read()
        data = {"comments": json.dumps(comments)}
        for field, name in (
            ("attachment_file-1", "note-1.png"),
            ("attachment_file-10-0", "note-10.png"),
            ("preview_file-1-0", "shot-1.png"),
            ("preview_file-10-0", "shot-10.png"),
            ("preview_file-10-1", "shot-10b.png"),
        ):
            data[field] = (io.BytesIO(content), name)

        response = self.app.post(
            f"/actions/tasks/{self.task_id}/batch-comment",
            data=data,
            headers=self.base_headers,
        )

        self.assertEqual(response.status_code, 201)
        files = {
            comment["text"]: (
                [file["name"] for file in comment["attachment_files"]],
                [file["original_name"] for file in comment["preview_files"]],
            )
            for comment in response.json
            if comment["attachment_files"] or comment["preview_files"]
        }
        self.assertEqual(
            files,
            {
                "1": (["note-1.png"], ["shot-1"]),
                "10": (["note-10.png"], ["shot-10", "shot-10b"]),
            },
        )


class FrameExtractionDispatchTestCase(BasePreviewDispatchTestCase):
    def test_set_main_preview_with_a_frame_queues_the_extraction(self):
        preview_file_id = self.create_preview_file()
        self.upload_file(
            f"/pictures/preview-files/{preview_file_id}", self.picture_path
        )
        # The endpoint only accepts a frame number for a movie preview;
        # the fixture uploaded above is a picture, so force the extension
        # a real movie upload would have set.
        preview_files_service.update_preview_file(
            preview_file_id, {"extension": "mp4"}
        )
        job_queue = MagicMock()
        with patch.object(
            preview_files_service.config, "ENABLE_JOB_QUEUE", True
        ), patch.object(queue_store, "job_queue", job_queue):
            self.put(
                f"/actions/preview-files/{preview_file_id}/set-main-preview",
                {"frame_number": 12},
            )
        job_queue.enqueue.assert_called_once()
        self.assertEqual(job_queue.enqueue.call_args.kwargs["args"][1], 12)
        # The preview file keeps its status: its variants are still there.
        preview_file = files_service.get_preview_file(preview_file_id)
        self.assertEqual(preview_file["status"], "ready")

    def test_a_failed_extraction_leaves_the_preview_alone(self):
        preview_file_id = self.create_preview_file()
        self.upload_file(
            f"/pictures/preview-files/{preview_file_id}", self.picture_path
        )
        preview_file = files_service.get_preview_file(preview_file_id)
        with patch.object(
            preview_files_service,
            "extract_frame_from_preview_file",
            side_effect=RuntimeError("ffmpeg"),
        ):
            preview_files_service.replace_extracted_frame_for_preview_file(
                preview_file, 12
            )
        self.assertEqual(
            files_service.get_preview_file(preview_file_id)["status"], "ready"
        )
