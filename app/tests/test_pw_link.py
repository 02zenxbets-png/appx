import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules.pw_link import resolve_pw_batch_id


def test_resolves_batch_id_from_nested_subject_topic_url():
    batch_id = "0123456789abcdef01234567"
    url = (
        "https://pw.gemtara.in/study/batches/"
        f"{batch_id}/subjects/subject-slug/"
        "subject-topics/topic-slug"
    )

    assert asyncio.run(resolve_pw_batch_id(None, url)) == batch_id