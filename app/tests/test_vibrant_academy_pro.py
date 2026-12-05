import asyncio
import base64
from pathlib import Path
import sys

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Extractor.modules.vibrant_academy_pro as vibrant_academy_pro


def _encrypted_url(url: str) -> str:
    cipher = AES.new(
        vibrant_academy_pro.VB_PDF_KEY,
        AES.MODE_CBC,
        vibrant_academy_pro.VB_PDF_IV,
    )
    encrypted = base64.b64encode(
        cipher.encrypt(pad(url.encode("utf-8"), AES.block_size))
    ).decode("ascii")
    return f"{encrypted}:fedcba9876543210"


def test_formats_all_vibrant_academy_course_ids():
    lines = vibrant_academy_pro._format_course_list(
        vibrant_academy_pro.VB_COURSES
    )

    assert lines[0] == "Vibrant Academy Pro"
    assert lines[-1] == "8,10,35,36,7"


def test_decrypts_pdf_url_and_prefers_file_link():
    file_url = "https://cdn.example/class-notes.pdf"
    fallback_url = "https://cdn.example/fallback.pdf"

    assert vibrant_academy_pro._pdf_url(
        {
            "file_link": _encrypted_url(file_url),
            "pdf_link": _encrypted_url(fallback_url),
        }
    ) == file_url
    assert vibrant_academy_pro._pdf_url(
        {"file_link": "", "pdf_link": _encrypted_url(fallback_url)}
    ) == fallback_url


def test_uses_api_pdf_link_when_file_link_is_not_a_pdf():
    api_pdf_url = "https://cdn.example/class-notes.pdf?signature=valid"
    assert vibrant_academy_pro._pdf_url(
        {
            "file_link": "https://pdflink.com",
            "pdf_link": _encrypted_url(api_pdf_url),
        }
    ) == api_pdf_url


def test_extracts_pdf_link_and_pdf_link2_from_video_as_class_notes(monkeypatch):
    pdf_link = "https://cdn.example/class-notes.pdf"
    pdf_link2 = "https://cdn.example/extra-notes.pdf"
    course = {
        "id": "8",
        "title": "Sample course",
        "class_level": "11",
        "thumbnail": "",
    }

    async def fetch_contents(session, semaphore, selected_course, parent_id):
        if parent_id == "-1":
            return [
                {
                    "id": "3630",
                    "Title": "Thermal Expansion L-01",
                    "material_type": "VIDEO",
                    "pdf_link": _encrypted_url(pdf_link),
                    "pdf_link2": _encrypted_url(pdf_link2),
                }
            ]
        raise AssertionError(f"Unexpected folder ID: {parent_id}")

    monkeypatch.setattr(
        vibrant_academy_pro, "_fetch_folder_contents", fetch_contents
    )
    lines, videos, pdfs = asyncio.run(
        vibrant_academy_pro._extract_course_lines(
            None, asyncio.Semaphore(1), course
        )
    )

    assert lines == [
        "Thermal Expansion L-01 : "
        "https://learnbyakp.onrender.com/video/8/3630/11",
        "Class Notes : "
        "https://api.learnbyakp.site/vb/11/get/folder_contentsv3?"
        "course_id=8&parent_id=-1&start=0",
    ]
    assert (videos, pdfs) == (1, 1)


def test_ignores_non_pdf_notes_links():
    assert vibrant_academy_pro._pdf_url(
        {
            "file_link": "https://pdflink.com",
            "pdf_link": "https://cdn.example/not-a-pdf",
        }
    ) == ""


def test_constructs_video_resolver_url():
    course = {"id": "8", "class_level": "11"}
    assert vibrant_academy_pro._video_url(
        course, {"id": "3630"}
    ) == "https://learnbyakp.onrender.com/video/8/3630/11"


def test_formats_folder_prefix_with_chapter_in_parentheses():
    assert vibrant_academy_pro._format_folder_prefix(
        (
            "Home",
            "N Avasthi Sir (PC)",
            "Class Notes",
            "1. Mole Concept",
        )
    ) == "[Home - N Avasthi (PC) - Class Notes] ( 1. Mole Concept) "


