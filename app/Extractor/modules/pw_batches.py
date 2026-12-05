"""List all batches from the public Pimaxer batch catalogue."""

import asyncio
import json
import logging
import os
import re
import tempfile
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import aiohttp

log = logging.getLogger(__name__)

API_URL = "https://a.pimaxer.in/v1/batches"
PAGE_LIMIT = 50
MAX_PAGES = 1000
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class PwBatchesAPIError(RuntimeError):
    """The public batch catalogue could not be fetched completely."""


async def _get_page(session: aiohttp.ClientSession, page: int) -> dict:
    url = f"{API_URL}?{urlencode({'page': page, 'limit': PAGE_LIMIT})}"
    for attempt in range(3):
        try:
            async with session.get(
                url,
                headers={"Accept": "application/json"},
                timeout=REQUEST_TIMEOUT,
            ) as response:
                status = response.status
                body = await response.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if attempt == 2:
                raise PwBatchesAPIError(
                    f"Request for page {page} failed after retries."
                ) from exc
            await asyncio.sleep(2 ** attempt)
            continue

        if status == 429 or status >= 500:
            if attempt < 2:
                await asyncio.sleep(2 ** attempt)
                continue
        if status < 200 or status >= 300:
            raise PwBatchesAPIError(
                f"Batch catalogue returned HTTP {status}: {body[:300]}"
            )
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, ValueError) as exc:
            raise PwBatchesAPIError(
                f"Batch catalogue page {page} returned invalid JSON."
            ) from exc
        if not isinstance(payload, dict) or payload.get("success") is False:
            message = (
                payload.get("message")
                if isinstance(payload, dict) else None
            )
            raise PwBatchesAPIError(
                message or f"Batch catalogue page {page} was rejected."
            )
        return payload
    raise PwBatchesAPIError(f"Batch catalogue page {page} request failed.")


async def _get_all_batches(session: aiohttp.ClientSession) -> list[dict]:
    batches = []
    seen_ids = set()
    received_count = 0
    page = 1
    expected_total = None

    while page <= MAX_PAGES:
        payload = await _get_page(session, page)
        data = payload.get("data")
        if not isinstance(data, list):
            raise PwBatchesAPIError(
                f"Batch catalogue page {page} has an unexpected data format."
            )

        total = payload.get("total")
        if (
            isinstance(total, bool)
            or not isinstance(total, int)
            or total < 0
        ):
            raise PwBatchesAPIError(
                f"Batch catalogue page {page} has an invalid total count."
            )
        if expected_total is None:
            expected_total = total
        elif total != expected_total:
            raise PwBatchesAPIError(
                "Batch catalogue total changed during pagination."
            )

        if not data:
            if len(batches) != expected_total:
                raise PwBatchesAPIError(
                    f"Batch catalogue ended on page {page} with "
                    f"{len(batches)} of {expected_total} batches."
                )
            return batches

        for batch in data:
            if not isinstance(batch, dict):
                raise PwBatchesAPIError(
                    f"Batch catalogue page {page} contains an invalid entry."
                )
            batch_id = batch.get("_id") or batch.get("id")
            if not isinstance(batch_id, str) or not batch_id.strip():
                raise PwBatchesAPIError(
                    f"Batch catalogue page {page} contains an entry without an ID."
                )
            if batch_id not in seen_ids:
                seen_ids.add(batch_id)
                batches.append(batch)
        received_count += len(data)

        if received_count >= expected_total:
            if received_count != expected_total:
                raise PwBatchesAPIError(
                    "Batch catalogue returned more entries than its total count."
                )
            return batches
        page += 1

    raise PwBatchesAPIError(
        f"Batch catalogue pagination exceeded {MAX_PAGES} pages."
    )


def _batch_price(batch: dict) -> str:
    fee = batch.get("fee")
    iap_config = fee.get("iapConfig") if isinstance(fee, dict) else None
    iap_price = iap_config.get("price") if isinstance(iap_config, dict) else None
    attributes = iap_price.get("attributes") if isinstance(iap_price, dict) else None
    customer_price = (
        attributes.get("customerPrice")
        if isinstance(attributes, dict) else None
    )
    listed_price = batch.get("price")
    if isinstance(listed_price, dict):
        listed_price = listed_price.get("price")

    for candidate in (customer_price, listed_price):
        if candidate is None:
            continue
        try:
            value = Decimal(str(candidate))
        except (InvalidOperation, ValueError):
            continue
        if value.is_finite():
            return (
                format(value, "f").rstrip("0").rstrip(".")
                if value % 1 else str(int(value))
            )
    if batch.get("isFree") is True:
        return "0"
    return "N/A"


def _format_batches(batches: list[dict]) -> str:
    lines = []
    for batch in batches:
        batch_id = (batch.get("_id") or batch.get("id")).strip()
        batch_name = batch.get("name") or batch.get("byName") or "Unknown batch"
        batch_name = re.sub(r"\s+", " ", str(batch_name)).strip()
        lines.append(
            f"{batch_id} ➣ {batch_name} ☘️ ₹{_batch_price(batch)}"
        )
    return "\n".join(lines)


async def process_pw_batches(client, message):
    progress = await message.reply_text("📦 PW Batches list fetch ho rahi hai...")
    filepath = None
    try:
        async with aiohttp.ClientSession() as session:
            batches = await _get_all_batches(session)
        if not batches:
            raise PwBatchesAPIError("Batch catalogue returned no batches.")

        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".txt",
            prefix="pw_batches_",
            delete=False,
        ) as output_file:
            filepath = output_file.name
            output_file.write(_format_batches(batches))

        await client.send_document(
            message.chat.id,
            document=filepath,
            caption=f"📦 PW Batches — {len(batches)} batches",
            force_document=True,
        )
        await progress.delete()
    except PwBatchesAPIError as exc:
        log.error("PW Batches catalogue fetch failed: %s", exc)
        await progress.edit_text(f"❌ PW Batches fetch failed: {exc}")
    finally:
        if filepath:
            try:
                os.remove(filepath)
            except OSError:
                log.warning("Could not remove temporary file %s.", filepath, exc_info=True)
