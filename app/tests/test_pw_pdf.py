import unittest
from pathlib import Path
from importlib.util import module_from_spec, spec_from_file_location


MODULE_PATH = Path(__file__).resolve().parents[1] / "Extractor/modules/pw_pdf.py"
SPEC = spec_from_file_location("pw_pdf_test_module", MODULE_PATH)
MODULE = module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class PhysicsWallahPdfTests(unittest.TestCase):
    def test_merges_partial_contents_and_schedule_details_without_duplicates(self):
        content_links = MODULE.extract_pdf_links(
            [
                {
                    "topic": "Class Notes",
                    "attachmentIds": [
                        {"baseUrl": "https://files.example/", "key": "notes-1.pdf"}
                    ],
                }
            ],
            "Chapter 1",
        )
        detail_links = MODULE.extract_pdf_links(
            [
                {
                    "topic": "Class Notes",
                    "attachmentIds": [
                        {"baseUrl": "https://files.example/", "key": "notes-1.pdf"},
                        {"baseUrl": "https://files.example/", "key": "notes-2.pdf"},
                    ],
                }
            ],
            "Chapter 1",
        )

        merged = MODULE.merge_pdf_links(content_links, detail_links)
        self.assertEqual(
            merged,
            [
                {"name": "Class Notes", "url": "https://files.example/notes-1.pdf"},
                {"name": "Class Notes", "url": "https://files.example/notes-2.pdf"},
            ],
        )

    def test_ignores_incomplete_attachment_metadata(self):
        links = MODULE.extract_pdf_links(
            [
                {
                    "attachmentIds": [
                        {"baseUrl": "https://files.example/", "key": ""},
                        {"baseUrl": "", "key": "notes.pdf"},
                        {"baseUrl": "https://files.example/", "key": "notes.pdf"},
                    ]
                }
            ],
            "Chapter 2",
        )

        self.assertEqual(
            links,
            [{"name": "Chapter 2", "url": "https://files.example/notes.pdf"}],
        )

    def test_ignores_filename_when_storage_key_is_missing(self):
        links = MODULE.extract_pdf_links(
            [
                {
                    "topic": "Class Notes",
                    "attachmentIds": [
                        {
                            "baseUrl": "https://files.example/",
                            "key": "",
                            "name": "Chapter 2 Class Notes.pdf",
                        }
                    ],
                }
            ],
            "Chapter 2",
        )

        self.assertEqual(links, [])

    def test_handles_missing_or_malformed_homework_lists(self):
        self.assertEqual(MODULE.extract_pdf_links(None), [])
        self.assertEqual(MODULE.extract_pdf_links([None, "bad"]), [])


if __name__ == "__main__":
    unittest.main()
