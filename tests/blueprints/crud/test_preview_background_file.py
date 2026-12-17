import os
import shutil
import tempfile
from unittest import mock

import cv2
import numpy

from tests.base import ApiDBTestCase
from zou.app.services import files_service
from zou.app.stores import file_store
from zou.app.utils import fields


class PreviewBackgroundFileTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_preview_background_file("test")
        self.generate_fixture_preview_background_file("test1")
        self.project = self.generate_fixture_project()

    def test_get_preview_background_files(self):
        preview_background_files = self.get("data/preview-background-files")
        self.assertEqual(len(preview_background_files), 2)

    def test_get_preview_background_file(self):
        preview_background_file = self.get_first(
            "data/preview-background-files"
        )
        preview_background_file_again = self.get(
            f"data/preview-background-files/{preview_background_file['id']}"
        )
        self.assertEqual(
            preview_background_file, preview_background_file_again
        )
        self.get_404(f"data/preview-background-files/{fields.gen_uuid()}")

    def test_create_preview_background_file(self):
        data = {
            "name": "test4",
        }
        self.preview_background_file = self.post(
            "data/preview-background-files", data
        )
        self.assertIsNotNone(self.preview_background_file["id"])

        preview_background_files = self.get("data/preview-background-files")
        self.assertEqual(len(preview_background_files), 3)

    def test_update_preview_background_file(self):
        preview_background_file = self.get_first(
            "data/preview-background-files"
        )
        data = {"name": "test4"}
        self.put(
            f"data/preview-background-files/{preview_background_file['id']}",
            data,
        )
        preview_background_file_again = self.get(
            f"data/preview-background-files/{preview_background_file['id']}"
        )
        self.assertEqual(
            data["name"],
            preview_background_file_again["name"],
        )
        self.put_404(
            f"data/preview-background-files/{fields.gen_uuid()}", data
        )

    def test_delete_preview_background_file(self):
        preview_background_files = self.get("data/preview-background-files")
        self.assertEqual(len(preview_background_files), 2)
        preview_background_file = preview_background_files[0]
        self.delete(
            f"data/preview-background-files/{preview_background_file['id']}"
        )
        preview_background_files = self.get("data/preview-background-files")
        self.assertEqual(len(preview_background_files), 1)
        self.delete_404(f"data/preview-background-files/{fields.gen_uuid()}")

    def test_the_default_background_is_one_of_the_project(self):
        path = f"data/projects/{self.project.id}"
        background_id = str(self.preview_background_file.id)
        self.put(
            path, {"default_preview_background_file_id": background_id}, 400
        )
        self.put(
            path,
            {
                "preview_background_files": [background_id],
                "default_preview_background_file_id": background_id,
            },
        )
        self.assertEqual(
            self.get(path)["default_preview_background_file_id"],
            background_id,
        )

    def create_default_background(self):
        self.current_default = self.generate_fixture_preview_background_file(
            "current default", is_default=True
        )
        return self.post(
            "data/preview-background-files",
            {"name": "new default", "is_default": True},
        )

    def upload_background(self, background, file_name, code=201):
        return self.upload_file(
            f"/pictures/preview-background-files/{background['id']}",
            self.get_fixture_file_path(os.path.join("thumbnails", file_name)),
            code,
        )

    def is_current_default(self):
        return self.get(
            f"data/preview-background-files/{self.current_default.id}"
        )["is_default"]

    def is_default(self, background):
        return self.get(f"data/preview-background-files/{background['id']}")[
            "is_default"
        ]

    def get_defaults(self):
        return {
            preview_background_file["name"]: preview_background_file[
                "is_default"
            ]
            for preview_background_file in self.get(
                "data/preview-background-files"
            )
        }

    def create_default_background_with_its_file(self):
        self.current_default = self.generate_fixture_preview_background_file(
            "current default", is_default=True
        )
        background = self.current_default.serialize()
        self.upload_background(background, "sample.hdr")
        return background

    def get_temporary_path(self, file_name):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        return os.path.join(folder, file_name)

    def upload_unreadable_hdr(self, background, code):
        file_path = self.get_temporary_path("unreadable.hdr")
        with open(file_path, "w") as file:
            file.write("not an HDR file")
        return self.upload_file(
            f"/pictures/preview-background-files/{background['id']}",
            file_path,
            code,
        )

    def assert_background_keeps_its_file(self, background):
        self.assertEqual(
            self.get(f"data/preview-background-files/{background['id']}")[
                "extension"
            ],
            "hdr",
        )
        sample_path = self.get_fixture_file_path(
            os.path.join("thumbnails", "sample.hdr")
        )
        with open(sample_path, "rb") as sample:
            self.assertEqual(
                self.download_file(
                    f"/pictures/preview-background-files/{background['id']}.hdr",
                    self.get_temporary_path("kept.hdr"),
                ),
                sample.read(),
            )
        self.download_file(
            "/pictures/thumbnails/preview-background-files/"
            f"{background['id']}.png",
            self.get_temporary_path("kept.png"),
        )

    def test_a_new_default_background_takes_the_flag_with_its_file(self):
        background = self.create_default_background()
        self.assertTrue(self.is_current_default())

        self.upload_background(background, "sample.hdr")

        self.assertEqual(
            {
                preview_background_file["name"]: preview_background_file[
                    "is_default"
                ]
                for preview_background_file in self.get(
                    "data/preview-background-files"
                )
            },
            {
                "test": False,
                "test1": False,
                "current default": False,
                "new default": True,
            },
        )

    def test_the_file_of_another_background_leaves_the_default(self):
        self.current_default = self.generate_fixture_preview_background_file(
            "current default", is_default=True
        )
        background = self.post(
            "data/preview-background-files", {"name": "other"}
        )

        self.upload_background(background, "sample.hdr")

        self.assertTrue(self.is_current_default())

    def test_a_refused_file_keeps_a_background_that_has_a_file(self):
        background = self.post(
            "data/preview-background-files", {"name": "with a file"}
        )
        self.upload_background(background, "sample.hdr")

        self.upload_background(background, "th01.png", 400)

        path = f"data/preview-background-files/{background['id']}"
        self.assertEqual(self.get(path)["extension"], "hdr")

    # The upload route deletes the new background whose file it refuses.
    def test_a_refused_file_leaves_the_current_default_background(self):
        background = self.create_default_background()

        self.upload_background(background, "th01.png", 400)

        self.get_404(f"data/preview-background-files/{background['id']}")
        self.assertTrue(self.is_current_default())

    def test_an_unreadable_file_deletes_a_new_background(self):
        background = self.create_default_background()

        self.upload_unreadable_hdr(background, 400)

        self.get_404(f"data/preview-background-files/{background['id']}")
        self.assertTrue(self.is_current_default())

    # A default without its file leaves the player nothing to show.
    def test_a_background_takes_the_default_flag_with_its_file(self):
        self.create_default_background_with_its_file()
        background = self.post(
            "data/preview-background-files", {"name": "other"}
        )

        self.put(
            f"data/preview-background-files/{background['id']}",
            {"is_default": True},
        )

        self.assertTrue(self.is_current_default())
        self.upload_background(background, "sample.hdr")
        self.assertEqual(
            self.get_defaults(),
            {
                "test": False,
                "test1": False,
                "current default": False,
                "other": True,
            },
        )

    def test_a_background_that_has_its_file_takes_the_default_flag(self):
        self.create_default_background_with_its_file()
        waiting_default = self.post(
            "data/preview-background-files",
            {"name": "new default", "is_default": True},
        )
        background = self.post(
            "data/preview-background-files", {"name": "other"}
        )
        self.upload_background(background, "sample.hdr")

        self.put(
            f"data/preview-background-files/{background['id']}",
            {"is_default": True},
        )

        self.assertFalse(self.is_current_default())
        self.assertFalse(self.is_default(waiting_default))
        self.assertTrue(self.is_default(background))

    # Kitsu sends is_default with every save of its form.
    def test_a_save_of_the_default_leaves_a_new_default_its_flag(self):
        current_default = self.create_default_background_with_its_file()
        background = self.post(
            "data/preview-background-files",
            {"name": "new default", "is_default": True},
        )

        self.put(
            f"data/preview-background-files/{current_default['id']}",
            {"name": "renamed", "is_default": True},
        )

        self.assertTrue(self.is_default(background))
        self.upload_background(background, "sample.hdr")
        self.assertFalse(self.is_current_default())
        self.assertTrue(self.is_default(background))

    def test_a_rename_of_the_default_leaves_a_new_default_its_flag(self):
        current_default = self.create_default_background_with_its_file()
        background = self.post(
            "data/preview-background-files",
            {"name": "new default", "is_default": True},
        )

        self.put(
            f"data/preview-background-files/{current_default['id']}",
            {"name": "renamed"},
        )

        self.assertTrue(self.is_current_default())
        self.assertTrue(self.is_default(background))

    def test_a_new_file_of_the_default_leaves_a_new_default_its_flag(self):
        current_default = self.create_default_background_with_its_file()
        background = self.post(
            "data/preview-background-files",
            {"name": "new default", "is_default": True},
        )

        self.upload_background(current_default, "sample.hdr")

        self.assertTrue(self.is_default(background))
        self.upload_background(background, "sample.hdr")
        self.assertFalse(self.is_current_default())
        self.assertTrue(self.is_default(background))

    def test_a_first_file_takes_the_flag_from_a_waiting_default(self):
        self.create_default_background_with_its_file()
        waiting_default = self.post(
            "data/preview-background-files",
            {"name": "waiting default", "is_default": True},
        )
        background = self.post(
            "data/preview-background-files",
            {"name": "new default", "is_default": True},
        )

        self.upload_background(background, "sample.hdr")

        self.assertFalse(self.is_current_default())
        self.assertFalse(self.is_default(waiting_default))
        self.assertTrue(self.is_default(background))

    def create_second_default_background(self):
        background = self.generate_fixture_preview_background_file(
            "second default", is_default=True
        )
        background.update({"extension": "hdr"})
        return background.serialize()

    # Two defaults that both have their file, as left by a reset that failed
    # after the save: a save of the default takes the flag from the other one.
    def test_a_save_of_the_default_leaves_no_other_default(self):
        current_default = self.create_default_background_with_its_file()
        background = self.create_second_default_background()

        self.put(
            f"data/preview-background-files/{current_default['id']}",
            {"is_default": True},
        )

        self.assertTrue(self.is_current_default())
        self.assertFalse(self.is_default(background))

    def test_a_new_file_of_the_default_leaves_no_other_default(self):
        current_default = self.create_default_background_with_its_file()
        background = self.create_second_default_background()

        self.upload_background(current_default, "sample.hdr")

        self.assertTrue(self.is_current_default())
        self.assertFalse(self.is_default(background))

    def test_an_unreadable_file_keeps_a_background_that_has_its_file(self):
        background = self.create_default_background_with_its_file()

        self.upload_unreadable_hdr(background, 400)

        self.assert_background_keeps_its_file(background)
        self.assertTrue(self.is_current_default())

    def upload_while_the_storage_refuses(self, background, refused_prefix):
        file_path = self.get_temporary_path("other.hdr")
        cv2.imwrite(file_path, numpy.ones((8, 8, 3), dtype=numpy.float32))
        add_picture = file_store.add_picture

        def refuse(prefix, *args, **kwargs):
            if prefix == refused_prefix:
                raise OSError("The storage is full.")
            return add_picture(prefix, *args, **kwargs)

        with mock.patch.object(file_store, "add_picture", side_effect=refuse):
            self.upload_file(
                f"/pictures/preview-background-files/{background['id']}",
                file_path,
                400,
            )

    # The download route refuses a file whose size is not the one of the row.
    def test_a_storage_failure_keeps_the_stored_file_of_a_background(self):
        background = self.create_default_background_with_its_file()

        self.upload_while_the_storage_refuses(background, "thumbnails")

        self.assert_background_keeps_its_file(background)

    def test_a_storage_failure_of_the_file_keeps_the_stored_one(self):
        background = self.create_default_background_with_its_file()

        self.upload_while_the_storage_refuses(
            background, "preview-backgrounds"
        )

        self.assert_background_keeps_its_file(background)

    def test_a_storage_failure_deletes_a_new_background(self):
        background = self.create_default_background()

        self.upload_while_the_storage_refuses(
            background, "preview-backgrounds"
        )

        self.get_404(f"data/preview-background-files/{background['id']}")
        self.assertFalse(
            file_store.exists_picture("thumbnails", background["id"])
        )
        self.assertTrue(self.is_current_default())

    def test_a_refused_file_ignores_a_stale_cached_copy(self):
        background = self.post(
            "data/preview-background-files", {"name": "other"}
        )
        files_service.get_preview_background_file(background["id"])
        files_service.get_preview_background_file_raw(background["id"]).update(
            {"extension": "hdr"}
        )

        self.upload_background(background, "th01.png", 400)

        self.get(f"data/preview-background-files/{background['id']}")

    def test_a_save_of_the_default_leaves_an_empty_extension_its_flag(self):
        current_default = self.create_default_background_with_its_file()
        background = self.post(
            "data/preview-background-files",
            {"name": "new default", "is_default": True, "extension": ""},
        )

        self.put(
            f"data/preview-background-files/{current_default['id']}",
            {"name": "renamed", "is_default": True},
        )

        self.assertTrue(self.is_default(background))

    def test_a_refused_file_clears_the_cached_copies_of_a_new_background(
        self,
    ):
        background = self.post(
            "data/preview-background-files", {"name": "other"}
        )
        files_service.get_preview_background_file(background["id"])
        files_service.get_preview_background_files()

        self.upload_background(background, "th01.png", 400)

        self.assertNotIn(
            background["id"],
            [
                preview_background_file["id"]
                for preview_background_file in (
                    files_service.get_preview_background_files()
                )
            ],
        )
        self.upload_background(background, "sample.hdr", 404)
        self.assertFalse(
            file_store.exists_picture("preview-backgrounds", background["id"])
        )

    # The database refuses to delete a background a production uses.
    def test_a_refused_file_keeps_a_new_background_of_a_production(self):
        background = self.post(
            "data/preview-background-files", {"name": "other"}
        )
        path = f"data/projects/{self.project.id}"
        self.put(path, {"preview_background_files": [background["id"]]})
        self.spare_fixtures_from_rollbacks()

        self.upload_background(background, "th01.png", 400)

        self.get(f"data/preview-background-files/{background['id']}")
        self.assertEqual(
            [
                preview_background_file["id"]
                for preview_background_file in self.get(
                    f"data/projects/{self.project.id}/settings/"
                    "preview-background-files"
                )
            ],
            [background["id"]],
        )

    def test_a_storage_failure_keeps_no_thumbnail_of_a_production_background(
        self,
    ):
        background = self.post(
            "data/preview-background-files", {"name": "other"}
        )
        path = f"data/projects/{self.project.id}"
        self.put(path, {"preview_background_files": [background["id"]]})
        self.spare_fixtures_from_rollbacks()

        self.upload_while_the_storage_refuses(
            background, "preview-backgrounds"
        )

        self.get(f"data/preview-background-files/{background['id']}")
        self.assertFalse(
            file_store.exists_picture("thumbnails", background["id"])
        )
