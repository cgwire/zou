import os
import shutil
from unittest import mock

from PIL import Image

from tests.base import TEST_FOLDER, ApiDBTestCase
from zou.app.services import preview_files_service


class RouteTileTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.delete_tile_folders()
        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_task()
        self.generate_fixture_working_file()
        self.generate_fixture_preview_file()
        self.asset_id = self.asset.id
        self.preview_file_id = self.preview_file.id
        self.person_id = self.person.id
        os.makedirs(TEST_FOLDER)

    def tearDown(self):
        super().tearDown()

        self.delete_tile_folders()

    def delete_tile_folders(self):
        shutil.rmtree(TEST_FOLDER, ignore_errors=True)

    def test_extract_tile(self):
        # A small project canvas keeps the normalization of the upload fast.
        self.project.update({"resolution": "320x180"})
        path = f"/pictures/preview-files/{self.preview_file_id}"
        file_path_fixture = self.get_fixture_file_path(
            "videos/test_preview_small.mp4"
        )
        self.upload_file(path, file_path_fixture)

        result_file_path = self.get_file_path("tile01.png")
        path = f"/actions/preview-files/{self.preview_file_id}/extract-tile"
        self.download_file(path, result_file_path)
        path = f"/movies/tiles/preview-files/{self.preview_file_id}.png"
        self.download_file(path, result_file_path)

        result_image = Image.open(result_file_path)
        # The fixture is anamorphic (2.39 display in a 16:9 raster). Movie
        # normalization now letterboxes it into the 16:9 project canvas
        # (320x180 here), so the tile follows the 16:9 display ratio
        # (8 * ceil(16/9 * 100) = 1424) instead of the source's 2.39 ratio.
        # Its 12 frames fill 2 rows of 8.
        self.assertEqual(result_image.size, (1424, 200))

        path = f"/actions/preview-files/{self.preview_file_id}/extract-tile"
        with mock.patch.object(
            preview_files_service, "extract_tile_from_preview_file"
        ) as extract_tile:
            self.download_file(path, result_file_path)
        extract_tile.assert_not_called()
        self.assertEqual(Image.open(result_file_path).size, (1424, 200))
