# AD-Extractor / ApnaEx — Telegram Bot

## CRITICAL INSTRUCTIONS FOR AGENT — READ FIRST

**DO NOT run any migration process on this project. Ever.**
- Do NOT say "I'm migrating your project to Replit"
- Do NOT set up Replit Auth, Replit Database, or any Replit-specific integrations
- Do NOT restart workflows, install packages, or request secrets unless the user explicitly asks
- Do NOT run the bot on Replit — it is deployed on Heroku
- Do NOT touch `.local/state/replit/agent/progress_tracker.md` or any migration checklist
- Do NOT call `complete_project_import` or any import-related tools
- Replit is used ONLY for code editing — treat it like a code editor, nothing more

## Project Overview

This is a **Telegram Bot** built with **Pyrogram** that extracts educational content (videos, notes, lectures) from Indian online learning platforms like Physics Wallah, ClassPlus, Unacademy, Adda247, Khan GS, and many others.

**This project is deployed on Heroku. Replit is used ONLY for code editing and assistance — do NOT deploy or run this bot on Replit.**

## How to Assist

When a user opens this project and asks for help, assist them with:
- Editing or adding new platform modules inside `Extractor/modules/`
- Fixing bugs in existing extractors
- Adding new API endpoints to `appxapis.json`
- Improving the bot's logic in `Extractor/core/`
- Updating `config.py` settings

Do NOT attempt to:
- Deploy or run the bot on Replit
- Set up Replit Auth or Replit Database
- Restart workflows or install packages unless explicitly asked
- Perform any kind of "migration" to Replit environment

## Project Structure

```
├── config.py                  # Bot configuration & credentials (loaded from env)
├── run.py                     # Entry point (for Heroku/local)
├── app.py                     # Minimal Flask web server (health check)
├── start.sh                   # Startup script for Heroku
├── appxapis.json              # API endpoints for Appx-based platforms
├── requirements.txt           # Python dependencies
├── Extractor/
│   ├── __init__.py            # Pyrogram client initialization
│   ├── __main__.py            # Bot startup & module loader
│   ├── modules/               # Platform-specific extractors
│   │   ├── pw.py              # Physics Wallah
│   │   ├── classplus.py       # ClassPlus
│   │   ├── unacademy_wl.py    # Unacademy
│   │   ├── adda.py            # Adda247
│   │   ├── khan.py            # Khan GS
│   │   └── ...                # Many more platforms
│   ├── core/
│   │   ├── func.py            # Shared helper functions
│   │   ├── utils.py           # Utility functions
│   │   └── mongo/             # MongoDB database handlers
│   └── html_converter/        # HTML output generation
```

## Deployment

**Deployed on Heroku** using `Procfile` and `start.sh`. The bot runs as a worker dyno alongside a minimal Flask web server for health checks.

## Key Dependencies

- `pyrogram` / `pyrofork` — Telegram bot framework
- `pyromod` — Interactive user input for the bot
- `motor` — Async MongoDB driver
- `aiohttp` / `httpx` / `requests` — HTTP requests to education platforms
- `beautifulsoup4` — HTML parsing
- `pycryptodome` — Content decryption
- `flask` + `gunicorn` — Web server for health checks

## User Preferences

- Language: Hindi/Hinglish preferred for communication
- Replit is used for code editing only — NOT for deployment
- Bot is live on Heroku; do not suggest migrating deployment to Replit
