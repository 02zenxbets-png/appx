"""Helpers for resolving Physics Wallah note attachments."""

import re


def _normalise_name(value: str) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()


def _build_pdf_url(base: str, key: str) -> str | None:
    """Build a PDF URL only when PW provides its actual storage key."""
    base = (base or "").strip()
    key = (key or "").strip()
    if not base or not key:
        return None
    return f"{base.rstrip('/')}/{key.lstrip('/')}"


def extract_pdf_links(homework_ids, default_name: str = "") -> list[dict]:
    """Build PDF links from PW homework attachment metadata."""
    if not isinstance(homework_ids, list):
        return []

    links = []
    for homework in homework_ids:
        if not isinstance(homework, dict):
            continue
        name = _normalise_name(homework.get("topic") or default_name or "PDF")
        attachments = homework.get("attachmentIds") or []
        if not isinstance(attachments, list):
            continue

        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            base = attachment.get("baseUrl")
            key = attachment.get("key")
            url = _build_pdf_url(base, key)
            if url:
                links.append({"name": name, "url": url})
    return links


def merge_pdf_links(*groups: list[dict]) -> list[dict]:
    """Merge attachment groups while retaining only one record per URL."""
    merged = []
    seen_urls = set()
    for group in groups:
        for link in group:
            url = link.get("url", "").strip()
            if url and url not in seen_urls:
                seen_urls.add(url)
                merged.append({"name": link.get("name", "").strip(), "url": url})
    return merged
