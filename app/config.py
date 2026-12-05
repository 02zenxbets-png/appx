import os
from os import getenv


# ------------------------------------------------
API_ID = int(os.environ.get("API_ID", "38461479"))
# ------------------------------------------------
API_HASH = os.environ.get("API_HASH","4bf88f13228c30383682a1b04efa9659")
# ------------------------------------------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
# ------------------------------------------------
BOT_USERNAME = os.environ.get("BOT_USERNAME", "@KarvaExtractorBot")
BOT_TEXT = "test extractor"
# ------------------------------------------------
OWNER_ID = int(os.environ.get("OWNER_ID", "5577377192"))
# ------------------------------------------------
# //LOG CHANNEL ID 
CHANNEL_ID = int(os.environ.get("CHANNEL_ID", "-1004236849253"))

# //FORCE_CHANNEL_ID
_channel_id2 = os.environ.get("CHANNEL_ID2", "")
CHANNEL_ID2 = int(_channel_id2) if _channel_id2.strip() else None
# ------------------------------------------------
MONGO_URL = os.environ.get("MONGO_URL", "mongodb+srv://karvabro12345:karvabro12345@cluster0.ojdtztk.mongodb.net/?appName=Cluster0")
# -----------------------------------------------
PREMIUM_LOGS = int(os.environ.get("PREMIUM_LOGS", "-1004236849253"))
# -----------------------------------------------
join = '<a href="https://t.me/Official_Ecourse_Trusted">✳️ JOIN BACKUP</a>'
# -----------------------------------------------
UNSPLASH_ACCESS_KEY = 'RabDRmuXXBobanmwwbvpP5LwoG4J8ox34y5Sstz-9jk'
# -----------------------------------------------
UNSPLASH_QUERY = 'animal baby'
# -----------------------------------------------
ADMIN_BOT_USERNAME = "karva_Owner" #without @

THUMB_URL = os.environ.get("THUMB_URL", "https://graph.org/file/51a9135396d4502e55de4-0e7a9d530656c0e484.jpg")

NT_WID_TOKEN = os.environ.get("NT_WID_TOKEN", "")
NT_WID_UID   = os.environ.get("NT_WID_UID", "4216323")




# # Bot configuration
# API_ID = int(os.environ.get("API_ID", "21157244"))
# API_HASH = os.environ.get("API_HASH", "4981c2699bd91c7db836ec8f77e5b0f0")
# BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
# BOT_USERNAME = os.environ.get("BOT_USERNAME", "Gajjubhaikaext_bot")
# OWNER_ID = int(os.environ.get("OWNER_ID", "1783306092"))
# SUDO_USERS = list(map(int, getenv("SUDO_USERS", "1783306092").split()))
# CHANNEL_ID = int(os.environ.get("CHANNEL_ID", "-1002195125473"))
# MONGO_URL = os.environ.get("MONGO_URL", "mongodb+srv://wadiro6523:08AwfhhKRdQaS1i6@cluster0.krzxuop.mongodb.net/?retryWrites=true&w=majority&appName=Cluster0")
# PREMIUM_LOGS = int(os.environ.get("PREMIUM_LOGS", "-1002195125473"))
# THUMB_URL = os.environ.get("THUMB_URL", "https://i.fbcd.co/products/original/ug-circle-logo-design-2-e84695ca2ab9a697d2b2d7c928b0bf5f12bf18e076da241815e0372c8d617915.jpg")
