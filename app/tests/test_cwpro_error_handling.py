from Extractor.modules.cwpro import _build_error_message


def test_cloudflare_html_response_is_reported_clearly():
    msg = _build_error_message(403, "<!DOCTYPE html><title>Just a moment...</title>")
    assert "Cloudflare" in msg or "blocked" in msg.lower()
