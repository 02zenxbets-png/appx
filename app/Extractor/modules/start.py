import re
import json
import random
import asyncio
import os
import requests
import aiohttp
from concurrent.futures import ThreadPoolExecutor
from pyrogram import filters, Client
from pyrogram.errors import FloodWait
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, Message
from pyrogram.enums import ParseMode
from Extractor import app
from config import OWNER_ID, CHANNEL_ID
from Extractor.core import script
from Extractor.core.func import subscribe, chk_user
# from Extractor.modules.cdsfree import handle_cds_journey, handle_cds_callback, handle_batch_message
# from Extractor.modules.appex_v1 import api_v1
# from Extractor.modules.appex_v2 import appex_v2_txt
# from Extractor.modules.appex_v3 import appex_v5_txt
from Extractor.modules.appex_v4 import appex_v5_txt
from Extractor.modules.classplus import classplus_txt
from Extractor.modules.Pwlogin import process_pwlogin
from Extractor.modules.exampur import exampur_txt
from Extractor.modules.careerwill import career_will
from Extractor.modules.utk import handle_utk_logic
from Extractor.modules.ak import ak_start
from Extractor.modules.mypathshala import my_pathshala_login
from Extractor.modules.khan import khan_login
from Extractor.modules.kdlive import kdlive
from Extractor.modules.iq import handle_iq_logic
from Extractor.modules.getappxotp import send_otpp
from Extractor.modules.findapi import findapis_extract
from Extractor.modules.rg_vikramjeet import rgvikramjeet
from Extractor.modules.adda import adda_command_handler
from Extractor.modules.vision import scrape_vision_ias
from Extractor.modules.rg_vikramjeet import rgvikramjeet
from Extractor.core.utils import forward_to_log
from Extractor.modules.enc import *

from Extractor.modules.freecp import *
from Extractor.modules.freeappx import *
from Extractor.modules.selectionway import process_selectionway
from Extractor.modules.next_topper_pro import process_next_topper_pro
from Extractor.modules.futurekul_pro import process_futurekul_pro
from Extractor.modules.mission_jeet_pro import process_mission_jeet_pro
from Extractor.modules.kgs_2_0_pro import process_kgs_2_0_pro
from Extractor.modules.tw_pro import process_tw_pro
from Extractor.modules.vibrant_academy_pro import (
    process_vibrant_academy_pro,
)
from Extractor.modules.rwa_pro import process_rwa_pro
from Extractor.modules.unacademy_course_name import process_unacademy_course_name
from Extractor.modules.apnacollege import process_apnacollege
from Extractor.modules.studyiqwl import process_studyiq_wl, process_studyiq_nologin
from Extractor.modules.unacademy_wl import process_unacademy_nologin
from Extractor.modules.ifas import process_ifas_pro
from Extractor.modules.jrfaddapro import process_jrfadda_pro
from Extractor.modules.taiyarikarlo import process_taiyarikarlo_pro
from Extractor.modules.sarrthi import process_sarrthi_pro
from Extractor.modules.dams import process_dams_pro
from Extractor.modules.PwPro import process_pwpro as process_pwpro_wl
from Extractor.modules.pwmax import process_pwmax
from Extractor.modules.KDlivePro import process_kdlivepro
from Extractor.modules.PwKhazana import process_pw_khazana
from Extractor.modules.civilguruji import process_civilguruji_pro
from Extractor.modules.decodeexam import process_decodeexam
from Extractor.modules.chandra import process_chandra_pro
from Extractor.modules.param import process_param_pro
from Extractor.modules.eduteria_pro_next_topper import process_eduteria_pro_next_topper
from Extractor.modules.sketchbook import process_sketchbook_pro
from Extractor.modules.mypathsala_pro import process_mypathsala_pro
from Extractor.modules.NTpro import process_ntpro
from Extractor.modules.imarticus import process_imarticus_pro
from Extractor.modules.nprep import process_nprep_pro
from Extractor.modules.tools import handle_split, handle_merge, handle_filter
# from Extractor.modules.cds import handle_cds_callback

from Extractor.core.mongo import plans_db
import logging
from Extractor.html_converter.bot import handle_txt2html, show_txt2html_help
from bs4 import BeautifulSoup
import base64

thumb_path = "Extractor/thumbs/txt-5.jpg"
THREADPOOL = ThreadPoolExecutor(max_workers=2000)
TIMEOUT = 300  # 5 minutes timeout

buttons = InlineKeyboardMarkup([
                [
                  InlineKeyboardButton("⚡ Start Extracting", callback_data="modes_")
                ],
                [
                  InlineKeyboardButton("🔍 Find API", callback_data="findapi_"),
                  InlineKeyboardButton("📦 Appx Apps", callback_data="appxlist")
                ],
                [
                  InlineKeyboardButton("🔄 Text ⟷ HTML", callback_data="converter_")
                ]
              ])


modes_button = [
                [
                  InlineKeyboardButton("Without ID", callback_data="custom_"),
                  InlineKeyboardButton("PW Max", callback_data="pw_")
                ],
                [
                    InlineKeyboardButton("Apni Kaksha", callback_data="wip_"),
                    InlineKeyboardButton("ClassPlus", callback_data="wip_")
                ],
                [
                    InlineKeyboardButton("Utkarsh", callback_data="wip_"),
                    InlineKeyboardButton("Study IQ", callback_data="wip_")
                ],
                [
                    InlineKeyboardButton("Adda 247", callback_data="wip_"),
                    InlineKeyboardButton("Khan GS", callback_data="wip_")
                ],
                [
                    InlineKeyboardButton("KD Live", callback_data="wip_"),
                    InlineKeyboardButton("My Pathshala", callback_data="wip_")
                ],
                [
                    InlineKeyboardButton("ExamPur", callback_data="wip_"),
                    InlineKeyboardButton("Vision IAS", callback_data="wip_")
                ],
                [
                    InlineKeyboardButton("Find API", callback_data="wip_"),
                    InlineKeyboardButton("AppX Apps", callback_data="wip_")
                ],
                [
                    InlineKeyboardButton("Tools", callback_data="tools_")
                ]]


