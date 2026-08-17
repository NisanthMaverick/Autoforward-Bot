import os
from dotenv import load_dotenv

load_dotenv()

API_ID = int(os.getenv("API_ID", "1234567")) # Replace with valid ID
API_HASH = os.getenv("API_HASH", "your_api_hash")
BOT_TOKEN = os.getenv("BOT_TOKEN", "your_master_bot_token")
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///autoforward.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0")) # Your personal Telegram ID for restricting access
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "NisanthM2001") # Telegram username of admin without @ for profile links

