import requests 
import datetime, pytz, re, aiofiles, subprocess, os, base64, io
import aiohttp
import aiofiles
import os
import server 
from pyrogram import Client
from pyrogram import filters
from pyrogram.enums import ParseMode
from Extractor.modules.progress import format_extraction_progress
from Extractor import app
from config import PREMIUM_LOGS, join
from datetime import datetime
import pytz
from Extractor.core.utils import forward_to_log


async def fetchs(url, json=None, headers=None):
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=json, headers=headers) as response:
            return await response.json()

async def login(app, m, all_urls, start_time, bname, batch_id, app_name, price=None, start_date=None, imageUrl=None):
    bname = await sanitize_bname(bname)
    # Fix 1: File name includes batch_id (matches reference format)
    safe_bname = bname.replace(' ', '_')
    file_path = f"{safe_bname}_{batch_id}.txt"
    local_time = datetime.now(pytz.timezone('Asia/Kolkata'))
    end_time = datetime.now()
    duration = end_time - start_time
    minutes, seconds = divmod(duration.total_seconds(), 60)
    
    # Count content types
    all_text = "\n".join(all_urls)
    video_count = len(re.findall(r'\.(m3u8|mpd|mp4)', all_text))
    pdf_count = len(re.findall(r'\.pdf', all_text))
    drm_count = len(re.findall(r'\.(videoid|mpd|testbook)', all_text))
    doc_count = len(re.findall(r'\.(doc|docx|ppt|pptx)', all_text))
    
    _price_line = f"\n💸 Price : ₹{price}\n" if price else ""
    _img_line = f" | 🖼 {imageUrl}" if imageUrl else ""
    caption = (
        f"{bname}\n\n"
        f"🆔 Batch ID : {batch_id}\n"
        f"{_price_line}\n"
        f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count + doc_count}{_img_line}"
    )
    
    async with aiofiles.open(file_path, 'w', encoding='utf-8') as f:
        await f.writelines([url + '\n' for url in all_urls])
    copy = await m.reply_document(document=file_path, caption=caption, parse_mode=ParseMode.HTML)
    await app.send_document(PREMIUM_LOGS, file_path, caption=caption, parse_mode=ParseMode.HTML)
    try:
        os.remove(file_path)
    except:
        pass

async def sanitize_bname(bname, max_length=80):
    bname = re.sub(r'[\\/:*?"<>|\t\n\r]+', '', bname).strip()
    if len(bname) > max_length:
        bname = bname[:max_length]
    return bname