custom_button = [
                [
                  InlineKeyboardButton("SelectionWay", callback_data="swwp"),
                  InlineKeyboardButton("Apna College", callback_data="apnacollegewp"),
                ],
                [
                  InlineKeyboardButton("Next Topper Pro", callback_data="next_topper_pro"),
                  InlineKeyboardButton("FutureKul Pro", callback_data="futurekul_pro"),
                ],
                [
                  InlineKeyboardButton("Eduteria Pro", callback_data="eduteria_pro_next_topper"),
                ],
                [
                  InlineKeyboardButton("Mission Jeet Pro", callback_data="mission_jeet_pro"),
                ],
                [
                  InlineKeyboardButton("KGS 2.0 Pro", callback_data="kgs_2_0_pro"),
                  InlineKeyboardButton("Unacademy Course Name", callback_data="unacademy_course_name"),
                ],
                [
                  InlineKeyboardButton("TW Pro", callback_data="tw_pro"),
                ],
                [
                  InlineKeyboardButton(
                      "Vibrant Academy Pro",
                      callback_data="vibrant_academy_pro",
                  ),
                ],
                [
                  InlineKeyboardButton("RWA Pro", callback_data="rwa_pro"),
                ],
                [
                  InlineKeyboardButton("Study IQ Pro", callback_data="siqfree"),
                  InlineKeyboardButton("Unacademy Pro", callback_data="una_nl"),
                ],
                [
                  InlineKeyboardButton("IFAS Pro", callback_data="ifas_pro_"),
                  InlineKeyboardButton("JrfAdda Pro", callback_data="jrfadda_pro_"),
                ],
                [
                  InlineKeyboardButton("Taiyari Karlo Pro", callback_data="tk_pro_"),
                  InlineKeyboardButton("Sarrathi IAS", callback_data="sarrthi_pro_"),
                ],
                [
                  InlineKeyboardButton("DAMS Delhi Pro", callback_data="dams_pro_"),
                  InlineKeyboardButton("PW Pro", callback_data="pwpro_wl_"),
                ],
                [
                  InlineKeyboardButton("PW Max", callback_data="pw_batches_"),
                ],
                [
                  InlineKeyboardButton("KD Live Pro", callback_data="kdlivepro_"),
                ],
                [
                  InlineKeyboardButton("🏺 PW Khazana Pro", callback_data="pw_khazana_"),
                ],
                [
                  InlineKeyboardButton("Civil Guruji Pro", callback_data="civilguruji_pro_"),
                  InlineKeyboardButton("VideocryptApp", callback_data="videocrypt_app_"),
                ],
                [
                  InlineKeyboardButton("Decode Exam Pro", callback_data="decodeexam_pro_"),
                ],
                [
                  InlineKeyboardButton("Imarticus Pro", callback_data="imarticus_pro_"),
                ],
                [
                  InlineKeyboardButton("Close", callback_data="modes_")
                ]]

videocrypt_button = [
                [
                  InlineKeyboardButton("NT Pro", callback_data="ntpro_"),
                ],
                [
                  InlineKeyboardButton("Chandra Academy Pro", callback_data="chandra_pro_"),
                ],
                [
                  InlineKeyboardButton("Param Sir Pro", callback_data="param_pro_"),
                ],
                [
                  InlineKeyboardButton("Sketchbook By Abhishek Pro", callback_data="sketchbook_pro_"),
                ],
                [
                  InlineKeyboardButton("📚 Mypathsala Pro", callback_data="mypathsala_pro_"),
                ],
                [
                  InlineKeyboardButton("« Back", callback_data="custom_")
                ]]

button1 = modes_button


button2 = [
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),   
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),              
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),   
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),       
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),       
                ],
                [
                    InlineKeyboardButton("‹", callback_data="manual_"),
                    InlineKeyboardButton("← Back", callback_data="modes_"),
                    InlineKeyboardButton("›", callback_data="next_2")
                ]
                ]



button3 = [              
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [              
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("‹", callback_data="next_1"),
                    InlineKeyboardButton("← Back", callback_data="modes_"),
                    InlineKeyboardButton("›", callback_data="next_3")
                ]
                ]



button4 = [              
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [              
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("‹", callback_data="next_2"),
                    InlineKeyboardButton("← Back", callback_data="modes_"),
                    InlineKeyboardButton("›", callback_data="next_4")
                ]
                ]


