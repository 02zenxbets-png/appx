from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest

FORMAT_MODULE = Path(__file__).resolve().parents[1] / "Extractor/modules/pw_format.py"
FORMAT_SPEC = spec_from_file_location("pw_format_test_module", FORMAT_MODULE)
FORMAT_MODULE_INSTANCE = module_from_spec(FORMAT_SPEC)
FORMAT_SPEC.loader.exec_module(FORMAT_MODULE_INSTANCE)
format_content_line = FORMAT_MODULE_INSTANCE.format_content_line


class PhysicsWallahFormatTests(unittest.TestCase):
    def test_includes_api_subject_chapter_and_title(self):
        line = format_content_line(
            "Life Sciences",
            "Cell Biology",
            "Cell Biology 17 : Endocytosis and Microbial Genetics",
            "https://example.invalid/video",
        )

        self.assertEqual(
            line,
            "[Life Sciences] (Cell Biology) "
            "Cell Biology 17 : Endocytosis and Microbial Genetics: "
            "https://example.invalid/video",
        )

    def test_does_not_invent_chapter_when_api_returns_none(self):
        line = format_content_line(
            "Notices",
            "",
            "Class Schedule",
            "https://example.invalid/document",
        )

        self.assertEqual(
            line,
            "[Notices] Class Schedule: https://example.invalid/document",
        )


if __name__ == "__main__":
    unittest.main()