async def handle_iq_logic(app, m):
    try:
        editable = await m.reply_text(
            "🔹 <b>STUDY IQ EXTRACTOR PRO</b> 🔹\n\n"
            "Send your <b>Phone Number</b> to login\n"
            "Or directly use your saved <b>Token</b>\n\n"
            "📱 <b>Phone:</b> <code>10-digit number</code>\n"
            "🔑 <b>Token:</b> <code>your_saved_token</code>\n\n"
            "<i>Example:</i>\n"
            "Phone: <code>9876543210</code>\n"
            "Token: <code>eyJhbGciOiJ...</code>\n\n"
            "💡 <i>Use token to login instantly without OTP</i>"
        )

        input1 = await app.listen(chat_id=m.chat.id)
        await forward_to_log(input1, "Study IQ Extractor")
        await input1.delete()
        raw_text1 = input1.text.strip()
        logged_in = False

        if raw_text1.isdigit():
            phNum = raw_text1.strip()
            master0 = await fetchs(f"https://www.studyiq.net/api/web/userlogin", json={"mobile": phNum})
            msg = master0.get('msg')
            
            if master0['data']:
                user_id = master0.get('data', {}).get('user_id')
                await editable.edit_text(
                    "✅ <b>OTP Sent Successfully</b>\n\n"
                    f"📱 Phone: <code>{phNum}</code>\n"
                    "📬 Please check your messages and send the OTP"
                )
            else:
                await editable.edit_text(
                    "❌ <b>Login Failed</b>\n\n"
                    f"Error: {msg}\n\n"
                    "Please check your number and try again."
                )
                return
        
            input2 = await app.listen(chat_id=m.chat.id)
            raw_text2 = input2.text.strip()
            otp = raw_text2
            await input2.delete()
            
            data = {
                "user_id": user_id,
                "otp": otp
            }

            master1 = await fetchs(f"https://www.studyiq.net/api/web/web_user_login", json=data)
            msg = master1.get('msg')
            
            if master1['data']:  
                token = master1.get('data', {}).get('api_token')
                if token:
                    await editable.edit_text(
                        "✅ <b>Login Successful</b>\n\n"
                        f"🔑 Your Access Token:\n<code>{token}</code>\n\n"
                        "<i>Save this token for future logins</i>"
                    )
                    logged_in = True
                    if PREMIUM_LOGS:
                        try:
                            u = m.from_user
                            uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                            await app.send_message(
                                PREMIUM_LOGS,
                                f"🔐 <b>StudyIQ Login</b>\n👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n\n<code>{token}</code>",
                                parse_mode=ParseMode.HTML,
                            )
                        except Exception:
                            pass
                else:
                    await editable.edit_text(
                        "❌ <b>Login Failed</b>\n\n"
                        f"Error: {msg}\n\n"
                        "Please try again with correct OTP."
                    )
                    return
        else:
            token = raw_text1.strip()
            logged_in = True

        if logged_in:
            headers = {
                "Authorization": f"Bearer {token}",
            }
            
            json_master2 = server.get("https://backend.studyiq.net/app-content-ws/api/v1/getAllPurchasedCourses?source=WEB", headers=headers)
            
            if not json_master2['data']:
                await editable.edit_text(
                    "❌ <b>No Batches Found</b>\n\n"
                    "You don't have any paid or free batches available."
                )
                return

            Batch_ids = []
            batch_text = ""
            
            for course in json_master2["data"]:
                batch_id = course['courseId']
                name = course['courseTitle']
                batch_text += f"<code>{batch_id}</code> - <b>{name}</b> 💰\n\n"
                Batch_ids.append(str(batch_id))

            await editable.edit_text(
                f"✅ <b>Login Successful!</b>\n\n"
                f"📚 <b>Available Batches:</b>\n\n{batch_text}"
            )

            Batch_ids_str = '&'.join(Batch_ids)
            editable1 = await m.reply_text(
                "<b>📥 Send the Batch ID to download</b>\n\n"
                f"<b>💡 For ALL batches:</b> <code>{Batch_ids_str}</code>\n\n"
                "<i>Supports multiple IDs separated by '&'</i>"
            )

            input4 = await app.listen(chat_id=m.chat.id)
            await input4.delete()
            await editable.delete()
            await editable1.delete()

            if "&" in input4.text:
                batch_ids = input4.text.split('&')
            else:
                batch_ids = [input4.text]

            for batch_id in batch_ids:
                batch_id = batch_id.strip()
                start_time = datetime.now()
                progress_msg = await m.reply_text(
                    "🔄 <b>Processing Batch</b>\n"
                    f"└─ Initializing: <code>{batch_id}</code>"
                )

                if not batch_id:
                    continue

                master3 = server.get(f"https://backend.studyiq.net/app-content-ws/v1/course/getDetails?courseId={batch_id}&languageId=", headers=headers)
                bname = master3.get("courseTitle", "").replace(' || ', ' ').replace('|', '').strip()
                
                if not bname:
                    await progress_msg.edit_text("❌ <b>Invalid batch ID or batch not found</b>")
                    continue

                all_urls = []

                # Fix 2: Iterate topics in their original order (sequential)
                topics = master3.get('data', [])

                for topic_item in topics:
                    t_id = topic_item.get('contentId')
                    topicname = topic_item.get('name', '')

                    if not t_id:
                        continue

                    try:
                        await progress_msg.edit(
                            format_extraction_progress(topicname),
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception as e:
                        print(f"Progress edit error: {e}")

                    parent_data = server.get(
                        f"https://backend.studyiq.net/app-content-ws/v1/course/getDetails?courseId={batch_id}&languageId=&parentId={t_id}",
                        headers=headers
                    )

                    parent_items = parent_data.get('data', [])
                    if not parent_items:
                        continue

                    subFolderOrderIds = [item.get("subFolderOrderId") for item in parent_items]
                    has_subfolders = not all(sid is None for sid in subFolderOrderIds)

                    if not has_subfolders:
                        # Fix 3: was wrongly using undefined `video['data']`, now correctly uses `parent_items`
                        for video_item in parent_items:
                            video_url = video_item.get('videoUrl')
                            content_name = video_item.get('name', '')
                            content_id = video_item.get('contentId')

                            # Add video/stream URL
                            # Format: (Subject) (Chapter) Name:URL
                            if video_url:
                                cc = f"({topicname}) ({content_name}):{video_url}"
                                all_urls.append(cc)

                            # Fetch additional resources (PDFs, notes, links) from lesson data
                            if content_id:
                                try:
                                    response = await fetchs(
                                        f"https://backend.studyiq.net/app-content-ws/api/lesson/data?lesson_id={content_id}&courseId={batch_id}",
                                        headers=headers
                                    )
                                    options = response.get('options', [])
                                    for option in options:
                                        if option.get('urls'):
                                            for url_data in option['urls']:
                                                res_name = url_data.get('name', '')
                                                res_url = url_data.get('url', '')
                                                if res_name and res_url:
                                                    cc = f"({topicname}) ({content_name}) {res_name}:{res_url}"
                                                    all_urls.append(cc)
                                except Exception as e:
                                    print(f"Lesson data fetch error for {content_id}: {e}")

                    else:
                        # Nested subfolder structure
                        for sub_item in parent_items:
                            p_id = sub_item.get('contentId')
                            course_title = sub_item.get('name', topicname)

                            if not p_id:
                                continue

                            video_data = server.get(
                                f"https://backend.studyiq.net/app-content-ws/v1/course/getDetails?courseId={batch_id}&languageId=&parentId={t_id}/{p_id}",
                                headers=headers
                            )

                            for video_item in video_data.get('data', []):
                                video_url = video_item.get('videoUrl')
                                content_name = video_item.get('name', '')
                                content_id = video_item.get('contentId')

                                # Add video/stream URL
                                # Format: (Subject) (Chapter) Name:URL
                                if video_url:
                                    cc = f"({topicname}) ({course_title}) {content_name}:{video_url}"
                                    all_urls.append(cc)

                                # Fetch additional resources (PDFs, notes, links)
                                if content_id:
                                    try:
                                        response = await fetchs(
                                            f"https://backend.studyiq.net/app-content-ws/api/lesson/data?lesson_id={content_id}&courseId={batch_id}",
                                            headers=headers
                                        )
                                        options = response.get('options', [])
                                        for option in options:
                                            if option.get('urls'):
                                                for url_data in option['urls']:
                                                    res_name = url_data.get('name', '')
                                                    res_url = url_data.get('url', '')
                                                    if res_name and res_url:
                                                        cc = f"({topicname}) ({course_title}) {res_name}:{res_url}"
                                                        all_urls.append(cc)
                                    except Exception as e:
                                        print(f"Lesson data fetch error for {content_id}: {e}")

                await progress_msg.edit('✅ <b>Extraction Complete!</b>')
                await progress_msg.delete()

                if all_urls:
                    await login(app, m, all_urls, start_time, bname, batch_id, app_name="Study IQ")
                else:
                    await m.reply_text("⚠️ <b>No URLs found for this batch</b>")

    except Exception as e:
        await m.reply_text(
            "❌ <b>An error occurred</b>\n\n"
            f"Error details: <code>{str(e)}</code>\n\n"
            "Please try again or contact support.",
            parse_mode=ParseMode.HTML
        )
