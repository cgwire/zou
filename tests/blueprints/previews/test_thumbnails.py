import hashlib
import os
import shutil

from PIL import Image

from tests.base import TEST_FOLDER, ApiDBTestCase
from zou.app.models.attachment_file import AttachmentFile
from zou.app.services import (
    assets_service,
    organisation_service,
    projects_service,
)
from zou.app.utils import thumbnail


def get_file_md5hash(file_path):
    with open(file_path, "rb") as f:
        file_hash = hashlib.md5()
        while chunk := f.read(8192):
            file_hash.update(chunk)
    return file_hash.hexdigest()


class RouteThumbnailTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.delete_thumbnail_folders()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_person()
        self.generate_fixture_task()
        self.generate_fixture_working_file()
        self.generate_fixture_preview_file()
        self.asset_id = self.asset.id
        self.preview_file_id = self.preview_file.id
        self.person_id = self.person.id

    def tearDown(self):
        super().tearDown()

        self.delete_thumbnail_folders()

    def delete_thumbnail_folders(self):
        shutil.rmtree(TEST_FOLDER, ignore_errors=True)

    def test_add_thumbnail(self):
        path = f"/pictures/thumbnails/persons/{self.person_id}"

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png")
        )
        self.upload_file(path, file_path_fixture)

        path = f"/pictures/thumbnails/persons/{self.person_id}.png"
        result_file_path = self.get_file_path("th01.png")

        self.create_test_folder()
        self.download_file(path, result_file_path)
        result_image = Image.open(result_file_path)

        self.assertEqual(result_image.size, thumbnail.BIG_SQUARE_SIZE)

    def test_add_thumbnail_without_file_keeps_has_avatar_false(self):
        path = f"/pictures/thumbnails/persons/{self.person_id}"
        response = self.app.post(path, headers=self.base_headers)
        self.assertEqual(response.status_code, 400)
        person = self.get(f"data/persons/{self.person_id}")
        self.assertFalse(person["has_avatar"])

    def test_add_preview(self):
        path = f"/pictures/preview-files/{self.preview_file_id}"

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png")
        )
        self.upload_file(path, file_path_fixture)

        result_file_path = os.path.join(TEST_FOLDER, "th01.png")
        os.makedirs(TEST_FOLDER, exist_ok=True)

        path = f"/pictures/previews/preview-files/{self.preview_file_id}.png"
        self.download_file(path, result_file_path)
        result_image = Image.open(result_file_path)
        self.assertEqual(result_image.size, (1200, 674))

        path = f"/pictures/thumbnails/preview-files/{self.preview_file_id}.png"
        self.download_file(path, result_file_path)
        result_image = Image.open(result_file_path)
        self.assertEqual(result_image.size, (150, 100))

        path = f"/pictures/thumbnails-square/preview-files/{self.preview_file_id}.png"
        self.download_file(path, result_file_path)
        result_image = Image.open(result_file_path)
        self.assertEqual(result_image.size, (100, 100))

    def test_set_main_preview(self):
        path = f"/pictures/preview-files/{self.preview_file_id}"

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png")
        )
        self.upload_file(path, file_path_fixture)

        path = (
            f"/actions/preview-files/{self.preview_file_id}/set-main-preview"
        )
        self.put(path, {})

        asset = assets_service.get_asset(self.asset_id)
        self.assertEqual(asset["preview_file_id"], str(self.preview_file_id))

    def test_set_main_preview_as_client(self):
        # A client can review but must not redefine the entity thumbnail.
        self.generate_fixture_user_client()
        projects_service.add_team_member(
            str(self.project.id), self.user_client["id"]
        )
        self.log_in_client()
        path = (
            f"/actions/preview-files/{self.preview_file_id}/set-main-preview"
        )
        self.put(path, {}, 403)

    def test_a_preview_file_is_not_uploaded_twice(self):
        path = f"/pictures/preview-files/{self.preview_file_id}"
        for name, code in [("th01.png", 201), ("th02.png", 400)]:
            file_path = self.get_fixture_file_path(
                os.path.join("thumbnails", name)
            )
            self.upload_file(path, file_path, code)
        preview_file = self.get(f"data/preview-files/{self.preview_file_id}")
        self.assertEqual(preview_file["original_name"], "th01")

    def test_an_attachment_thumbnail_needs_the_task_access(self):
        comment = self.generate_fixture_comment()
        attachment = AttachmentFile.create(
            name="th01",
            extension="png",
            mimetype="image/png",
            comment_id=comment["id"],
        )
        path = f"/pictures/thumbnails/attachment-files/{attachment.id}.png"
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        self.get_raw(path, 403)

        projects_service.add_team_member(
            str(self.project.id), self.user_cg_artist["id"]
        )
        # The access is granted now, and no thumbnail is stored.
        self.get_raw(path, 404)

    def test_add_preview_background(self):
        self.generate_fixture_preview_background_file()
        path = f"/pictures/preview-background-files/{self.preview_background_file.id}"

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "sample.hdr")
        )
        self.upload_file(path, file_path_fixture)
        original_md5hash = get_file_md5hash(file_path_fixture)

        result_file_path = os.path.join(TEST_FOLDER, "sample.hdr")
        os.makedirs(TEST_FOLDER, exist_ok=True)

        path = f"/pictures/preview-background-files/{self.preview_background_file.id}.hdr"
        self.download_file(path, result_file_path)
        result_md5hash = get_file_md5hash(result_file_path)
        self.assertEqual(result_md5hash, original_md5hash)

        path = f"/pictures/thumbnails/preview-background-files/{self.preview_background_file.id}.png"
        self.download_file(path, result_file_path)
        result_image = Image.open(result_file_path)
        self.assertEqual(result_image.size, (300, 200))

    def test_preview_background_thumbnail_png_is_read_only(self):
        self.generate_fixture_preview_background_file()
        result = self.upload_file(
            "/pictures/thumbnails/preview-background-files"
            f"/{self.preview_background_file.id}.png",
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
            code=405,
        )
        self.assertIn("/pictures/preview-background-files/", result["message"])

    def _upload_thumbnail(self, path):
        self.upload_file(
            path,
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
        )

    def _upload_wide_picture(self, path):
        os.makedirs(TEST_FOLDER, exist_ok=True)
        picture_path = self.get_file_path("wide.png")
        Image.new("RGB", (600, 300), (30, 120, 200)).save(picture_path)
        self.upload_file(path, picture_path)
        result_file_path = self.get_file_path("wide-th.png")
        self.download_file(f"{path}.png", result_file_path)
        return Image.open(result_file_path).convert("RGBA")

    def test_person_and_project_thumbnails_are_cropped_square(self):
        """
        Avatars and project pictures show over a colour background: a
        non-square upload is cropped to fill the square, so that no
        transparent band lets that colour show around it.
        """
        for path in [
            f"/pictures/thumbnails/persons/{self.person_id}",
            f"/pictures/thumbnails/projects/{self.project.id}",
        ]:
            result = self._upload_wide_picture(path)
            self.assertEqual(result.size, thumbnail.BIG_SQUARE_SIZE)
            self.assertEqual(result.getchannel("A").getextrema(), (255, 255))

    def test_organisation_thumbnail_is_not_cropped(self):
        organisation_id = organisation_service.get_organisation()["id"]
        result = self._upload_wide_picture(
            f"/pictures/thumbnails/organisations/{organisation_id}"
        )
        self.assertEqual(result.getpixel((5, 5))[3], 0)
        self.assertEqual(result.getpixel((200, 200))[3], 255)

    def test_add_project_thumbnail(self):
        path = f"/pictures/thumbnails/projects/{self.project.id}"
        self._upload_thumbnail(path)

        self.create_test_folder()
        result_file_path = self.get_file_path("project-th.png")
        self.download_file(f"{path}.png", result_file_path)

        self.assertEqual(
            Image.open(result_file_path).size, thumbnail.BIG_SQUARE_SIZE
        )
        self.assertTrue(
            projects_service.get_project(str(self.project.id))["has_avatar"]
        )

    def test_project_thumbnail_png_is_read_only(self):
        """
        The .png url is the display one: it used to accept uploads too, with
        the admin check inherited from the base resource instead of the
        manager check of the upload route. A post on it now answers 405 with
        a message pointing at the upload url without extension.
        """
        result = self.upload_file(
            f"/pictures/thumbnails/projects/{self.project.id}.png",
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
            code=405,
        )
        self.assertIn("without extension", result["message"])
        self.assertFalse(
            projects_service.get_project(str(self.project.id))["has_avatar"]
        )

    def test_project_thumbnail_needs_project_access(self):
        """
        A project avatar is only readable by someone on the production, a
        manager included. Uploading one is stricter still, it takes a
        manager of that production.
        """
        path = f"/pictures/thumbnails/projects/{self.project.id}"
        self._upload_thumbnail(path)

        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        self.get(f"{path}.png", 403)
        self.upload_file(
            path,
            self.get_fixture_file_path(os.path.join("thumbnails", "th01.png")),
            code=403,
        )

        self.generate_fixture_user_manager()
        self.log_in_manager()
        self.get(f"{path}.png", 403)

    def test_add_organisation_thumbnail(self):
        """
        The organisation is a singleton: any other id is refused, because
        the file served is the one stored under the id in the url.
        """
        organisation_id = organisation_service.get_organisation()["id"]
        path = f"/pictures/thumbnails/organisations/{organisation_id}"
        self._upload_thumbnail(path)

        self.create_test_folder()
        result_file_path = self.get_file_path("organisation-th.png")
        self.download_file(f"{path}.png", result_file_path)

        self.assertEqual(
            Image.open(result_file_path).size, thumbnail.BIG_SQUARE_SIZE
        )
        other_path = f"/pictures/thumbnails/organisations/{self.person_id}"
        self.get(f"{other_path}.png", 404)
        self.upload_file(
            other_path, self.get_fixture_file_path("thumbnails/th01.png"), 404
        )