button5 = [              
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [   
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [              
                    InlineKeyboardButton("Soon", callback_data="maintainer_"),
                    InlineKeyboardButton("Soon", callback_data="maintainer_")
                ],
                [
                    InlineKeyboardButton("‹", callback_data="next_3"),
                    InlineKeyboardButton("← Back", callback_data="modes_"),
                    InlineKeyboardButton("›", callback_data="manual_")
                ]
                ]
                


back_button  = [[
                    InlineKeyboardButton("← Back", callback_data="modes_"),                    
                ]]



# ------------------------------------------------------------------------------- #

def photo():
    # Use THUMB_URL (correct case) from config
    return config.THUMB_URL

    # Keeping the old code as comment for reference

@app.on_message(filters.command("start"))
async def start(_, message):
    try:
        user_id = message.from_user.id if message.from_user else "unknown"
        print(f"[START] Command received from user {user_id}")
        
        join = await subscribe(_, message)
        if join == 1:
            print(f"[START] User {user_id} not subscribed, returning early")
            return
        
        print(f"[START] Sending menu to user {user_id}")
        await message.reply_text(
            script.MODES_TXT,
            reply_markup=InlineKeyboardMarkup(modes_button),
            parse_mode=ParseMode.HTML,
        )
        print(f"[START] ✓ Menu sent successfully to {user_id}")
    except Exception as e:
        print(f"[START] Error: {e}")
        import traceback
        traceback.print_exc()
        try:
            await message.reply_text(
                "Choose any of the following apps, and follow the instructions provided by the bot.\n\nId Format :- Id*Password",
                reply_markup=InlineKeyboardMarkup(modes_button),
            )
            print(f"[START] ✓ Fallback message sent")
        except Exception as e2:
            print(f"[START] Fallback error: {e2}")

@app.on_callback_query(filters.regex("^wip_$"))
async def wip_callback(client, callback_query):
    await callback_query.answer("🚧 Work In Progress", show_alert=True)


@app.on_callback_query(filters.regex("^appxlist$"))
async def show_alphabet(client, query):
    keyboard = get_alphabet_keyboard()
    await query.message.edit_text("𝐒𝐞𝐥𝐞𝐜𝐭 𝐀 𝐋𝐞𝐭𝐭𝐞𝐫 𝐓𝐨 𝐕𝐢𝐞𝐰 𝐀𝐩𝐩𝐬 ✨", reply_markup=keyboard)

@app.on_callback_query(filters.regex("^alpha_"))
async def show_apps_for_letter(client, query):
    letter = query.data.split('_')[1]
    apps = get_apps_by_letter(letter)
    
    if not apps:
        await query.answer(f"No apps found starting with {letter}", show_alert=True)
        return
    
    keyboard, total_pages = create_app_keyboard(apps, page=0, letter=letter)
    # Create header with total apps count and page info
    text = f"📱 𝐀𝐩𝐩𝐬 𝐒𝐭𝐚𝐫𝐭𝐢𝐧𝐠 𝐖𝐢𝐭𝐡 '{letter}' ({len(apps)} apps)\n"
    text += f"𝐏𝐚𝐠𝐞: 1/{total_pages}\n"
    text += "═══════════════════"
    
    try:
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    except Exception as e:
        print(f"Error showing apps: {e}")
        await query.answer("Error displaying apps. Please try again.", show_alert=True)

@app.on_callback_query(filters.regex("^page_"))
async def handle_pagination(client, query):
    try:
        # New format: page_LETTER_PAGENUMBER
        _, letter, page = query.data.split('_')
        page = int(page)
        
        apps = get_apps_by_letter(letter)
        if not apps:
            await query.answer("No apps found", show_alert=True)
            return
            
        keyboard, total_pages = create_app_keyboard(apps, page, letter)
        
        # Update header with new page number
        text = f"📱 𝐀𝐩𝐩𝐬 𝐒𝐭𝐚𝐫𝐭𝐢𝐧𝐠 𝐖𝐢𝐭𝐡 '{letter}' ({len(apps)} apps)\n"
        text += f"𝐏𝐚𝐠𝐞: {page + 1}/{total_pages}\n"
        text += "═══════════════════"
        
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    except Exception as e:
        print(f"Pagination error: {e}")
        await query.answer("Error in pagination. Please try again.", show_alert=True)

@app.on_callback_query(filters.regex("^app_"))
async def handle_app_selection(client, query):
    try:
        app_name = query.data.split("_")[1]
        with open('appxapis.json', 'r', encoding='utf-8') as f:
            apps = json.load(f)
            
        # Find the selected app
        selected_app = next((app for app in apps if app['name'] == app_name), None)
        
        if selected_app:
            api = selected_app['api']
            name = selected_app['name']
            # Remove https:// if present
            api = api.replace("https://", "").replace("http://", "")
            
            # Use appex_v5_txt for handling the API call
            await appex_v5_txt(app, query.message, api, name)
        else:
            await query.message.edit_text(
                "**Error: App not found**\n\n"
                "Please try selecting another app.",
                reply_markup=get_alphabet_keyboard()
            )
    except Exception as e:
        await query.message.edit_text(
            f"**Error processing app: {str(e)}**\n\n"
            "Please try again later.",
            reply_markup=get_alphabet_keyboard()
        )

async def process_with_timeout(func, client, message, user_id, timeout=60):
    try:
        return await asyncio.wait_for(func(client, message, user_id), timeout=timeout)
    except asyncio.TimeoutError:
        return "timeout"
    except Exception as e:
        print(f"Error in process_with_timeout: {e}")
        return f"error:{str(e)}"

@app.on_callback_query(filters.regex("^pwwp$"))
async def pwwp_callback(client, callback_query):
    try:
        # Send initial processing message
        processing_msg = await callback_query.message.reply_text(
            "⏳ Starting process... Please wait  - **DONT LOGIN WITH PHONE NUMBER, It Leads to ban your account of PW**"
        )
        
        user_id = callback_query.from_user.id
        
        try:
            # Process directly without timeout
            await process_pwwp(client, callback_query.message, user_id)
        except Exception as e:
            await processing_msg.edit_text(
                f"❌ An error occurred: {str(e)}\n"
                "Please try again."
            )
            
    except Exception as e:
        print(f"Error in pwwp_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^appxwp$"))
async def appxwp_callback(client, callback_query):
    try:
        # Send initial processing message
        processing_msg = await callback_query.message.reply_text(
            "⏳ Starting process... Please wait"
        )
        
        user_id = callback_query.from_user.id
        
        try:
            # Process with timeout
            result = await process_with_timeout(process_appxwp, client, callback_query.message, user_id)
            
            if result == "timeout":
                await processing_msg.edit_text(
                    "⚠️ Process timed out. Please try again.\n"
                    "Tip: Make sure to respond within 60 seconds when prompted."
                )
            elif result and result.startswith("error:"):
                await processing_msg.edit_text(
                    f"❌ An error occurred: {result[6:]}\n"
                    "Please try again."
                )
            else:
                await processing_msg.delete()
                
        except Exception as e:
            await processing_msg.edit_text(
                "❌ Process failed. Please try again.\n"
                f"Error: {str(e)}"
            )
            
    except Exception as e:
        print(f"Error in appxwp_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^cpwp$"))
