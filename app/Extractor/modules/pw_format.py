"""Formatting helpers for Physics Wallah batch metadata output."""


def format_content_line(
    subject_name: str,
    chapter_name: str,
    title: str,
    url: str,
) -> str:
    """Format API-derived labels, omitting a chapter only when none was returned."""
    label = f"[{subject_name}]"
    if chapter_name and chapter_name.strip():
        label += f" ({chapter_name.strip()})"
    return f"{label} {title}: {url}"