def test_appends_thumbnail_as_the_final_txt_line():
    thumbnail = "https://img.example/course.jpg"
    assert vibrant_academy_pro._append_course_thumbnail(
        ["[NKS Sir / Classes] Lecture 1 : https://video.example/1"],
        thumbnail,
    ) == [
        "[NKS Sir / Classes] Lecture 1 : https://video.example/1",
        f"batch thumbnail: {thumbnail}",
    ]


def test_paginates_folder_contents_without_duplicate_items(monkeypatch):
    calls = []

    async def fetch_page(session, semaphore, course, parent_id, start):
        calls.append(start)
        if start == 0:
            return (
                [{"id": "a"}, {"id": "b"}],
                3,
            )
        if start == 2:
            return ([{"id": "c"}], 1)
        raise AssertionError(f"Unexpected offset: {start}")

    monkeypatch.setattr(
        vibrant_academy_pro, "_fetch_folder_page", fetch_page
    )
    entries = asyncio.run(
        vibrant_academy_pro._fetch_folder_contents(
            None,
            asyncio.Semaphore(1),
            {"id": "8", "class_level": "11"},
            "13",
        )
    )

    assert calls == [0, 2]
    assert [entry["id"] for entry in entries] == ["a", "b", "c"]


def test_recursively_extracts_lectures_and_folder_api_for_pdf_items(
    monkeypatch,
):
    course = {
        "id": "8",
        "title": "Sample course",
        "class_level": "11",
        "thumbnail": "https://img.example/course.jpg",
    }

    async def fetch_contents(session, semaphore, selected_course, parent_id):
        if parent_id == "-1":
            return [{"id": "3379", "Title": "NKS Sir", "material_type": "FOLDER"}]
        if parent_id == "3379":
            return [
                {"id": "3380", "Title": "Classes", "material_type": "FOLDER"},
                {"id": "3398", "Title": "Class Notes", "material_type": "FOLDER"},
            ]
        if parent_id == "3380":
            return [
                {
                    "id": "3630",
                    "Title": "Thermal Expansion L-01",
                    "material_type": "VIDEO",
                }
            ]
        if parent_id == "3398":
            return [
                {
                    "id": "3645",
                    "Title": "Thermal Expansion L-01 Notes",
                    "material_type": "PDF",
                    "file_link": _encrypted_url(
                        "https://cdn.example/file-link.pdf"
                    ),
                    "pdf_link": _encrypted_url(
                        "https://cdn.example/pdf-link.pdf"
                    ),
                },
                {
                    "id": "3646",
                    "Title": "Thermal Expansion L-02 Notes",
                    "material_type": "PDF",
                    "file_link": "",
                    "pdf_link": _encrypted_url(
                        "https://cdn.example/fallback.pdf"
                    ),
                },
            ]
        raise AssertionError(f"Unexpected folder ID: {parent_id}")

    monkeypatch.setattr(
        vibrant_academy_pro, "_fetch_folder_contents", fetch_contents
    )
    lines, videos, pdfs = asyncio.run(
        vibrant_academy_pro._extract_course_lines(
            None, asyncio.Semaphore(2), course
        )
    )

    assert lines == [
        "[NKS Sir] ( Classes) Thermal Expansion L-01 : "
        "https://learnbyakp.onrender.com/video/8/3630/11",
        "[NKS Sir] ( Class Notes) Thermal Expansion L-01 Notes : "
        "https://api.learnbyakp.site/vb/11/get/folder_contentsv3?"
        "course_id=8&parent_id=3398&start=0",
        "[NKS Sir] ( Class Notes) Thermal Expansion L-02 Notes : "
        "https://api.learnbyakp.site/vb/11/get/folder_contentsv3?"
        "course_id=8&parent_id=3398&start=0",
    ]
    assert (videos, pdfs) == (1, 2)