async def cpwp_callback(client, callback_query):
    try:
        # Send initial processing message
        processing_msg = await callback_query.message.reply_text(
            "⏳ Starting process... Please wait"
        )
        
        user_id = callback_query.from_user.id
        
        try:
            # Process directly without timeout
            await process_cpwp(client, callback_query.message, user_id)
        except Exception as e:
            await processing_msg.edit_text(
                f"❌ An error occurred: {str(e)}\n"
                "Please try again."
            )
            
    except Exception as e:
        print(f"Error in cpwp_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^swwp$"))
async def swwp_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_selectionway(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in swwp_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^next_topper_pro$"))
async def next_topper_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_next_topper_pro(client, callback_query.message, user_id)
    except Exception as error:
        logging.exception("Error in Next Topper Pro callback")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^futurekul_pro$"))
async def futurekul_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_futurekul_pro(client, callback_query.message, user_id)
    except Exception:
        logging.exception("Error in FutureKul Pro callback")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^mission_jeet_pro$"))
async def mission_jeet_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_mission_jeet_pro(client, callback_query.message, user_id)
    except Exception:
        logging.exception("Error in Mission Jeet Pro callback")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^kgs_2_0_pro$"))
async def kgs_2_0_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_kgs_2_0_pro(client, callback_query.message, user_id)
    except Exception:
        logging.exception("Error in KGS 2.0 Pro callback")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^tw_pro$"))
async def tw_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_tw_pro(client, callback_query.message, user_id)
    except Exception:
        logging.exception("Error in TW Pro callback")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^vibrant_academy_pro$"))
async def vibrant_academy_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_vibrant_academy_pro(
            client, callback_query.message, user_id
        )
    except Exception:
        logging.exception("Error in Vibrant Academy Pro callback")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^rwa_pro$"))
async def rwa_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_rwa_pro(client, callback_query.message, user_id)
    except Exception:
        logging.exception("Error in RWA Pro callback")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^unacademy_course_name$"))
async def unacademy_course_name_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_unacademy_course_name(client, callback_query.message, user_id)
    except Exception:
        logging.exception("Error in Unacademy Course Name callback")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^apnacollegewp$"))
async def apnacollege_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_apnacollege(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in apnacollege_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)

@app.on_callback_query(filters.regex("^siqwp$"))
async def siqwp_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_studyiq_wl(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in siqwp_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^siqfree$"))
async def siqfree_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_studyiq_nologin(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in siqfree_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^una_nl$"))
async def una_nl_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_unacademy_nologin(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in una_nl_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^ifas_pro_$"))
async def ifas_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_ifas_pro(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in ifas_pro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^jrfadda_pro_$"))
async def jrfadda_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_jrfadda_pro(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in jrfadda_pro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^tk_pro_$"))
async def tk_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_taiyarikarlo_pro(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in tk_pro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^sarrthi_pro_$"))
async def sarrthi_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_sarrthi_pro(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in sarrthi_pro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^dams_pro_$"))
async def dams_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_dams_pro(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in dams_pro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^pwpro_wl_$"))
async def pwpro_wl_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_pwpro_wl(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in pwpro_wl_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^pw_batches_$"))
async def pw_batches_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_pwmax(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in pw_batches_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^kdlivepro_$"))
async def kdlivepro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_kdlivepro(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in kdlivepro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^pw_khazana_$"))
async def pw_khazana_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_pw_khazana(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in pw_khazana_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^pwlogin_$"))
async def pwlogin_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        await callback_query.answer()
        await process_pwlogin(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in pwlogin_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^civilguruji_pro_$"))
async def civilguruji_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_civilguruji_pro(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in civilguruji_pro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^decodeexam_pro_$"))
async def decodeexam_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_decodeexam(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in decodeexam_pro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)


@app.on_callback_query(filters.regex("^chandra_pro_$"))
async def chandra_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_chandra_pro(client, callback_query.message, user_id)
    except Exception as e:
        print(f"Error in chandra_pro_callback: {e}")
        await callback_query.answer("An error occurred", show_alert=True)



@app.on_callback_query(filters.regex("^ntpro_$"))
async def ntpro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_ntpro(client, callback_query.message, user_id)
    except FloodWait as fw:
        wait = fw.value if hasattr(fw, "value") else 30
        await asyncio.sleep(wait)
        try:
            await callback_query.answer(
                f"⚠️ Telegram rate limit. {wait}s baad dobara try karo.", show_alert=True
            )
        except Exception:
            pass
    except Exception as e:
        print(f"Error in ntpro_callback: {e}")
        try:
            await callback_query.answer("An error occurred", show_alert=True)
        except Exception:
            pass


@app.on_callback_query(filters.regex("^imarticus_pro_$"))
async def imarticus_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_imarticus_pro(client, callback_query.message, user_id)
    except FloodWait as fw:
        wait = fw.value if hasattr(fw, "value") else 30
        await asyncio.sleep(wait)
        try:
            await callback_query.answer(
                f"⚠️ Telegram rate limit. {wait}s baad dobara try karo.", show_alert=True
            )
        except Exception:
            pass
    except Exception as e:
        print(f"Error in imarticus_pro_callback: {e}")
        try:
            await callback_query.answer("An error occurred", show_alert=True)
        except Exception:
            pass


@app.on_callback_query(filters.regex("^nprep_pro_$"))
async def nprep_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_nprep_pro(client, callback_query.message, user_id)
    except FloodWait as fw:
        wait = fw.value if hasattr(fw, "value") else 30
        await asyncio.sleep(wait)
        try:
            await callback_query.answer(
                f"⚠️ Telegram rate limit. {wait}s baad dobara try karo.", show_alert=True
            )
        except Exception:
            pass
    except Exception as e:
        print(f"Error in nprep_pro_callback: {e}")
        try:
            await callback_query.answer("An error occurred", show_alert=True)
        except Exception:
            pass


@app.on_callback_query(filters.regex("^param_pro_$"))
async def param_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_param_pro(client, callback_query.message, user_id)
    except FloodWait as fw:
        wait = fw.value if hasattr(fw, "value") else 30
        await asyncio.sleep(wait)
        try:
            await callback_query.answer(
                f"⚠️ Telegram rate limit. {wait}s baad dobara try karo.", show_alert=True
            )
        except Exception:
            pass
    except Exception as e:
        print(f"Error in param_pro_callback: {e}")
        try:
            await callback_query.answer("An error occurred", show_alert=True)
        except Exception:
            pass


@app.on_callback_query(filters.regex("^eduteria_pro_next_topper$"))
async def eduteria_pro_next_topper_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_eduteria_pro_next_topper(client, callback_query.message, user_id)
    except FloodWait as fw:
        wait = fw.value if hasattr(fw, "value") else 30
        await asyncio.sleep(wait)
        try:
            await callback_query.answer(
                f"⚠️ Telegram rate limit. {wait}s baad dobara try karo.", show_alert=True
            )
        except Exception:
            pass
    except Exception as e:
        print(f"Error in eduteria_pro_next_topper_callback: {e}")
        try:
            await callback_query.answer("An error occurred", show_alert=True)
        except Exception:
            pass


@app.on_callback_query(filters.regex("^mypathsala_pro_$"))
async def mypathsala_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_mypathsala_pro(client, callback_query.message, user_id)
    except FloodWait as fw:
        wait = fw.value if hasattr(fw, "value") else 30
        await asyncio.sleep(wait)
        try:
            await callback_query.answer(
                f"⚠️ Telegram rate limit. {wait}s baad dobara try karo.", show_alert=True
            )
        except Exception:
            pass
    except Exception as e:
        print(f"Error in mypathsala_pro_callback: {e}")
        try:
            await callback_query.answer("An error occurred", show_alert=True)
        except Exception:
            pass


@app.on_callback_query(filters.regex("^sketchbook_pro_$"))
async def sketchbook_pro_callback(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await callback_query.answer(
                "⚠️ You are not authorised!\n\nThis feature is for Premium users only.",
                show_alert=True
            )
            return
        await callback_query.answer()
        await process_sketchbook_pro(client, callback_query.message, user_id)
    except FloodWait as fw:
        wait = fw.value if hasattr(fw, "value") else 30
        await asyncio.sleep(wait)
        try:
            await callback_query.answer(
                f"⚠️ Telegram rate limit. {wait}s baad dobara try karo.", show_alert=True
            )
        except Exception:
            pass
    except Exception as e:
        print(f"Error in sketchbook_pro_callback: {e}")
        try:
            await callback_query.answer("An error occurred", show_alert=True)
        except Exception:
            pass


@app.on_callback_query(filters.regex("^cw$"))
async def career_will_callback(app: Client, callback_query: CallbackQuery):
    try:
        await callback_query.answer()
        processing_msg = await callback_query.message.reply_text("Starting CareerWill extractor...")
        await career_will(app, callback_query.message)
        try:
            await processing_msg.delete()
        except:
            pass
    except Exception as e:
        await callback_query.message.reply_text(f"Error: {str(e)}")

@app.on_callback_query()
async def handle_callback(client, query):
    
    if query.data=="home_":        
        await query.message.edit_text(
              script.MODES_TXT,
              reply_markup=InlineKeyboardMarkup(modes_button),
              parse_mode=ParseMode.HTML,
            )
     
    elif query.data=="modes_":
        reply_markup = InlineKeyboardMarkup(modes_button)
        await query.message.edit_text(
              script.MODES_TXT,
              reply_markup=reply_markup,
              parse_mode=ParseMode.HTML,
            )
        
    elif query.data=="custom_":
        reply_markup = InlineKeyboardMarkup(custom_button)
        await query.message.edit_text(
              script.CUSTOM_TXT,
              reply_markup=reply_markup
            )

    elif query.data=="videocrypt_app_":
        user_id = query.from_user.id
        is_premium = await plans_db.check_premium(user_id)
        if user_id != OWNER_ID and not is_premium:
            await query.answer(
                "⚠️ You are not authorised!\n\nWithout Login mode is for Premium users only.\nContact admin to get Premium access.",
                show_alert=True
            )
            return
        reply_markup = InlineKeyboardMarkup(videocrypt_button)
        await query.message.edit_text(
              script.CUSTOM_TXT,
              reply_markup=reply_markup
            )

    elif query.data=="manual_":        
        reply_markup = InlineKeyboardMarkup(button1)
        await query.message.edit_text(
              script.MANUAL_TXT,
              reply_markup=reply_markup
            )

    # Appex List Handler
    elif query.data=="appxlist":
        keyboard = get_alphabet_keyboard()
        await query.message.edit_text(
        "📦 **Appx Apps**\n\n<blockquote>Select a letter to browse all supported Appx-based platforms.</blockquote>",
        reply_markup=keyboard
    )

    # Alphabet Selection Handler
    elif query.data.startswith("alpha_"):
        letter = query.data.split("_")[1]
        try:
            with open('appxapis.json', 'r', encoding='utf-8') as f:
                apps = json.load(f)
            
            # Filter apps starting with the selected letter
            filtered_apps = [app for app in apps if app['name'].lower().startswith(letter.lower())]
            
            if not filtered_apps:
                await query.message.edit_text(
                    f"**No apps found starting with '{letter}'**\n\n"
                    "Please select another letter.",
                    reply_markup=get_alphabet_keyboard()
                )
                return
                
            keyboard, total_pages = create_app_keyboard(filtered_apps, 0, letter)
            await query.message.edit_text(
                f"**Apps starting with '{letter}'**\n\n"
                "Select an app to proceed:",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
        except Exception as e:
            await query.message.edit_text(
                f"**Error loading apps: {str(e)}**\n\n"
                "Please try again later.",
                reply_markup=get_alphabet_keyboard()
            )

    # Page Navigation Handler
    elif query.data.startswith("page_"):
        try:
            parts = query.data.split("_")
            letter = parts[1]
            page = int(parts[2])
            
            with open('appxapis.json', 'r', encoding='utf-8') as f:
                apps = json.load(f)
                
            filtered_apps = [app for app in apps if app['name'].lower().startswith(letter.lower())]
            keyboard, total_pages = create_app_keyboard(filtered_apps, page, letter)
            
            await query.message.edit_text(
                f"**Apps starting with '{letter}'**\n\n"
                "Select an app to proceed:",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
        except Exception as e:
            await query.message.edit_text(
                f"**Error loading page: {str(e)}**\n\n"
                "Please try again later.",
                reply_markup=get_alphabet_keyboard()
            )

    # Coaching-specific handlers
    elif query.data == "perfect_acc":     
        api = "perfectionacademyapi.appx.co.in"
        name = "Perfection Academy"
        await appex_v5_txt(app, query.message, api, name)
      
    
      
    elif query.data == "e1_coaching":     
        api = "e1coachingcenterapi.classx.co.in"
        name = "e1 coaching"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "samyak_ras":     
        api = "samyakapi.classx.co.in"
        name = "Samyak"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "vj_education":     
        api = "vjeducationapi.appx.co.in"
        name = "VJ Education"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "gyan_bindu":     
        api = "gyanbinduapi.appx.co.in"
        name = "Gyan Bindu"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "dhananjay_ias":     
        api = "dhananjayiasacademyapi.classx.co.in"
        name = "Dhananjay IAS"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "think_ssc":     
        api = "thinksscapi.classx.co.in"
        name = "Think SSC"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "note_book":     
        api = "notebookapi.classx.co.in"
        name = "Note Book"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "uc_live":     
        api = "ucliveapi.classx.co.in"
        name = "UC LIVE"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "space_ias":     
        api = "spaceiasapi.classx.co.in"
        name = "Space IAS"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "rg_vikramjeet":     
        api = "rgvikramjeetapi.classx.co.in"
        name = "RG Vikramjeet"
        await rgvikram_txt(app, query.message, api, name)
      
    elif query.data == "vidya_bihar":     
        api = "vidyabiharapi.teachx.in"
        name = "Vidya Vihar"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "aman_sir":     
        api = "amansirenglishapi.classx.co.in"
        name = "Aman Sir English"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "nirman_ias":     
        api = "nirmaniasapi.classx.co.in"
        name = "Nirman IAS"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "permar_ssc":     
        api = "parmaracademyapi.classx.co.in"
        name = "Parmar Academy"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "neo_spark":     
        api = "neosparkapi.classx.co.in"
        name = "Neo Spark"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "md_classes":     
        api = "mdclassesapi.classx.co.in"
        name = "MD Classes"
        await appex_v5_txt(app, query.message, api, name)
      
    elif query.data == "ng_learners":     
        api = "nglearnersapi.classx.co.in"
        name = "NG Learners"
        await appex_v5_txt(app, query.message, api, name)

    elif query.data == "anilsir_iti":
        api = "anilsiritiapi.classx.co.in"
        name = "Anil Sir Iti"
        await appex_v5_txt(app, query.message, api, name) 

    elif query.data == "education_adda":
        api = "educationaddaplusapi.classx.co.in"
        name = "Education Adda Plus"
        await appex_v5_txt(app, query.message, api, name) 

    elif query.data == "achievers_acc":
        api = "achieversacademyapi.classx.co.in"
        name = "Achievers Academy"
        await appex_v5_txt(app, query.message, api, name) 

    elif query.data == "commando_acc":
        api = "commandoacademyapi.appx.co.in"
        name = "Commando Academy"
        await appex_v5_txt(app, query.message, api, name) 

    elif query.data == "neet_kakajee":
        api = "neetkakajeeapi.classx.co.in"
        name = "Neet Kaka JEE"
        await appex_v5_txt(app, query.message, api, name) 

    elif query.data == "app_exampur":
        api = "exampurapi.classx.co.in"
        name = "App Exampur"
        await appex_v2_txt(app, query.message, api, name)

    elif query.data=="classplus_":          
        await classplus_txt(app, query.message)

    elif query.data == 'ak_':
        await ak_start(client, query.message)
  
    elif query.data == 'pw2_':
        await query.message.reply_text(
            "**CHHOSE FROM BELOW **",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("Mobile No.", callback_data='mobile_'),
                    InlineKeyboardButton("Token", callback_data='token_'),
                ]]))

    elif query.data == 'mobile_':
        await pw_mobile(app, query.message)

    elif query.data == 'token_':
        await pw_token(app, query.message)
        



  

  

    elif query.data=="close_data":
        await query.message.delete()
        await query.message.reply_to_message.delete()

    elif query.data == "txt2html_":
        await show_txt2html_help(client, query.message)

    elif query.data == "converter_":
        await query.message.edit_text(
            "🔄 **File Conversion Tools**\n\n"
            "<blockquote>Convert between text and HTML formats for your extracted content.</blockquote>\n\n"
            "📝 **Text → HTML** — Turn a plain text link file into a styled HTML page\n"
            "📄 **HTML → Text** — Extract all links from an HTML file back to text",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("📝 Text → HTML", callback_data="txt2html_"),
                    InlineKeyboardButton("📄 HTML → Text", callback_data="html2txt_")
                ],
                [
                    InlineKeyboardButton("← Back", callback_data="home_")
                ]
            ])
        )

    elif query.data == "html2txt_":
        await query.message.edit_text(
            "📄 **HTML → Text Converter**\n\n"
            "<blockquote>Extract all video and PDF links from an HTML file and save them as a clean text file.</blockquote>\n\n"
            "**How to use:**\n"
            "• Send an HTML file directly to the bot, or\n"
            "• Use /html2txt along with an HTML file\n\n"
            "**Output format:** `name: url`",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("← Back", callback_data="converter_")
                ]
            ])
        )

    elif query.data == "maintainer_":
        await query.message.edit_text(
            "🚧 **Coming Soon**\n\n"
            "<blockquote>This platform is currently being integrated. Check back soon!</blockquote>",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("← Back", callback_data="manual_")
            ]])
        )
    # Coaching login handlers
    elif query.data == "utkarsh_":
    
        await handle_utk_logic(app, query.message)
 

    
    elif query.data == "pw_":
        await process_pwmax(app, query.message, query.from_user.id)
    elif query.data == "rgvikramjeet_":
        await rgvikramjeet(app, query.message)
    elif query.data == "ugcw_":
        await career_will(app, query.message)
    elif query.data == "vision_ias_":
        await scrape_vision_ias(app, query.message)
    elif query.data == "my_pathshala_":
        await my_pathshala_login(app, query.message)
    elif query.data == "khan_":
        await khan_login(app, query.message)
    elif query.data == "kdlive_":
        await kdlive(app, query.message)
    elif query.data == "iq_":
        await handle_iq_logic(app, query.message)
    elif query.data == "adda_":
        await adda_command_handler(app, query.message)
    elif query.data == "classplus_":
        await classplus_txt(app, query.message)
    elif query.data == "ak_":
        await ak_start(app, query.message)
    elif query.data == "exampur_txt":
        await exampur_txt(app, query.message)

    elif query.data == "tools_":
        await query.message.edit_text(
            "<b>Tools</b>\n\n<blockquote>Select a tool to use.</blockquote>",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("Split Video / Pdf", callback_data="split_tool_")],
                [InlineKeyboardButton("Merge TXT", callback_data="merge_tool_")],
                [InlineKeyboardButton("New Links Filter", callback_data="filter_tool_")],
                [InlineKeyboardButton("← Back", callback_data="modes_")],
            ]),
            parse_mode=ParseMode.HTML,
        )

    elif query.data == "split_tool_":
        await query.answer()
        await handle_split(app, query.message)

    elif query.data == "merge_tool_":
        await query.answer()
        await handle_merge(app, query.message)

    elif query.data == "filter_tool_":
        await query.answer()
        await handle_filter(app, query.message)

def get_alphabet_keyboard():
    """Create a keyboard with A-Z buttons in a modern style"""
    alphabet = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    keyboard = []
    row = []
    
    for letter in alphabet:
        row.append(InlineKeyboardButton(f"{letter}", callback_data=f"alpha_{letter}"))
        if len(row) == 7:  # 7 buttons per row for better layout
            keyboard.append(row)
            row = []
    
    if row:  # Add any remaining buttons
        keyboard.append(row)
    
    # Add back button
    keyboard.append([InlineKeyboardButton("← Back", callback_data="home_")])
    
    return InlineKeyboardMarkup(keyboard)

def get_apps_by_letter(letter):
    """Get apps starting with the given letter from appxapis.json"""
    try:
        with open('appxapis.json', 'r') as f:
            apps = json.load(f)
        
        # Filter apps starting with the letter
        filtered_apps = [app for app in apps if app['name'].upper().startswith(letter)]
        
        # Sort alphabetically
        filtered_apps.sort(key=lambda x: x['name'])
        
        return filtered_apps
    except Exception as e:
        print(f"Error reading appxapis.json: {e}")
        return []


def to_small_caps(text):
    normal = "abcdefghijklmnopqrstuvwxyz"
    small_caps = "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ"
    table = str.maketrans(''.join(normal), ''.join(small_caps))
    return text.lower().translate(table)


def create_app_keyboard(apps, page=0, letter=None):
    """Create a keyboard with app buttons, 40 apps per page"""
    keyboard = []
    row = []
    
    # Calculate pagination
    items_per_page = 40
    total_pages = (len(apps) + items_per_page - 1) // items_per_page
    start_idx = page * items_per_page
    end_idx = min(start_idx + items_per_page, len(apps))
    current_apps = apps[start_idx:end_idx]
    
    # Add app buttons
    for idx, app in enumerate(current_apps):
        name = app['name']
        # Clean up the name and ensure proper spacing
        styled_name = name.replace("api", "").replace("Api", "")  # Remove api/Api from name
        styled_name = ' '.join(word.capitalize() for word in styled_name.split())  # Proper capitalization

        # Create button with crown emoji and proper spacing
        button_text = f"👑 {styled_name}"
        button = InlineKeyboardButton(button_text, callback_data=f"app_{name}")
        row.append(button)
        
        
        # Always use 2 buttons per row
        if len(row) == 2:
            keyboard.append(row)
            row = []
    
    # Handle any remaining buttons in the last row
    if row:
        if len(row) == 1:
            row.append(InlineKeyboardButton(" ", callback_data="ignore"))
        keyboard.append(row)
    
    # Add navigation row
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("« Prev", callback_data=f"page_{letter}_{page-1}"))
    nav_row.append(InlineKeyboardButton("« 𝐁𝐚𝐜𝐤 »", callback_data="appxlist"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Next »", callback_data=f"page_{letter}_{page+1}"))
    keyboard.append(nav_row)
    
    return keyboard, total_pages

@app.on_callback_query(filters.regex("^ignore$"))
async def handle_ignore(client, query):
    await query.answer()

def setup(app: Client):
    """Setup the start module"""
    app.add_handler(filters.command("start"), start_command)
    app.add_handler(filters.callback_query(), handle_callback_query)
    
    # Setup message handlers for AKExtractor
    app.add_handler(filters.private & ~filters.command, ak_extractor.handle_message)

async def txt2html_command(client, message):
    await show_txt2html_help(client, message)

@app.on_message(filters.private & filters.document)
async def handle_document(client, message):
    """Handle document messages"""
    if message.document.file_name.endswith('.txt'):
        await handle_txt2html(client, message)
    elif message.document.file_name.endswith('.html'):
        await html_to_text_command(client, message)

def deobfuscate_url(encoded_url):
    """Deobfuscate URL back to original form."""
    try:
        # Double decode
        decoded = base64.b64decode(encoded_url.encode()).decode()
        decoded = base64.b64decode(decoded.encode()).decode()
        # Remove salt (first 8 characters)
        return decoded[8:]
    except:
        return encoded_url

async def fetch_url(session, url):
    """Fetch URL from API asynchronously and extract actual URL."""
    try:
        if 'api.extractor.workers.dev' in url:
            # Extract URL from the API URL if it's in the format
            url_param = re.search(r'url=([^&]+)', url)
            if url_param:
                return url_param.group(1)
            # If not in URL, try fetching from API
            async with session.get(url, timeout=10) as response:
                if response.status == 200:
                    data = await response.json()
                    if 'url' in data:
                        return data['url']
    except:
        pass
    return url

async def html_to_text_command(client: Client, message: Message):
    """Convert HTML file back to text format."""
    try:
        # Check if file is in reply or direct message
        if message.reply_to_message and message.reply_to_message.document:
            doc = message.reply_to_message.document
            is_reply = True
        elif message.document:
            doc = message.document
            is_reply = False
        else:
            await message.reply_text("Please send an HTML file or reply to one.")
            return
            
        # Check if it's an HTML file
        if not doc.file_name.endswith('.html'):
            await message.reply_text("Please send an HTML file only.")
            return
            
        # Download the file
        progress_msg = await message.reply_text("Processing HTML file...")
        if is_reply:
            file_path = await message.reply_to_message.download()
        else:
            file_path = await message.download()
        
        # Read and parse HTML
        with open(file_path, 'r', encoding='utf-8') as f:
            html_content = f.read()
            
        # Parse HTML
        soup = BeautifulSoup(html_content, 'html.parser')
        
        # Create aiohttp session for async requests
        async with aiohttp.ClientSession() as session:
            # Extract video links
            video_links = []
            tasks = []
            video_names = []
            
            for div in soup.find_all('div', class_='list-group-item'):
                onclick = div.get('onclick', '')
                if 'playVideo' in onclick:
                    encoded_url = re.search(r"playVideo\('([^']+)'\)", onclick)
                    if encoded_url:
                        url = deobfuscate_url(encoded_url.group(1))
                        name = div.find('span').text.strip()
                        if 'api.extractor.workers.dev' in url:
                            tasks.append(fetch_url(session, url))
                            video_names.append(name)
                        else:
                            # For non-API URLs, check if it contains url= parameter
                            url_param = re.search(r'url=([^&]+)', url)
                            if url_param:
                                url = url_param.group(1)
                            video_links.append((name, url))
            
            # Wait for all API requests to complete
            if tasks:
                results = await asyncio.gather(*tasks)
                for name, url in zip(video_names, results):
                    video_links.append((name, url))
                
            # Extract PDF links
            pdf_links = []
            for div in soup.find_all('div', class_='list-group-item'):
                view_btn = div.find('button', class_='view')
                if view_btn and 'viewPDF' in view_btn.get('onclick', ''):
                    encoded_url = re.search(r"viewPDF\('([^']+)'\)", view_btn['onclick'])
                    if encoded_url:
                        url = deobfuscate_url(encoded_url.group(1))
                        # Check for url= parameter
                        url_param = re.search(r'url=([^&]+)', url)
                        if url_param:
                            url = url_param.group(1)
                        name = div.find('span').text.strip()
                        pdf_links.append((name, url))
                    
            # Extract other links
            other_links = []
            for div in soup.find_all('div', class_='list-group-item'):
                link = div.find('a', onclick=True)
                if link and 'deobfuscateUrl' in link.get('onclick', ''):
                    encoded_url = re.search(r"deobfuscateUrl\('([^']+)'\)", link['onclick'])
                    if encoded_url:
                        url = deobfuscate_url(encoded_url.group(1))
                        # Check for url= parameter
                        url_param = re.search(r'url=([^&]+)', url)
                        if url_param:
                            url = url_param.group(1)
                        name = div.find('span').text.strip()
                        other_links.append((name, url))

        # Create text content
        text_content = "🎥 Videos:\n"
        for name, url in video_links:
            # URL decode the final URL
            url = requests.utils.unquote(url)
            text_content += f"{name}:{url}\n"
            
        if pdf_links:
            text_content += "\n📄 PDFs:\n"
            for name, url in pdf_links:
                url = requests.utils.unquote(url)
                text_content += f"{name}:{url}\n"
                
        if other_links:
            text_content += "\n🔗 Other Links:\n"
            for name, url in other_links:
                url = requests.utils.unquote(url)
                text_content += f"{name}:{url}\n"
                
        text_content += "\n@GodxBots"
                
        # Save as text file
        txt_path = file_path.rsplit('.', 1)[0] + '.txt'
        with open(txt_path, 'w', encoding='utf-8') as f:
            f.write(text_content)
            
        # Send the text file
        await message.reply_document(
            txt_path,
            thumb=thumb_path if thumb_path else None,
            caption="<blockquote>✅ HTML converted to text format\n🔓 All URLs have been decoded\n\n🤖 @GodxBots</blockquote>"
        )
        
        # Cleanup
        os.remove(file_path)
        os.remove(txt_path)
        await progress_msg.delete()
        
    except Exception as e:
        await message.reply_text(f"❌ Error: {str(e)}")



    

    
