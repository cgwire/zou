import unittest

from zou.app.utils.csv_utils import (
    build_csv_file_name,
    build_csv_string,
    unescape_formula,
)


class CsvUtilsTestCase(unittest.TestCase):
    def test_build_csv_file_name(self):
        self.assertEqual(build_csv_file_name("My Export"), "kitsu_my_export")
        self.assertEqual(
            build_csv_file_name("Shot List 2024"), "kitsu_shot_list_2024"
        )

    def test_build_csv_file_name_special_chars(self):
        self.assertEqual(build_csv_file_name("é à ü"), "kitsu_e_a_u")

    def test_build_csv_string_simple(self):
        content = [["Name", "Status"], ["SH01", "Done"], ["SH02", "WIP"]]
        result = build_csv_string(content)
        self.assertIn("Name;Status", result)
        self.assertIn("SH01;Done", result)
        self.assertIn("SH02;WIP", result)

    def test_build_csv_string_empty(self):
        self.assertEqual(build_csv_string([]), "")

    def test_build_csv_string_with_delimiter_in_value(self):
        content = [["Name", "Description"], ["SH01", "a;b"]]
        result = build_csv_string(content)
        self.assertIn('"a;b"', result)

    def test_a_text_is_never_a_formula(self):
        row = ["=1+1", "+33 6", "-", "@SUM(A1)", "SH01", "it's", -3, None]
        result = build_csv_string([row]).strip()
        self.assertEqual(result, "'=1+1;'+33 6;'-;'@SUM(A1);SH01;it's;-3;")
        self.assertEqual(
            [unescape_formula(cell) for cell in result.split(";")],
            ["=1+1", "+33 6", "-", "@SUM(A1)", "SH01", "it's", "-3", ""],
        )
