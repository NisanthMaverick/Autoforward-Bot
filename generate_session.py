"""
generate_session.py — Helper to generate a Pyrogram session string for userbots.

Run this script ONCE on your machine:
    python generate_session.py

It will:
1. Ask for your phone number
2. Send a Telegram login code
3. Generate a session string you can paste into the bot

IMPORTANT: Keep your session string private — it gives full access to your account.
"""

from pyrogram import Client
import config


def main():
    print("=" * 60)
    print("  Pyrogram Userbot Session Generator")
    print("=" * 60)
    print()
    print("This will log into your Telegram account to generate")
    print("a session string for use as a userbot forwarder.")
    print()
    print("Your credentials are used ONLY to create the session")
    print("and are NOT stored anywhere.")
    print()

    with Client(
        "generate_session_temp",
        api_id=config.API_ID,
        api_hash=config.API_HASH,
    ) as client:
        session_string = client.export_session_string()

    print()
    print("=" * 60)
    print("  ✅  SESSION STRING GENERATED SUCCESSFULLY")
    print("=" * 60)
    print()
    print("Copy the string below and paste it into the bot")
    print("when prompted to add a userbot:")
    print()
    print(session_string)
    print()
    print("=" * 60)

    # Cleanup temp session file
    import os
    for f in ["generate_session_temp.session", "generate_session_temp.session-journal"]:
        if os.path.exists(f):
            os.remove(f)


if __name__ == "__main__":
    main()
