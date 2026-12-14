import asyncio

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, filters
from database.crud import init_db, get_session, get_or_create_user, is_user_authorized
from ui.keyboards import main_menu, welcome_keyboard
from ui.callbacks import handle_callback_query, handle_user_message, WELCOME_TEXT, SETTINGS_TEXT
import state_manager as sm
import config

# ─── Initialize Database ───────────────────────────────────────────────────────
init_db()

# ─── Create Master UI Bot ──────────────────────────────────────────────────────
# The master bot is ONLY for the configuration UI.
# It does NOT need to be in any source or destination channels.
# Forwarding is done by the per-route bots assigned inside each route config.
app = Client(
    "master_bot",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    bot_token=config.BOT_TOKEN,
)


@app.on_message(filters.command("start") & filters.private & filters.incoming)
async def start_command(client, message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    db_session = get_session()
    try:
        get_or_create_user(db_session, user_id, message.from_user.username)
        authorized = is_user_authorized(db_session, user_id)
    finally:
        db_session.close()

    if not authorized:
        from ui.keyboards import contact_admin_keyboard
        await message.reply(
            "⚠️ **Access Denied**\n\n"
            "You are not authorized to use this bot. Please contact the admin to request access.",
            reply_markup=contact_admin_keyboard()
        )
        return

    await message.reply(
        WELCOME_TEXT,
        reply_markup=welcome_keyboard(),
    )


@app.on_message(filters.command("settings") & filters.private & filters.incoming)
async def settings_command(client, message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    db_session = get_session()
    try:
        get_or_create_user(db_session, user_id, message.from_user.username)
        authorized = is_user_authorized(db_session, user_id)
    finally:
        db_session.close()

    if not authorized:
        from ui.keyboards import contact_admin_keyboard
        await message.reply(
            "⚠️ **Access Denied**\n\n"
            "You are not authorized to use this bot. Please contact the admin to request access.",
            reply_markup=contact_admin_keyboard()
        )
        return

    is_adm = (user_id == config.ADMIN_USER_ID)
    await message.reply(
        SETTINGS_TEXT,
        reply_markup=main_menu(is_admin=is_adm),
    )


@app.on_message(filters.command("id") & filters.private & filters.incoming)
async def id_command(client, message):
    if not message.from_user:
        return
    user = message.from_user
    username_text = f"@{user.username}" if user.username else "None"
    last_name_text = f" {user.last_name}" if user.last_name else ""
    full_name = f"{user.first_name}{last_name_text}"
    
    text = (
        "👤 **Your Telegram Profile Details**\n\n"
        f"• **Name:** {full_name}\n"
        f"• **Username:** {username_text}\n"
        f"• **User ID:** `{user.id}`\n\n"
        "💡 _Tap on your User ID to copy it._"
    )
    await message.reply(text)


@app.on_message(filters.command("cancel") & filters.private & filters.incoming)
async def cancel_command(client, message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    db_session = get_session()
    try:
        authorized = is_user_authorized(db_session, user_id)
    finally:
        db_session.close()

    if not authorized:
        from ui.keyboards import contact_admin_keyboard
        await message.reply(
            "⚠️ **Access Denied**\n\n"
            "You are not authorized to use this bot. Please contact the admin to request access.",
            reply_markup=contact_admin_keyboard()
        )
        return

    await handle_user_message(client, message)


@app.on_callback_query()
async def callback_query_handler(client, callback_query):
    await handle_callback_query(client, callback_query)


# ─── Unified message handler ───────────────────────────────────────────────────
# Catches BOTH plain text AND forwarded messages from channels.
# Forwarded messages are used to add source/destination channels without typing IDs.

@app.on_message(
    filters.private
    & filters.incoming
    & ~filters.command(["start", "cancel", "settings", "id"])
)
async def message_handler(client, message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    db_session = get_session()
    try:
        authorized = is_user_authorized(db_session, user_id)
    finally:
        db_session.close()

    if not authorized:
        from ui.keyboards import contact_admin_keyboard
        await message.reply(
            "⚠️ **Access Denied**\n\n"
            "You are not authorized to use this bot. Please contact the admin to request access.",
            reply_markup=contact_admin_keyboard()
        )
        return

    await handle_user_message(client, message)


import os
from aiohttp import web

async def handle_ping(request):
    return web.Response(text="Bot is running!")

async def start_dummy_server():
    try:
        app = web.Application()
        app.router.add_get('/', handle_ping)
        app.router.add_get('/health', handle_ping)
        runner = web.AppRunner(app)
        await runner.setup()
        port = int(os.environ.get("PORT", 8080))
        site = web.TCPSite(runner, '0.0.0.0', port)
        await site.start()
        print(f"[BOT] Dummy web server listening on port {port}")
    except Exception as e:
        print(f"[BOT] Warning: Could not start dummy web server: {e}")


async def main():
    # Start the dummy web server for Render
    asyncio.create_task(start_dummy_server())
    
    await app.start()
    print("[BOT] Master Bot Started.")

    # ─── Restart Active Mappings ──────────────────────────────────────────────
    db_session = get_session()
    try:
        from database.models import Mapping
        from clients_manager import start_mapping_client
        from forwarder.catchup import catchup_source_messages
        
        active_mappings = db_session.query(Mapping).filter(Mapping.is_active == True).all()
        print(f"[BOT] Found {len(active_mappings)} active mapping(s) to restart.")
        active_source_ids = set()
        for mapping in active_mappings:
            if mapping.account:
                try:
                    await start_mapping_client(mapping, mapping.account)
                    for sl in mapping.source_links:
                        if sl.source_id:
                            active_source_ids.add(sl.source_id)
                except Exception as e:
                    print(f"[BOT] Failed to start active mapping {mapping.id}: {e}")
            else:
                print(f"[BOT] Mapping {mapping.id} ({mapping.name}) has no assigned account.")

        for src_id in active_source_ids:
            asyncio.create_task(
                catchup_source_messages(src_id, app_client=app, is_startup=True)
            )
    except Exception as ex:
        print(f"[BOT] Error starting active mappings on startup: {ex}")
    finally:
        db_session.close()

    from pyrogram import idle
    await idle()
    await app.stop()


if __name__ == "__main__":
    print("[BOT] Starting Auto Forward Master Bot...")
    loop = asyncio.get_event_loop()
    loop.run_until_complete(main())
