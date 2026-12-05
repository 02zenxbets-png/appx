import os
import re
import asyncio

from pyrogram import filters
from pyrogram.types import Message
from pyrogram.enums import ParseMode

from Extractor import app

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass


# ─── Helpers ───────────────────────────────────────────────────────────────────

def _extract_url(line: str) -> str:
    """Extract URL portion from a line like '(Subject) Name:https://...'"""
    idx = line.find(":http")
    if idx != -1:
        return line[idx + 1:].strip()
    idx = line.rfind(":")
    if idx != -1:
        return line[idx + 1:].strip()
    return line.strip()


def _is_pdf(url: str) -> bool:
    """Return True if the URL points to a PDF/doc, False if video."""
    u = url.lower()
    pdf_markers = [".pdf", "/pdf/", "pdf?", "notes", "dppnotes", "dppsolution"]
    return any(m in u for m in pdf_markers)


def _classify_lines(lines: list[str]) -> tuple[list[str], list[str]]:
    """Split lines into (video_lines, pdf_lines)."""
    videos, pdfs = [], []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        url = _extract_url(stripped)
        if _is_pdf(url):
            pdfs.append(stripped)
        else:
            videos.append(stripped)
    return videos, pdfs


def _count(lines: list[str]) -> tuple[int, int]:
    """Count video and pdf lines."""
    v, p = _classify_lines(lines)
    return len(v), len(p)


async def _download_txt(client, message: Message) -> tuple[str, str] | None:
    """Download a document from message. Returns (local_path, original_filename) or None."""
    doc = message.document
    if not doc:
        return None
    if not (doc.file_name or "").lower().endswith(".txt"):
        return None
    fpath = f"/tmp/{doc.file_id}.txt"
    await client.download_media(message, file_name=fpath)
    fname = doc.file_name or "file.txt"
    return fpath, fname


# ─── Tool 1: Split Video / PDF ─────────────────────────────────────────────────

async def handle_split(client, message: Message):
    ask = await message.reply_text("Send TXT File To Split Into Videos & PDF.")

    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return

    await ask.delete()

    result = await _download_txt(client, inp)
    if not result:
        await inp.delete()
        await message.reply_text("❌ Valid .txt file bhejo.")
        return

    fpath, fname = result
    base_name = re.sub(r'\.txt$', '', fname, flags=re.I).strip()

    proc = await message.reply_text("⚙️ Splitting...")
    await inp.delete()

    try:
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            all_lines = f.readlines()

        video_lines, pdf_lines = _classify_lines(all_lines)
        video_count = len(video_lines)
        pdf_count   = len(pdf_lines)

        # Write video file
        video_path = f"/tmp/{base_name} Video.txt"
        with open(video_path, "w", encoding="utf-8") as f:
            f.write("\n".join(video_lines))

        # Write pdf file
        pdf_path = f"/tmp/{base_name} Pdf.txt"
        with open(pdf_path, "w", encoding="utf-8") as f:
            f.write("\n".join(pdf_lines))

        await proc.delete()

        # Send video file
        if video_count > 0:
            await client.send_document(
                message.chat.id,
                document=video_path,
                caption=f"Split Tools - {base_name}\n\n🎬 Videos: {video_count}",
                parse_mode=ParseMode.DISABLED,
                force_document=True,
            )

        # Send pdf file
        if pdf_count > 0:
            await client.send_document(
                message.chat.id,
                document=pdf_path,
                caption=f"Split Tools - {base_name}\n\n📁 Docs: {pdf_count}",
                parse_mode=ParseMode.DISABLED,
                force_document=True,
            )

        if video_count == 0 and pdf_count == 0:
            await message.reply_text("⚠️ File mein koi valid links nahi mile.")

    except Exception as e:
        await proc.delete()
        await message.reply_text(f"❌ Error: {e}")
    finally:
        for p in [fpath, video_path if 'video_path' in dir() else None,
                  pdf_path if 'pdf_path' in dir() else None]:
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


# ─── Tool 2: Merge TXT ─────────────────────────────────────────────────────────

async def handle_merge(client, message: Message):
    await message.reply_text(
        "Send Your All TXT Files. To Merge Then Send /done"
    )

    collected_lines = []
    seen_urls       = set()
    file_count      = 0

    while True:
        try:
            inp: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return

        # /done command received
        if inp.text and inp.text.strip().lower() == "/done":
            await inp.delete()
            break

        # Try downloading document
        if inp.document:
            result = await _download_txt(client, inp)
            if result:
                fpath, fname = result
                try:
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                        for line in f:
                            stripped = line.strip()
                            if not stripped:
                                continue
                            url = _extract_url(stripped)
                            if url not in seen_urls:
                                seen_urls.add(url)
                                collected_lines.append(stripped)
                    file_count += 1
                    await inp.reply_text(f"✅ File {file_count} added.")
                except Exception as e:
                    await inp.reply_text(f"❌ File read error: {e}")
                finally:
                    if os.path.exists(fpath):
                        os.remove(fpath)
            else:
                await inp.reply_text("⚠️ Sirf .txt files bhejo.")
        else:
            await inp.reply_text("⚠️ .txt file bhejo ya /done likho.")

    if not collected_lines:
        await message.reply_text("❌ Koi file nahi mili. Merge nahi ho saka.")
        return

    # Ask for file name
    ask_name = await message.reply_text("Enter Your File Name.")
    try:
        name_msg: Message = await client.listen(message.chat.id, timeout=120)
    except ListenerTimeout:
        await ask_name.delete()
        await message.reply_text("⏰ Timeout. Default name use hoga.")
        file_label = "Merged"
    else:
        file_label = name_msg.text.strip() if name_msg.text else "Merged"
        await name_msg.delete()
        await ask_name.delete()

    proc = await message.reply_text("⚙️ Merging...")

    video_count = 0
    pdf_count   = 0
    for line in collected_lines:
        url = _extract_url(line)
        if _is_pdf(url):
            pdf_count += 1
        else:
            video_count += 1

    merged_path = f"/tmp/{file_label}.txt"
    try:
        with open(merged_path, "w", encoding="utf-8") as f:
            f.write("\n".join(collected_lines))

        await proc.delete()

        await client.send_document(
            message.chat.id,
            document=merged_path,
            caption=(
                f"Merger Tools - {file_label}\n\n"
                f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}"
            ),
            parse_mode=ParseMode.DISABLED,
            force_document=True,
        )
    except Exception as e:
        await proc.delete()
        await message.reply_text(f"❌ Error: {e}")
    finally:
        if os.path.exists(merged_path):
            try:
                os.remove(merged_path)
            except Exception:
                pass


# ─── Tool 3: New Links Filter ──────────────────────────────────────────────────

async def handle_filter(client, message: Message):
    # Step 1: Old file
    ask_old = await message.reply_text("First Send Your Old TXT File.")
    try:
        old_msg: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask_old.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return

    await ask_old.delete()

    result_old = await _download_txt(client, old_msg)
    if not result_old:
        await old_msg.delete()
        await message.reply_text("❌ Valid .txt file bhejo.")
        return

    old_path, _ = result_old
    await old_msg.delete()

    try:
        with open(old_path, "r", encoding="utf-8", errors="ignore") as f:
            old_urls = set()
            for line in f:
                stripped = line.strip()
                if stripped:
                    old_urls.add(_extract_url(stripped))
    finally:
        if os.path.exists(old_path):
            os.remove(old_path)

    # Step 2: New file
    ask_new = await message.reply_text("Now Send Your New TXT File.")
    try:
        new_msg: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask_new.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return

    await ask_new.delete()

    result_new = await _download_txt(client, new_msg)
    if not result_new:
        await new_msg.delete()
        await message.reply_text("❌ Valid .txt file bhejo.")
        return

    new_path, new_fname = result_new
    base_name = re.sub(r'\.txt$', '', new_fname, flags=re.I).strip()
    await new_msg.delete()

    proc = await message.reply_text("⚙️ Filtering new links...")

    try:
        with open(new_path, "r", encoding="utf-8", errors="ignore") as f:
            new_lines = [l.strip() for l in f if l.strip()]

        filtered = []
        for line in new_lines:
            url = _extract_url(line)
            if url not in old_urls:
                filtered.append(line)

        if not filtered:
            await proc.delete()
            await message.reply_text("✅ Koi naya link nahi mila. Dono files same hain.")
            return

        video_count = 0
        pdf_count   = 0
        for line in filtered:
            url = _extract_url(line)
            if _is_pdf(url):
                pdf_count += 1
            else:
                video_count += 1

        out_path = f"/tmp/{base_name}.txt"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(filtered))

        await proc.delete()

        await client.send_document(
            message.chat.id,
            document=out_path,
            caption=(
                f"Filter Tools - {base_name}\n\n"
                f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}"
            ),
            parse_mode=ParseMode.DISABLED,
            force_document=True,
        )
    except Exception as e:
        await proc.delete()
        await message.reply_text(f"❌ Error: {e}")
    finally:
        for p in [new_path, out_path if 'out_path' in dir() else None]:
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
