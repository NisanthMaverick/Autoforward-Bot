"""
callbacks.py — Full inline keyboard + text/forwarded message handler.

KEY DESIGN:
  - Main bot  = ONLY configuration UI. It does NOT need to be in any channel.
  - Route bot = The bot assigned to each route. IT reads sources and forwards to destinations.
  - Adding channels: user FORWARDS any message from the channel to the main bot.
                     No need to type channel IDs manually.
  - Adding bot tokens: validated via Telegram HTTP API (no Pyrogram client started,
                       so no startup message is sent).
"""

import asyncio
import httpx
import config
import state_manager as sm
from clients_manager import start_mapping_client, stop_mapping_client, is_mapping_running
from database.crud import (
    get_session, get_or_create_user, get_user_by_telegram_id,
    get_user_sources, get_user_destinations, get_user_accounts, get_user_mappings,
    add_source, delete_source, get_source,
    add_destination, delete_destination, get_destination,
    add_account, delete_account, get_account,
    create_mapping, get_mapping, delete_mapping,
    update_mapping_status, update_mapping_account,
    set_mapping_sources, set_mapping_destinations,
    get_mapping_source_ids, get_mapping_dest_ids,
    toggle_filter_field, update_whitelist, update_blacklist,
    toggle_doc_type, get_filter, update_remove_words,
    is_user_authorized, get_all_users,
    get_all_mappings, update_mapping_last_link,
    get_all_sources, get_all_destinations, update_source_last_link,
    update_webseries_config, get_setting, set_setting, toggle_webseries_quality,
    get_mapping_header_styles, toggle_webseries_header_style, clear_webseries_header_styles,
)
from ui.keyboards import (
    main_menu, manage_sources_menu, source_item_menu,
    manage_destinations_menu, dest_item_menu,
    manage_accounts_menu, account_item_menu,
    manage_mappings_menu, edit_mapping_menu, mapping_settings_menu,
    route_config_type_menu, webseries_mappings_menu, ws_qualities_menu,
    ws_wait_menu,
    SUPPORTED_HEADER_STYLES, ws_header_styles_menu,
    select_sources_menu, select_dests_menu, select_account_menu,
    filters_menu, doc_types_menu, word_list_menu,
    confirm_delete_menu, welcome_keyboard,
    caption_settings_menu, remove_words_menu,
    admin_access_menu, contact_admin_keyboard, status_keyboard, admin_controls_menu,
    log_channel_menu,
    forward_dashboard_menu, forward_dashboard_detail_menu,
    forward_live_sync_menu, forward_paused_sync_menu,
    forward_mismatch_menu,
)
from forwarder.webseries import (
    DEFAULT_HEADER_TEMPLATE,
    extract_series_name_from_message,
    get_webseries_wait_status,
    force_upload_webseries_buffer,
    dismiss_webseries_buffer,
    extend_webseries_wait,
)
from forwarder.logger import send_log_message
from forwarder.catchup import (
    parse_message_link,
    catchup_source_messages,
    format_live_sync_text,
    request_pause_catchup,
    get_catchup_job,
)



# ─── HELPERS ──────────────────────────────────────────────────────────────────

def _is_authorized(user_id: int) -> bool:
    db = get_session()
    try:
        return is_user_authorized(db, user_id)
    finally:
        db.close()



def _format_ws_wait_text(mapping, wait_status: dict | None = None) -> str:
    wait_hrs = getattr(mapping, "quality_wait_hours", 2)
    wait_str = f"{wait_hrs}h" if wait_hrs > 0 else "Off (Immediate 15s)"
    notify_on = getattr(mapping, "wait_notify_enabled", True)
    notify_mins = getattr(mapping, "wait_notify_interval_mins", 60) or 60
    n_int_str = f"{notify_mins // 60}h" if notify_mins % 60 == 0 else f"{notify_mins}m"
    q_list = getattr(mapping, "allowed_qualities", None) or []
    q_str = ", ".join(q_list) if q_list else "All (Tip: select target qualities in 🎞️ Qualities)"

    buf_block = ""
    if wait_status:
        counts_str = ", ".join(f"{q} ({c})" for q, c in wait_status["counts"].items())
        mins_el = int(wait_status["elapsed_secs"] // 60)
        buf_block = (
            f"\n📦 **Currently Waiting:** `{wait_status['total_files']} files` ({counts_str})\n"
            f"⏱️ **Elapsed:** `{mins_el}m`\n"
        )

    return (
        f"⏳ **Webseries Quality Wait & Notifications**\n\n"
        f"When a higher quality (e.g. `720p` or `1080p`) arrives before lower qualities (e.g. `480p`), "
        f"the bot waits until **all selected qualities** arrive, then uploads them in ascending order.\n\n"
        f"• **Max Wait Time:** `{wait_str}`\n"
        f"• **Target Qualities:** `{q_str}`\n"
        f"• **Admin Notifications:** `{'ON' if notify_on else 'OFF'}`\n"
        f"• **Notify Interval:** `Every {n_int_str}`\n"
        f"{buf_block}"
    )


def _format_mapping_text(mapping) -> str:
    status  = "🟢 ACTIVE" if mapping.is_active else "🔴 INACTIVE"
    running = " (Forwarding ON)" if is_mapping_running(mapping.id) else ""

    destinations = mapping.destination_links
    if destinations:
        dst_names = [dl.destination.title or str(dl.destination.chat_id) for dl in destinations]
        dst_text  = ", ".join(dst_names[:2])
        if len(dst_names) > 2:
            dst_text += f" (+{len(dst_names)-2} more)"
    else:
        dst_text = "Not configured"

    sources = mapping.source_links
    if sources:
        src_names = [sl.source.title or str(sl.source.chat_id) for sl in sources]
        src_text  = ", ".join(src_names[:2])
        if len(src_names) > 2:
            src_text += f" (+{len(src_names)-2} more)"
    else:
        src_text = "Not configured"

    if mapping.account:
        name = mapping.account.name
        if name.startswith('@'):
            clean_name = name.lstrip('@')
            bot_text = f"[{clean_name}](https://t.me/{clean_name})"
        else:
            bot_text = f"`{name}`"
    else:
        bot_text = "`Not configured`"

    delay_text = "Instant (0s)" if mapping.delay == 0 else f"{mapping.delay}s"

    caption_preview = "Keep Original"
    strip_status = "OFF"
    rem_words_count = 0
    if mapping.filters:
        if mapping.filters.custom_caption:
            caption_preview = mapping.filters.custom_caption.replace("\n", " ")
            if len(caption_preview) > 30:
                caption_preview = caption_preview[:27] + "..."
        if getattr(mapping.filters, "remove_mentions", False):
            strip_status = "ON"
        rem_words_count = len(getattr(mapping.filters, "remove_words", []))

    cap_settings_summary = f"Custom: `{caption_preview}` | Strip @: `{strip_status}`"
    if rem_words_count > 0:
        cap_settings_summary += f" | Remove Words: `{rem_words_count}`"

    ws_block = ""
    if getattr(mapping, "route_type", "normal") == "webseries":
        s_name = mapping.series_name or "Not Set"
        s_year = mapping.series_year or "Auto"
        ls = getattr(mapping, "last_season", 0) or 0
        le = getattr(mapping, "last_episode", 0) or 0
        ep_str = f"S{ls:02d}E{le:02d}" if le > 0 else "None (0)"
        emoji_str = "Set ✅" if mapping.end_emoji else "None"
        batch_sz = getattr(mapping, "batch_size", 4) or 4
        h_styles = get_mapping_header_styles(mapping)
        style_names = {k: lbl.split(" ", 1)[1] for k, lbl in SUPPORTED_HEADER_STYLES}
        styles_str = ", ".join(style_names.get(s, s) for s in h_styles) if h_styles else "Plain (None)"
        tag_str = "ON" if (mapping.filters and getattr(mapping.filters, "forward_tag", True)) else "OFF"
        hdr_fmt = "Custom" if getattr(mapping, "header_template", None) else "Default"
        q_list = getattr(mapping, "allowed_qualities", None) or []
        q_str = ", ".join(q_list) if q_list else "All"
        wait_hrs = getattr(mapping, "quality_wait_hours", 2)
        wait_str = f"{wait_hrs}h" if wait_hrs > 0 else "Off (15s)"
        notify_on = getattr(mapping, "wait_notify_enabled", True)
        notify_mins = getattr(mapping, "wait_notify_interval_mins", 60) or 60
        n_int_str = f"{notify_mins // 60}h" if notify_mins % 60 == 0 else f"{notify_mins}m"
        notify_str = f"ON (every {n_int_str})" if notify_on else "OFF"
        ws_block = (
            f"\n📺 **Webseries Settings:**\n"
            f"   • **Series Name:** `{s_name}` | **Year:** `{s_year}`\n"
            f"   • **Last Episode:** `{ep_str}` | **Weekly Eps:** `{batch_sz}`\n"
            f"   • **Qualities:** `{q_str}` | **Header:** `{hdr_fmt}`\n"
            f"   • **Quality Wait:** `{wait_str}` | **Wait Notify:** `{notify_str}`\n"
            f"   • **Header Style:** `{styles_str}` | **Forward Tag:** `{tag_str}`\n"
            f"   • **End Sticker:** `{emoji_str}`\n"
        )

    return (
        f"⚙️ **ROUTE CONFIGURATION**\n\n"
        f"📌 **Route Name:** `{mapping.name}`\n"
        f"⚡ **Status:** {status}{running}\n"
        f"📥 **Sources:** `{src_text}`\n"
        f"📤 **Destinations:** `{dst_text}`\n"
        f"🤖 **Forwarding Bot:** {bot_text}\n"
        f"⏱️ **Delay:** `{delay_text}`\n"
        f"✍️ **Caption Settings:** {cap_settings_summary}\n"
        f"{ws_block}\n"
        f"✨ _New messages from sources will be forwarded to destinations after the specified delay._"
    )


def _format_forward_dashboard_text(sources, destinations) -> str:
    total_files = sum((d.forwarded_count or 0) for d in destinations)
    total_processed = sum((s.processed_count or 0) for s in sources)

    lines = [
        "📈 **FORWARD DASHBOARD**",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"📦 **Total Files Forwarded:** `{total_files}`",
        f"📨 **Total Source Messages Processed:** `{total_processed}`\n",
    ]

    lines.append("📤 **TARGET-WISE FORWARD STATS**")
    if destinations:
        for d in destinations:
            d_name = d.title or str(d.chat_id)
            lines.append(f"• **{d_name}:** `{d.forwarded_count or 0}` file(s)")
    else:
        lines.append("_No target channels configured yet._")

    lines.append("\n📡 **SOURCE CHANNELS (LAST PROCESSED LINK)**")
    if sources:
        for s in sources:
            s_name = s.title or str(s.chat_id)
            p_count = s.processed_count or 0
            link_str = s.last_processed_link if s.last_processed_link else "⚠️ Warning: Empty (Not Set)"
            lines.append(
                f"• **{s_name}** (`{p_count}` processed)\n"
                f"  🔗 Last Link: {link_str}"
            )
    else:
        lines.append("_No source channels configured yet._")

    lines.append("\n💡 _Select a Source channel below to set its Last Message Link or forward missed files._")
    return "\n".join(lines)


def _format_forward_dashboard_detail(source) -> str:
    s_name = source.title or str(source.chat_id)
    p_count = source.processed_count or 0
    link_str = source.last_processed_link if source.last_processed_link else "⚠️ Warning: Empty (Not Set)"
    last_at = source.last_processed_at or "Never"

    target_lines = []
    seen_dests = set()
    for sl in source.mapping_links:
        m = sl.mapping
        if not m:
            continue
        for dl in m.destination_links:
            d = dl.destination
            if d and d.id not in seen_dests:
                seen_dests.add(d.id)
                d_name = d.title or str(d.chat_id)
                status = "🟢" if m.is_active else "🔴"
                target_lines.append(f"• {status} **{d_name}:** `{d.forwarded_count or 0}` file(s) _(via {m.name})_")

    targets_block = "\n".join(target_lines) if target_lines else "_No target channels linked to this source._"

    return (
        f"📡 **SOURCE FORWARD DETAILS**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📥 **Source Channel:** `{s_name}`\n"
        f"📨 **Messages Processed:** `{p_count}`\n"
        f"🕒 **Last Processed At:** `{last_at}`\n"
        f"🔗 **Last Processed Source Link:**\n{link_str}\n\n"
        f"📤 **Linked Targets:**\n{targets_block}\n\n"
        f"💡 _This link updates dynamically as the bot processes new files. You can also modify it or forward missed files from downtime._"
    )


# ─── NAVIGATION GUIDANCE TEXTS ────────────────────────────────────────────────

WELCOME_TEXT = (
    "🚀 **Auto Forward Master Bot** 🚀\n\n"
    "Welcome! This bot helps you auto-forward messages from multiple source channels/groups "
    "to multiple destination channels/groups in real time. ⚡\n\n"
    "Tap **⚙️ Settings Menu** below to get started! 👇"
)

SETTINGS_TEXT = (
    "🔧 **Bot Configuration Menu**\n\n"
    "Use the options below to configure and customize your auto-forwarding setups:\n\n"
    "📥 **Source Channels** — Manage channels you forward messages FROM.\n"
    "📤 **Destination Channels** — Manage channels you forward messages TO.\n"
    "🤖 **Bots / Userbots** — Configure forwarding accounts.\n"
    "🔄 **Map Source & Destination** — Link sources to destinations and activate routes.\n\n"
    "💡 _Need help? Click the Back button below to read the quickstart guide._"
)


# ─── MAIN CALLBACK DISPATCHER ─────────────────────────────────────────────────

from pyrogram.errors import MessageNotModified

async def handle_callback_query(client, callback_query):
    try:
        await _handle_callback_query(client, callback_query)
    except MessageNotModified:
        try:
            await callback_query.answer()
        except:
            pass

async def _handle_callback_query(client, callback_query):
    data    = callback_query.data
    user_id = callback_query.from_user.id

    if not _is_authorized(user_id):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    db = get_session()
    try:
        db_user = get_or_create_user(db, user_id, callback_query.from_user.username)

        # ── MAIN MENU ──────────────────────────────────────────────────────────
        if data == "main_menu":
            sm.clear_state(user_id)
            is_adm = (user_id == config.ADMIN_USER_ID)
            await callback_query.message.edit_text(
                SETTINGS_TEXT,
                reply_markup=main_menu(is_admin=is_adm)
            )

        elif data == "welcome_menu":
            sm.clear_state(user_id)
            await callback_query.message.edit_text(
                WELCOME_TEXT,
                reply_markup=welcome_keyboard()
            )

        elif data == "admin_controls":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can access this panel.", show_alert=True)
                return
            await callback_query.message.edit_text(
                "🛠️ **Admin Controls & Tools**\n\n"
                "Manage administrative tasks, monitor system status, and broadcast messages to users.",
                reply_markup=admin_controls_menu()
            )

        elif data == "bot_status":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can view status.", show_alert=True)
                return
            
            from database.models import User, Mapping
            import os
            import platform
            from sqlalchemy import text
            
            # Database Engine & Service Provider
            db_type = "SQLite" if config.DATABASE_URL.startswith("sqlite") else "PostgreSQL"
            if config.DATABASE_URL.startswith("sqlite"):
                db_service = "Local SQLite File"
            elif "neon.tech" in config.DATABASE_URL:
                db_service = "Neon DB"
            else:
                db_service = "Remote PostgreSQL"
                
            # DB Storage / Size / Limit percentage
            db_size_bytes = 0
            db_limit_bytes = 3 * 1024 * 1024 * 1024 # 3 GB default for Neon DB free tier
            
            if config.DATABASE_URL.startswith("sqlite"):
                db_path = config.DATABASE_URL.replace("sqlite:///", "")
                if not db_path or db_path.strip() == "":
                    db_path = "autoforward.db"
                try:
                    if os.path.exists(db_path):
                        db_size_bytes = os.path.getsize(db_path)
                except Exception as e:
                    print(f"[Status] Error reading SQLite size: {e}")
                db_limit_bytes = 100 * 1024 * 1024 # 100 MB limit threshold for SQLite UI display
            else:
                try:
                    res = db.execute(text("SELECT pg_database_size(current_database());")).fetchone()
                    db_size_bytes = res[0] if res else 0
                except Exception as e:
                    print(f"[Status] Error reading PG size: {e}")
            
            # Helper to format sizes cleanly
            def format_bytes(b_val):
                if b_val < 1024:
                    return f"{b_val} B"
                elif b_val < 1024 * 1024:
                    return f"{b_val / 1024:.2f} KB"
                elif b_val < 1024 * 1024 * 1024:
                    return f"{b_val / (1024 * 1024):.2f} MB"
                else:
                    return f"{b_val / (1024 * 1024 * 1024):.2f} GB"
                    
            db_size_str = format_bytes(db_size_bytes)
            db_limit_str = format_bytes(db_limit_bytes)
            
            percentage = (db_size_bytes / db_limit_bytes) * 100 if db_limit_bytes > 0 else 0
            if percentage > 100:
                percentage = 100.0
                
            # Progress bar for database storage
            bar_len = 10
            filled_len = int(round(bar_len * percentage / 100))
            if db_size_bytes > 0 and filled_len == 0:
                filled_len = 1
            bar = '■' * filled_len + '□' * (bar_len - filled_len)

            total_users = len(get_all_users(db))
            authorized_users_count = db.query(User).filter(User.is_authorized == True).count()
            total_routes = len(get_user_mappings(db, db_user.id))
            active_routes = db.query(Mapping).filter(Mapping.is_active == True).count()
            
            from clients_manager import _active_clients
            running_clients_count = len(_active_clients)
            
            if "RENDER" in os.environ:
                deploy_server = "Render Cloud"
            else:
                deploy_server = f"Self-Hosted"
                
            status_text = (
                "📊 **SYSTEM STATUS REPORT**\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "🗄️ **DATABASE STATUS**\n"
                f"• **Engine:** `{db_type}`\n"
                f"• **Service:** `{db_service}`\n"
                f"• **Storage Size:** `{db_size_str} / {db_limit_str}`\n"
                f"• **Usage Limit:** `[{bar}] {percentage:.2f}%`\n"
                "• **State:** `Healthy 🟢`\n\n"
                "👥 **USER & ROUTE STATS**\n"
                f"• **Registered Users:** `{total_users}`\n"
                f"• **Authorized Users:** `{authorized_users_count}`\n"
                f"• **Forwarding Routes:** `{total_routes} Configured ({active_routes} Active)`\n"
                f"• **Active Processes:** `{running_clients_count} Running Forwarders`\n\n"
                "🖥️ **SERVER ENVIRONMENT**\n"
                f"• **Host Platform:** `{deploy_server}`\n"
                f"• **Operating System:** `{platform.system()} {platform.release()}`\n"
                "• **Status:** `Online 🟢`\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "✨ _Everything is running normally._"
            )
            
            await callback_query.message.edit_text(
                status_text,
                reply_markup=status_keyboard()
            )

        elif data == "admin_access":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can access this panel.", show_alert=True)
                return
            
            users = get_all_users(db)
            auth_list = []
            for u in users:
                if u.is_authorized:
                    username_display = f"@{u.username}" if u.username else "No Username"
                    role = " (Admin)" if u.telegram_id == config.ADMIN_USER_ID else ""
                    auth_list.append(f"• `{u.telegram_id}` — {username_display}{role}")
            
            auth_list_str = "\n".join(auth_list) if auth_list else "_No users authorized yet._"
            
            await callback_query.message.edit_text(
                "👥 **Admin User Access Panel**\n\n"
                "Here is the list of currently authorized users who can configure the bot:\n\n"
                f"{auth_list_str}\n\n"
                "Choose an action below to manage access:",
                reply_markup=admin_access_menu()
            )

        elif data == "admin_add_auth":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Unauthorized", show_alert=True)
                return
            sm.set_state(user_id, sm.STATE_ADMIN_ADD_AUTH, {
                "prompt_msg_id": callback_query.message.id
            })
            await callback_query.message.edit_text(
                "👥 **Authorize New User**\n\n"
                "Please send me the **Telegram User ID** (a number) of the user you want to authorize.\n\n"
                "💡 _The user can get their Telegram ID by sending the /id command to this bot._\n\n"
                "Send /cancel to go back."
            )

        elif data == "admin_revoke_auth":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Unauthorized", show_alert=True)
                return
            sm.set_state(user_id, sm.STATE_ADMIN_REVOKE_AUTH, {
                "prompt_msg_id": callback_query.message.id
            })
            await callback_query.message.edit_text(
                "👥 **Revoke User Authorization**\n\n"
                "Please send me the **Telegram User ID** (a number) of the user whose access you want to revoke.\n\n"
                "Send /cancel to go back."
            )

        elif data == "broadcast_message":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can broadcast.", show_alert=True)
                return
            sm.set_state(user_id, sm.STATE_ADMIN_BROADCAST, {
                "prompt_msg_id": callback_query.message.id
            })
            await callback_query.message.edit_text(
                "📢 **Broadcast Message**\n\n"
                "Please send the message you want to broadcast to **all users** in the database.\n"
                "You can send text, formatting, links, photos, videos, or files. The bot will clone it exactly.\n\n"
                "Send /cancel to go back."
            )

        elif data == "admin_log_channel":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can configure the Log Channel.", show_alert=True)
                return
            log_id = get_setting(db, "log_channel_id")
            log_title = get_setting(db, "log_channel_title") or log_id
            status_str = f"`{log_title}` (`{log_id}`)" if log_id else "Not Configured"
            await callback_query.message.edit_text(
                "📋 **Log Channel Configuration**\n\n"
                f"📍 **Current Log Channel:** {status_str}\n\n"
                "Any route changes, settings updates, or Webseries uploads will be logged to this channel.",
                reply_markup=log_channel_menu(bool(log_id))
            )

        elif data == "admin_set_log_channel":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Unauthorized", show_alert=True)
                return
            sm.set_state(user_id, sm.STATE_SET_LOG_CHANNEL, {
                "prompt_msg_id": callback_query.message.id
            })
            await callback_query.message.edit_text(
                "📋 **Set Log Channel**\n\n"
                "Forward any message from your **Log Channel** here, OR send its Channel ID (e.g. `-1001234567890`).\n"
                "_(Make sure this Master Bot is an admin in the Log Channel!)_\n\n"
                "Send /cancel to go back."
            )

        elif data == "admin_clear_log_channel":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Unauthorized", show_alert=True)
                return
            set_setting(db, "log_channel_id", None)
            set_setting(db, "log_channel_title", None)
            await callback_query.message.edit_text(
                "🗑️ **Log Channel Removed**\n\n"
                "📋 **Log Channel Configuration**\n\n"
                "📍 **Current Log Channel:** Not Configured",
                reply_markup=log_channel_menu(False)
            )

        elif data == "forward_dashboard":
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can access the Forward Dashboard.", show_alert=True)
                return
            sources = get_all_sources(db)
            destinations = get_all_destinations(db)
            await callback_query.message.edit_text(
                _format_forward_dashboard_text(sources, destinations),
                reply_markup=forward_dashboard_menu(sources),
                disable_web_page_preview=True,
            )

        elif data.startswith("fwd_dash_src_"):
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can access this.", show_alert=True)
                return
            source_id = int(data.split("_")[3])
            source = get_source(db, source_id)
            if not source:
                await callback_query.answer("Source channel not found.", show_alert=True)
                return
            await callback_query.message.edit_text(
                _format_forward_dashboard_detail(source),
                reply_markup=forward_dashboard_detail_menu(source.id),
                disable_web_page_preview=True,
            )

        elif data.startswith("fwd_set_src_link_"):
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can update this.", show_alert=True)
                return
            source_id = int(data.split("_")[4])
            source = get_source(db, source_id)
            if not source:
                await callback_query.answer("Source channel not found.", show_alert=True)
                return
            sm.set_state(user_id, sm.STATE_SET_LAST_LINK, {
                "source_id": source_id,
                "prompt_msg_id": callback_query.message.id,
            })
            current = source.last_processed_link or "Empty"
            s_name = source.title or str(source.chat_id)
            await callback_query.message.edit_text(
                f"🔗 **Set / Update Last Source Message Link**\n\n"
                f"📥 **Source Channel:** `{s_name}`\n"
                f"📍 **Current Link:** `{current}`\n\n"
                f"Send the **Telegram message link from this Source Channel** "
                f"(e.g. `https://t.me/c/1234567890/100` or `https://t.me/channel/100`), "
                f"or **forward a message from this Source Channel** directly here.\n\n"
                f"_The bot will identify all new messages after this link and forward them to your targets based on your route filters._\n\n"
                f"Send /cancel to go back.",
                disable_web_page_preview=True,
            )

        elif data.startswith(("fwd_catchup_src_", "fwd_force_catchup_src_")):
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can trigger catch-up.", show_alert=True)
                return
            is_force = data.startswith("fwd_force_catchup_src_")
            source_id = int(data.split("_")[4 if is_force else 3])
            source = get_source(db, source_id)
            if not source:
                await callback_query.answer("Source channel not found.", show_alert=True)
                return
            if not source.last_processed_link:
                await callback_query.answer("⚠️ Last source message link is empty! Please set it first.", show_alert=True)
                return

            active_job = get_catchup_job(source_id)
            if active_job and active_job.get("status") == "running":
                await callback_query.answer("🔄 Sync is already running!", show_alert=False)
                await callback_query.message.edit_text(
                    format_live_sync_text(active_job),
                    reply_markup=forward_live_sync_menu(source_id),
                    disable_web_page_preview=True,
                )
                return

            s_name = source.title or str(source.chat_id)
            await callback_query.answer("▶️ Starting live sync...", show_alert=False)
            status_msg = callback_query.message
            await status_msg.edit_text(
                f"🔄 **Starting Old / Missed Files Sync...**\n\n"
                f"📥 **Source Channel:** `{s_name}`\n"
                f"🔗 **Starting after:** {source.last_processed_link}\n\n"
                f"_Scanning for missed messages..._",
                reply_markup=forward_live_sync_menu(source_id),
                disable_web_page_preview=True,
            )

            async def _run_live_catchup():
                async def _on_prog(job_snap):
                    try:
                        if job_snap.get("status") == "paused":
                            await status_msg.edit_text(
                                format_live_sync_text(job_snap),
                                reply_markup=forward_paused_sync_menu(source_id),
                                disable_web_page_preview=True,
                            )
                        else:
                            await status_msg.edit_text(
                                format_live_sync_text(job_snap),
                                reply_markup=forward_live_sync_menu(source_id),
                                disable_web_page_preview=True,
                            )
                    except Exception:
                        pass

                res = await catchup_source_messages(
                    source_id,
                    app_client=client,
                    is_startup=False,
                    on_progress=_on_prog,
                    skip_target_check=is_force,
                )
                db2 = get_session()
                try:
                    fresh_src = get_source(db2, source_id)
                    if res.get("status") == "target_mismatch":
                        await status_msg.edit_text(
                            f"⚠️ **Source & Target Last Message Mismatch!**\n\n"
                            f"📡 **Source:** `{res.get('source_title')}`\n"
                            f"   • Last Link File: `{res.get('src_label')}`\n"
                            f"📤 **Target:** `{res.get('dest_title')}`\n"
                            f"   • Target Last File: `{res.get('dst_label')}`\n\n"
                            f"Please update the **Last Source Message Link** to sync properly, or click **Force Sync Anyway**.",
                            reply_markup=forward_mismatch_menu(source_id),
                            disable_web_page_preview=True,
                        )
                        return
                    elif res.get("status") == "paused":
                        banner = (
                            f"⏸️ **Sync Paused!**\n"
                            f"• **Processed:** `{res.get('processed', 0)}` | "
                            f"**Remaining:** `{res.get('remaining', 0)}`\n"
                            f"• **Forwarded:** `{res.get('forwarded', 0)}` file(s)\n\n"
                        )
                        markup = forward_paused_sync_menu(source_id)
                    elif res.get("status") == "ok":
                        t_lines = [
                            f"   • **{k}:** `{v}` file(s)"
                            for k, v in (res.get("target_counts") or {}).items()
                        ]
                        t_block = "\n".join(t_lines) if t_lines else "   _None_"
                        banner = (
                            f"✅ **Old Files Synced!**\n"
                            f"• **Processed:** `{res.get('processed', 0)}` message(s)\n"
                            f"• **Forwarded:** `{res.get('forwarded', 0)}` file(s)\n"
                            f"• **Targets:**\n{t_block}\n\n"
                        )
                        markup = forward_dashboard_detail_menu(source_id)
                    else:
                        banner = f"⚠️ **Sync Note:** {res.get('error', 'Unknown error')}\n\n"
                        markup = forward_dashboard_detail_menu(source_id)

                    if fresh_src:
                        await status_msg.edit_text(
                            banner + _format_forward_dashboard_detail(fresh_src),
                            reply_markup=markup,
                            disable_web_page_preview=True,
                        )
                except Exception as ex:
                    print(f"[LiveCatchup] Final UI update error: {ex}")
                finally:
                    db2.close()

            asyncio.create_task(_run_live_catchup())

        elif data.startswith("fwd_pause_src_"):
            if user_id != config.ADMIN_USER_ID:
                await callback_query.answer("Only the admin can pause sync.", show_alert=True)
                return
            source_id = int(data.split("_")[3])
            if request_pause_catchup(source_id):
                await callback_query.answer("⏸️ Pausing after current message...", show_alert=False)
            else:
                await callback_query.answer("No active sync running for this source.", show_alert=True)


        # ── SOURCES ────────────────────────────────────────────────────────────
        elif data == "manage_sources":
            sm.clear_state(user_id)
            sources = get_user_sources(db, db_user.id)
            await callback_query.message.edit_text(
                f"**Source Channels** — {len(sources)} added\n\n"
                "Select a source to remove it, or add a new one.",
                reply_markup=manage_sources_menu(sources)
            )

        elif data == "add_source":
            sm.set_state(user_id, sm.STATE_ADD_SOURCE, {
                "db_user_id": db_user.id,
                "prompt_msg_id": callback_query.message.id
            })
            await callback_query.message.edit_text(
                "**Add Source Channel**\n\n"
                "**Forward any message** from the source channel to me here.\n\n"
                "The bot assigned to this route must be a **member** of the source channel "
                "(admin not required for public channels).\n\n"
                "Send /cancel to go back."
            )

        elif data.startswith("view_src_"):
            source_id = int(data.split("_")[2])
            src = get_source(db, source_id)
            if src:
                label = src.title or str(src.chat_id)
                await callback_query.message.edit_text(
                    f"**Source: {label}**\n`ID: {src.chat_id}`",
                    reply_markup=source_item_menu(source_id)
                )

        elif data.startswith("confirm_del_src_"):
            source_id = int(data.split("_")[3])
            src   = get_source(db, source_id)
            label = (src.title or str(src.chat_id)) if src else "Unknown"
            await callback_query.message.edit_text(
                f"Are you sure you want to remove source **{label}**?\n"
                "This will also remove it from all route configurations.",
                reply_markup=confirm_delete_menu(f"do_del_src_{source_id}", "manage_sources")
            )

        elif data.startswith("do_del_src_"):
            source_id = int(data.split("_")[3])
            delete_source(db, source_id)
            sources = get_user_sources(db, db_user.id)
            await callback_query.message.edit_text(
                f"Source deleted.\n\n**Source Channels** — {len(sources)} remaining",
                reply_markup=manage_sources_menu(sources)
            )

        # ── DESTINATIONS ───────────────────────────────────────────────────────
        elif data == "manage_destinations":
            sm.clear_state(user_id)
            dests = get_user_destinations(db, db_user.id)
            await callback_query.message.edit_text(
                f"**Destination Channels** — {len(dests)} added\n\n"
                "Select a destination to remove it, or add a new one.",
                reply_markup=manage_destinations_menu(dests)
            )

        elif data == "add_destination":
            sm.set_state(user_id, sm.STATE_ADD_DEST, {
                "db_user_id": db_user.id,
                "prompt_msg_id": callback_query.message.id
            })
            await callback_query.message.edit_text(
                "**Add Destination Channel**\n\n"
                "**Forward any message** from the destination channel to me here.\n\n"
                "The bot assigned to this route must be an **admin** in the destination channel "
                "with 'Post Messages' permission.\n\n"
                "Send /cancel to go back."
            )

        elif data.startswith("view_dst_"):
            dest_id = int(data.split("_")[2])
            dst = get_destination(db, dest_id)
            if dst:
                label = dst.title or str(dst.chat_id)
                await callback_query.message.edit_text(
                    f"**Destination: {label}**\n`ID: {dst.chat_id}`",
                    reply_markup=dest_item_menu(dest_id)
                )

        elif data.startswith("confirm_del_dst_"):
            dest_id = int(data.split("_")[3])
            dst   = get_destination(db, dest_id)
            label = (dst.title or str(dst.chat_id)) if dst else "Unknown"
            await callback_query.message.edit_text(
                f"Are you sure you want to remove destination **{label}**?",
                reply_markup=confirm_delete_menu(f"do_del_dst_{dest_id}", "manage_destinations")
            )

        elif data.startswith("do_del_dst_"):
            dest_id = int(data.split("_")[3])
            delete_destination(db, dest_id)
            dests = get_user_destinations(db, db_user.id)
            await callback_query.message.edit_text(
                f"Destination deleted.\n\n**Destinations** — {len(dests)} remaining",
                reply_markup=manage_destinations_menu(dests)
            )

        # ── ACCOUNTS ───────────────────────────────────────────────────────────
        elif data == "manage_accounts":
            sm.clear_state(user_id)
            accounts = get_user_accounts(db, db_user.id)
            await callback_query.message.edit_text(
                f"**Bots / Userbots** — {len(accounts)} connected\n\n"
                "These are the bots/userbots that will do the actual forwarding.\n"
                "Select one to remove it, or add a new one.",
                reply_markup=manage_accounts_menu(accounts)
            )

        elif data == "add_account_bot":
            sm.set_state(user_id, sm.STATE_ADD_BOT_TOKEN, {
                "db_user_id": db_user.id,
                "prompt_msg_id": callback_query.message.id
            })
            await callback_query.message.edit_text(
                "**Add Forwarding Bot**\n\n"
                "Send me the **Bot Token** of the bot that will do the forwarding.\n"
                "Get it from @BotFather.\n\n"
                "Format: `1234567890:AAHxxxxxxxx`\n\n"
                "This bot must be:\n"
                "  - A **member** of all source channels\n"
                "  - An **admin** in all destination channels\n\n"
                "Send /cancel to go back."
            )

        elif data == "add_account_user":
            sm.set_state(user_id, sm.STATE_ADD_USERBOT_SESSION, {
                "db_user_id": db_user.id,
                "prompt_msg_id": callback_query.message.id
            })
            await callback_query.message.edit_text(
                "**Add Userbot Session**\n\n"
                "Send me the **Pyrogram session string** for the userbot.\n"
                "Generate one by running `generate_session.py` on your machine.\n\n"
                "Send /cancel to go back."
            )

        elif data.startswith("view_acc_"):
            account_id = int(data.split("_")[2])
            acc = get_account(db, account_id)
            if acc:
                kind = "Bot" if acc.is_bot else "Userbot"
                await callback_query.message.edit_text(
                    f"**{kind}: {acc.name}**\n\n"
                    f"Test if this {kind.lower()} is connected and can send messages by tapping the button below.",
                    reply_markup=account_item_menu(account_id)
                )

        elif data.startswith("confirm_del_acc_"):
            account_id = int(data.split("_")[3])
            acc   = get_account(db, account_id)
            label = acc.name if acc else "Unknown"
            await callback_query.message.edit_text(
                f"Remove account **{label}**? This will unassign it from any routes using it.",
                reply_markup=confirm_delete_menu(f"do_del_acc_{account_id}", "manage_accounts")
            )

        elif data.startswith("do_del_acc_"):
            account_id = int(data.split("_")[3])
            delete_account(db, account_id)
            accounts = get_user_accounts(db, db_user.id)
            await callback_query.message.edit_text(
                f"Account removed.\n\n**Accounts** — {len(accounts)} remaining",
                reply_markup=manage_accounts_menu(accounts)
            )

        elif data.startswith("test_acc_"):
            account_id = int(data.split("_")[2])
            acc = get_account(db, account_id)
            if not acc:
                await callback_query.answer("Account not found.", show_alert=True)
                return

            await callback_query.answer("Testing connection...", show_alert=False)
            
            # Temporary status message
            await callback_query.message.edit_text(
                f"⚡ **Testing connection for {acc.name}...**\n"
                f"Attempting to send a test message to you...",
                reply_markup=None
            )
            
            try:
                from clients_manager import send_test_message
                await send_test_message(acc, user_id)
                
                await callback_query.message.edit_text(
                    f"✅ **Test Connection Successful!**\n\n"
                    f"A test message was successfully sent to you from **{acc.name}**.\n\n"
                    f"If you did not receive it, make sure you have started/unblocked "
                    f"the bot (**{acc.name}**) by sending /start to it first.",
                    reply_markup=account_item_menu(account_id)
                )
            except Exception as e:
                await callback_query.message.edit_text(
                    f"❌ **Test Connection Failed**\n\n"
                    f"Error: `{str(e)}`\n\n"
                    f"**Troubleshooting:**\n"
                    f"1. Make sure you have started a chat with the bot (**{acc.name}**) by sending /start to it.\n"
                    f"2. Check if the token/session string is correct.\n"
                    f"3. Make sure your internet connection or proxy is working.",
                    reply_markup=account_item_menu(account_id)
                )

        # ── MAPPINGS LIST ──────────────────────────────────────────────────────
        elif data == "manage_mappings":
            sm.clear_state(user_id)
            sources  = get_user_sources(db, db_user.id)
            dests    = get_user_destinations(db, db_user.id)

            if not sources or not dests:
                missing = []
                if not sources: missing.append("at least 1 source channel")
                if not dests:   missing.append("at least 1 destination channel")
                await callback_query.answer(
                    "Please add " + " and ".join(missing) + " first.",
                    show_alert=True
                )
                return

            await callback_query.message.edit_text(
                "🔄 **Route Configurations**\n\n"
                "Choose a configuration mode below:\n\n"
                "• **🎬 Normal Config** — Standard channel-to-channel forwarding routes.\n"
                "• **📺 Webseries Config** — Dedicated webseries forwarding configuration.",
                reply_markup=route_config_type_menu()
            )

        elif data == "normal_config_menu":
            sm.clear_state(user_id)
            mappings = get_user_mappings(db, db_user.id, route_type="normal")
            await callback_query.message.edit_text(
                f"🎬 **Normal Config — Route Configurations** ({len(mappings)} created)\n\n"
                "Each route links sources to destinations with its own forwarding bot and filters.",
                reply_markup=manage_mappings_menu(mappings)
            )

        elif data == "webseries_config_menu":
            sm.clear_state(user_id)
            mappings = get_user_mappings(db, db_user.id, route_type="webseries")
            await callback_query.message.edit_text(
                f"📺 **Webseries Config — Series Routes** ({len(mappings)} created)\n\n"
                "Each Webseries route filters by Series Name, groups episodes by quality in ascending order, "
                "generates the episode header, tracks Last Episode, and sends your completion emoji.",
                reply_markup=webseries_mappings_menu(mappings)
            )

        elif data in ("create_mapping", "create_ws_mapping"):
            r_type = "webseries" if data == "create_ws_mapping" else "normal"
            sm.set_state(user_id, sm.STATE_CREATE_MAPPING, {
                "db_user_id": db_user.id,
                "route_type": r_type,
                "prompt_msg_id": callback_query.message.id
            })
            label = "Webseries Route" if r_type == "webseries" else "Route Config"
            ex = "Heart Beat" if r_type == "webseries" else "HD Movies Route"
            await callback_query.message.edit_text(
                f"**Create New {label}**\n\n"
                f"Send me a **name** for this route.\n"
                f"Example: `{ex}`\n\n"
                f"Send /cancel to go back."
            )

        elif data.startswith("ws_set_name_"):
            mapping_id = int(data.split("_")[3])
            sm.set_state(user_id, sm.STATE_WS_SERIES_NAME, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id,
            })
            await callback_query.message.edit_text(
                "🎬 **Set Series Name**\n\n"
                "• **Forward a sample episode file** here and the bot will extract the exact Series Name automatically,\n"
                "• OR type the **Series Name** (e.g. `Heart Beat`).\n\n"
                "Only files matching this Series Name will be forwarded on this route.\n"
                "Send /cancel to go back."
            )

        elif data.startswith("ws_set_year_"):
            mapping_id = int(data.split("_")[3])
            sm.set_state(user_id, sm.STATE_WS_SERIES_YEAR, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id,
            })
            await callback_query.message.edit_text(
                "📅 **Set Series Year**\n\n"
                "Send the **Year** (e.g. `2026`), or send `auto` to extract it automatically from filenames.\n\n"
                "Send /cancel to go back."
            )

        elif data.startswith("ws_set_ep_"):
            mapping_id = int(data.split("_")[3])
            sm.set_state(user_id, sm.STATE_WS_LAST_EPISODE, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id,
            })
            await callback_query.message.edit_text(
                "🔢 **Set Last Episode**\n\n"
                "Send the last forwarded episode so the bot only forwards newer episodes:\n"
                "• Format: `S03E76` (or `76` for Season 1, or `0` to reset)\n\n"
                "Send /cancel to go back."
            )

        elif data.startswith("ws_set_emoji_"):
            mapping_id = int(data.split("_")[3])
            sm.set_state(user_id, sm.STATE_WS_END_EMOJI, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id,
            })
            await callback_query.message.edit_text(
                "🎭 **Set Completion Sticker**\n\n"
                "Send the **Telegram Sticker** you want the bot to post after all episodes finish uploading.\n"
                "Send `none` to disable.\n\n"
                "Send /cancel to go back."
            )

        elif data.startswith("ws_set_batch_"):
            mapping_id = int(data.split("_")[3])
            sm.set_state(user_id, sm.STATE_WS_BATCH_SIZE, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id,
            })
            await callback_query.message.edit_text(
                "📦 **Set Weekly Episodes Count**\n\n"
                "Send how many episodes are uploaded per quality each week (e.g. `4`).\n\n"
                "Send /cancel to go back."
            )

        elif data.startswith("ws_set_header_"):
            mapping_id = int(data.split("_")[3])
            mapping = get_mapping(db, mapping_id)
            cur_fmt = (mapping.header_template if mapping and mapping.header_template else DEFAULT_HEADER_TEMPLATE)
            sm.set_state(user_id, sm.STATE_WS_HEADER_FORMAT, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id,
            })
            await callback_query.message.edit_text(
                "📝 **Set Webseries Header Format**\n\n"
                f"**Current Format:**\n`{cur_fmt}`\n\n"
                "**Available Placeholders:**\n"
                "`{series}`, `{year}`, `{year_part}`, `{season}`, `{ep_range}`, `{start_ep}`, `{end_ep}`, `{quality}`, `{langs}`, `{size}`\n\n"
                "Send your custom format text, or send `default` to reset.\n"
                "Send /cancel to go back."
            )

        elif data.startswith("ws_header_styles_"):
            mapping_id = int(data.split("_")[3])
            mapping = get_mapping(db, mapping_id)
            if mapping:
                styles = get_mapping_header_styles(mapping)
                style_names = {k: lbl.split(" ", 1)[1] for k, lbl in SUPPORTED_HEADER_STYLES}
                cur_str = ", ".join(style_names.get(s, s) for s in styles) if styles else "Plain (None)"
                await callback_query.message.edit_text(
                    "🎨 **Header Formatting Styles**\n\n"
                    f"**Selected:** `{cur_str}`\n\n"
                    "Select one or multiple Telegram formatting styles to apply to the Webseries header:\n"
                    "• **Quote** & **Expandable Quote** are mutually exclusive.\n"
                    "• If none are selected, the header is sent as plain text.",
                    reply_markup=ws_header_styles_menu(mapping_id, styles)
                )

        elif data.startswith("ws_hs_toggle_"):
            rest = data[len("ws_hs_toggle_"):]
            style_val, mapping_id_str = rest.rsplit("_", 1)
            mapping_id = int(mapping_id_str)
            mapping = toggle_webseries_header_style(db, mapping_id, style_val)
            if mapping:
                styles = get_mapping_header_styles(mapping)
                await callback_query.message.edit_reply_markup(
                    reply_markup=ws_header_styles_menu(mapping_id, styles)
                )

        elif data.startswith("ws_hs_clear_"):
            mapping_id = int(data.split("_")[3])
            mapping = clear_webseries_header_styles(db, mapping_id)
            if mapping:
                await callback_query.message.edit_reply_markup(
                    reply_markup=ws_header_styles_menu(mapping_id, [])
                )

        elif data.startswith("ws_toggle_bold_"):
            mapping_id = int(data.split("_")[3])
            mapping = toggle_webseries_header_style(db, mapping_id, "bold")
            if mapping:
                await callback_query.message.edit_text(
                    _format_mapping_text(mapping),
                    reply_markup=edit_mapping_menu(mapping)
                )

        elif data.startswith("ws_toggle_tag_"):
            mapping_id = int(data.split("_")[3])
            toggle_filter_field(db, mapping_id, "forward_tag")
            mapping = get_mapping(db, mapping_id)
            if mapping:
                tag_on = getattr(mapping.filters, "forward_tag", True)
                await send_log_message(client, f"⚙️ **Route Updated**\n• Route: `{mapping.name}`\n• Forward Tag: `{'ON' if tag_on else 'OFF'}`")
                await callback_query.message.edit_text(
                    _format_mapping_text(mapping),
                    reply_markup=mapping_settings_menu(mapping)
                )

        elif data.startswith("ws_qualities_"):
            mapping_id = int(data.split("_")[2])
            mapping = get_mapping(db, mapping_id)
            if mapping:
                q_list = getattr(mapping, "allowed_qualities", None) or []
                await callback_query.message.edit_text(
                    "🎞️ **Allowed Webseries Qualities**\n\n"
                    "Select which qualities to forward (e.g. `480p`, `720p`, `1080p` and leave `4K` unchecked to ignore 4K).\n"
                    "If none are selected, **all qualities** are allowed.",
                    reply_markup=ws_qualities_menu(mapping_id, q_list)
                )

        elif data.startswith("ws_q_toggle_"):
            parts = data.split("_")
            q_val = parts[3]
            mapping_id = int(parts[4])
            mapping = toggle_webseries_quality(db, mapping_id, q_val)
            if mapping:
                q_list = getattr(mapping, "allowed_qualities", None) or []
                await send_log_message(client, f"⚙️ **Webseries Qualities Updated**\n• Route: `{mapping.name}`\n• Allowed: `{', '.join(q_list) or 'All'}`")
                await callback_query.message.edit_text(
                    "🎞️ **Allowed Webseries Qualities**\n\n"
                    "Select which qualities to forward (if none selected, **all qualities** are allowed).",
                    reply_markup=ws_qualities_menu(mapping_id, q_list)
                )

        elif data.startswith("ws_q_clear_"):
            mapping_id = int(data.split("_")[3])
            mapping = update_webseries_config(db, mapping_id, allowed_qualities=[])
            if mapping:
                await send_log_message(client, f"⚙️ **Webseries Qualities Updated**\n• Route: `{mapping.name}`\n• Allowed: `All`")
                await callback_query.message.edit_text(
                    "🎞️ **Allowed Webseries Qualities**\n\n"
                    "All qualities are now allowed.",
                    reply_markup=ws_qualities_menu(mapping_id, [])
                )

        elif data.startswith("ws_wait_menu_"):
            mapping_id = int(data.split("_")[3])
            mapping = get_mapping(db, mapping_id)
            if mapping:
                wait_status = get_webseries_wait_status(mapping_id)
                await callback_query.message.edit_text(
                    _format_ws_wait_text(mapping, wait_status),
                    reply_markup=ws_wait_menu(mapping, has_buffer=bool(wait_status))
                )

        elif data.startswith("ws_wait_set_"):
            parts = data.split("_")
            hrs = int(parts[3])
            mapping_id = int(parts[4])
            mapping = update_webseries_config(db, mapping_id, quality_wait_hours=hrs)
            if mapping:
                label = f"{hrs}h" if hrs > 0 else "Off (15s)"
                await send_log_message(client, f"⚙️ **Webseries Quality Wait Updated**\n• Route: `{mapping.name}`\n• Max Wait: `{label}`")
                wait_status = get_webseries_wait_status(mapping_id)
                await callback_query.message.edit_text(
                    _format_ws_wait_text(mapping, wait_status),
                    reply_markup=ws_wait_menu(mapping, has_buffer=bool(wait_status))
                )

        elif data.startswith("ws_wait_custom_"):
            mapping_id = int(data.split("_")[3])
            sm.set_state(user_id, sm.STATE_WS_WAIT_HOURS, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id,
            })
            await callback_query.message.edit_text(
                "⏳ **Custom Quality Wait Time**\n\n"
                "Send the maximum number of **hours** to wait for all selected qualities (e.g. `2`, `12`, `24`, `48`, or `0` to disable).\n"
                "Send /cancel to go back."
            )

        elif data.startswith("ws_wait_ntoggle_m_"):
            mapping_id = int(data.split("_")[4])
            mapping = get_mapping(db, mapping_id)
            if mapping:
                new_val = not getattr(mapping, "wait_notify_enabled", True)
                mapping = update_webseries_config(db, mapping_id, wait_notify_enabled=new_val)
                await send_log_message(client, f"⚙️ **Webseries Wait Notify**\n• Route: `{mapping.name}`\n• Notifications: `{'ON' if new_val else 'OFF'}`")
                await callback_query.message.edit_text(
                    _format_mapping_text(mapping),
                    reply_markup=mapping_settings_menu(mapping)
                )

        elif data.startswith("ws_wait_ntoggle_"):
            mapping_id = int(data.split("_")[3])
            mapping = get_mapping(db, mapping_id)
            if mapping:
                new_val = not getattr(mapping, "wait_notify_enabled", True)
                mapping = update_webseries_config(db, mapping_id, wait_notify_enabled=new_val)
                await send_log_message(client, f"⚙️ **Webseries Wait Notify**\n• Route: `{mapping.name}`\n• Notifications: `{'ON' if new_val else 'OFF'}`")
                wait_status = get_webseries_wait_status(mapping_id)
                await callback_query.message.edit_text(
                    _format_ws_wait_text(mapping, wait_status),
                    reply_markup=ws_wait_menu(mapping, has_buffer=bool(wait_status))
                )

        elif data.startswith("ws_wait_nint_"):
            parts = data.split("_")
            mins = int(parts[3])
            mapping_id = int(parts[4])
            mapping = update_webseries_config(db, mapping_id, wait_notify_interval_mins=mins)
            if mapping:
                lbl = f"{mins // 60}h" if mins % 60 == 0 else f"{mins}m"
                await send_log_message(client, f"⚙️ **Webseries Notify Interval Updated**\n• Route: `{mapping.name}`\n• Interval: `{lbl}`")
                wait_status = get_webseries_wait_status(mapping_id)
                await callback_query.message.edit_text(
                    _format_ws_wait_text(mapping, wait_status),
                    reply_markup=ws_wait_menu(mapping, has_buffer=bool(wait_status))
                )

        elif data.startswith("ws_wait_ncustom_"):
            mapping_id = int(data.split("_")[3])
            sm.set_state(user_id, sm.STATE_WS_NOTIFY_MINS, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id,
            })
            await callback_query.message.edit_text(
                "🔔 **Custom Notification Interval**\n\n"
                "Send the interval in **minutes** (e.g. `15`, `30`, `60` for 1h, `180` for 3h).\n"
                "Send /cancel to go back."
            )

        elif data.startswith("ws_wait_upload_"):
            mapping_id = int(data.split("_")[3])
            mapping = get_mapping(db, mapping_id)
            series_label = (mapping.series_name or mapping.name) if mapping else str(mapping_id)
            ok = await force_upload_webseries_buffer(mapping_id)
            if ok:
                await send_log_message(client, f"📤 **Manual Upload Triggered**\n• Series: `{series_label}`\n• Action: `Uploaded buffered qualities immediately`")
                await callback_query.message.edit_text(
                    f"✅ **Uploaded!**\n\nAll currently buffered files for `{series_label}` have been uploaded in ascending quality order."
                )
            else:
                await callback_query.answer("Buffer is already empty.", show_alert=True)

        elif data.startswith("ws_wait_continue_"):
            mapping_id = int(data.split("_")[3])
            mapping = get_mapping(db, mapping_id)
            series_label = (mapping.series_name or mapping.name) if mapping else str(mapping_id)
            await send_log_message(client, f"⏳ **Wait Continued**\n• Series: `{series_label}`\n• Action: `Admin chose to continue waiting`")
            await callback_query.message.edit_text(
                f"⏳ **Continuing to Wait**\n\nBot will keep waiting for the remaining qualities of `{series_label}`."
            )

        elif data.startswith("ws_wait_extend_"):
            mapping_id = int(data.split("_")[3])
            mapping = get_mapping(db, mapping_id)
            series_label = (mapping.series_name or mapping.name) if mapping else str(mapping_id)
            wait_hrs = getattr(mapping, "quality_wait_hours", 2) if mapping else 2
            ok = await extend_webseries_wait(mapping_id)
            if ok:
                await send_log_message(client, f"⏳ **Wait Extended**\n• Series: `{series_label}`\n• Extended By: `{wait_hrs}h`")
                await callback_query.message.edit_text(
                    f"⏳ **Wait Extended by {wait_hrs}h**\n\nBot will continue waiting for the remaining qualities of `{series_label}`."
                )
            else:
                await callback_query.answer("Buffer is already empty.", show_alert=True)

        elif data.startswith("ws_wait_dismiss_"):
            mapping_id = int(data.split("_")[3])
            mapping = get_mapping(db, mapping_id)
            series_label = (mapping.series_name or mapping.name) if mapping else str(mapping_id)
            count = await dismiss_webseries_buffer(mapping_id)
            await send_log_message(client, f"🗑️ **Wait Buffer Dismissed**\n• Series: `{series_label}`\n• Discarded Files: `{count}`\n• Note: `Admin chose manual upload`")
            await callback_query.message.edit_text(
                f"🗑️ **Dismissed ({count} files cleared)**\n\n"
                f"Buffered files for `{series_label}` were cleared. Please upload them manually if needed."
            )

        # ── MAPPING DETAIL ─────────────────────────────────────────────────────
        elif data.startswith("edit_map_"):
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)
            if mapping:
                await callback_query.message.edit_text(
                    _format_mapping_text(mapping),
                    reply_markup=edit_mapping_menu(mapping)
                )

        elif data.startswith("test_map_"):
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)
            if not mapping or not mapping.account_id:
                await callback_query.answer("No bot/userbot assigned to this route.", show_alert=True)
                return

            acc = get_account(db, mapping.account_id)
            if not acc:
                await callback_query.answer("Assigned bot not found.", show_alert=True)
                return

            await callback_query.answer("Testing channel connections...", show_alert=False)

            await callback_query.message.edit_text(
                f"⚡ **Testing connection for {acc.name}...**\n\n"
                f"1. Starting session...\n"
                f"2. Sending test messages to source & destination channels...\n"
                f"Please wait. This may take a few seconds.",
                reply_markup=None
            )

            try:
                from clients_manager import send_mapping_test
                results = await send_mapping_test(mapping, acc, user_id)

                # Format the results text
                lines = [
                    f"📢 **Channel Connection Test Results**",
                    f"Route: `{mapping.name}`",
                    f"Bot/Userbot: **{acc.name}**",
                    ""
                ]

                lines.append("📥 **Source Channels:**")
                if not results["sources"]:
                    lines.append("  _No source channels configured_")
                for src in results["sources"]:
                    status = "✅ Sent" if src["success"] else "⚠️ Restricted"
                    err_info = f" ({src['error']})" if src["error"] else ""
                    lines.append(f"  • `{src['title']}`: {status}{err_info}")
                    if src["error"] and ("write" in src["error"].lower() or "forbidden" in src["error"].lower()):
                        lines.append("    _(Note: Read-only is normal for source channels if posting is restricted)_")

                lines.append("")
                lines.append("📤 **Destination Channels:**")
                if not results["destinations"]:
                    lines.append("  _No destination channels configured_")
                for dst in results["destinations"]:
                    status = "✅ Sent" if dst["success"] else "❌ Failed"
                    err_info = f" ({dst['error']})" if dst["error"] else ""
                    lines.append(f"  • `{dst['title']}`: {status}{err_info}")
                    if dst["error"]:
                        lines.append("    _(Error: Bot must be an admin with post permissions in destination channels)_")

                text_report = "\n".join(lines)

                await callback_query.message.edit_text(
                    text_report,
                    reply_markup=edit_mapping_menu(mapping)
                )
            except Exception as e:
                await callback_query.message.edit_text(
                    f"❌ **Channel Test Failed**\n\n"
                    f"Error: `{str(e)}`\n\n"
                    f"Make sure the bot/userbot token/session is valid and started.",
                    reply_markup=edit_mapping_menu(mapping)
                )

        # ── SOURCES MULTI-SELECT ───────────────────────────────────────────────
        elif data.startswith("map_src_"):
            mapping_id  = int(data.split("_")[2])
            all_sources = get_user_sources(db, db_user.id)
            selected    = get_mapping_source_ids(db, mapping_id)
            await callback_query.message.edit_text(
                "**Select Source Channels**\n\nTap to toggle then tap Save.",
                reply_markup=select_sources_menu(all_sources, selected, mapping_id)
            )

        elif data.startswith("toggle_msrc_"):
            parts      = data.split("_")
            source_id  = int(parts[2])
            mapping_id = int(parts[3])
            selected   = get_mapping_source_ids(db, mapping_id)
            if source_id in selected:
                selected.remove(source_id)
            else:
                selected.append(source_id)
            set_mapping_sources(db, mapping_id, selected)
            all_sources = get_user_sources(db, db_user.id)
            await callback_query.message.edit_reply_markup(
                reply_markup=select_sources_menu(all_sources, selected, mapping_id)
            )

        elif data.startswith("done_msrc_"):
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)
            await callback_query.message.edit_text(
                _format_mapping_text(mapping),
                reply_markup=edit_mapping_menu(mapping)
            )

        # ── DESTINATIONS MULTI-SELECT ──────────────────────────────────────────
        elif data.startswith("map_dst_"):
            mapping_id = int(data.split("_")[2])
            all_dests  = get_user_destinations(db, db_user.id)
            selected   = get_mapping_dest_ids(db, mapping_id)
            await callback_query.message.edit_text(
                "**Select Destination Channels**\n\nTap to toggle then tap Save.",
                reply_markup=select_dests_menu(all_dests, selected, mapping_id)
            )

        elif data.startswith("toggle_mdst_"):
            parts      = data.split("_")
            dest_id    = int(parts[2])
            mapping_id = int(parts[3])
            selected   = get_mapping_dest_ids(db, mapping_id)
            if dest_id in selected:
                selected.remove(dest_id)
            else:
                selected.append(dest_id)
            set_mapping_destinations(db, mapping_id, selected)
            all_dests = get_user_destinations(db, db_user.id)
            await callback_query.message.edit_reply_markup(
                reply_markup=select_dests_menu(all_dests, selected, mapping_id)
            )

        elif data.startswith("done_mdst_"):
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)
            await callback_query.message.edit_text(
                _format_mapping_text(mapping),
                reply_markup=edit_mapping_menu(mapping)
            )

        # ── ROUTE SETTINGS SUBMENU ─────────────────────────────────────────────
        elif data.startswith("map_settings_"):
            mapping_id = int(data.split("_")[2])
            mapping = get_mapping(db, mapping_id)
            if mapping:
                await callback_query.message.edit_text(
                    _format_mapping_text(mapping),
                    reply_markup=mapping_settings_menu(mapping)
                )

        # ── ACCOUNT PICKER ─────────────────────────────────────────────────────
        elif data.startswith("map_acc_"):
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)
            accounts   = get_user_accounts(db, db_user.id)
            await callback_query.message.edit_text(
                "**Assign Forwarding Bot / Userbot**\n\n"
                "Select which bot/userbot will handle forwarding for this route:",
                reply_markup=select_account_menu(
                    accounts, mapping_id, mapping.account_id if mapping else None
                )
            )

        elif data.startswith("set_macc_"):
            parts      = data.split("_")
            account_id = int(parts[2])
            mapping_id = int(parts[3])
            update_mapping_account(db, mapping_id, account_id)
            mapping = get_mapping(db, mapping_id)
            await callback_query.message.edit_text(
                _format_mapping_text(mapping),
                reply_markup=mapping_settings_menu(mapping)
            )

        # ── DELAY SETTINGS ────────────────────────────────────────────────────────
        elif data.startswith("map_delay_"):
            from ui.keyboards import delay_menu
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)
            await callback_query.message.edit_text(
                "**Configure Forwarding Delay**\n\n"
                "Select how long the bot should wait before forwarding a new message.",
                reply_markup=delay_menu(mapping_id, mapping.delay)
            )

        elif data.startswith("set_delay_"):
            parts      = data.split("_")
            delay_val  = int(parts[2])
            mapping_id = int(parts[3])
            mapping    = get_mapping(db, mapping_id)
            if mapping:
                mapping.delay = delay_val
                db.commit()
            
            mapping = get_mapping(db, mapping_id)
            await callback_query.message.edit_text(
                _format_mapping_text(mapping),
                reply_markup=mapping_settings_menu(mapping)
            )

        # ── FILTERS ────────────────────────────────────────────────────────────
        elif data.startswith("map_filters_"):
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)
            if mapping and mapping.filters:
                await callback_query.message.edit_text(
                    f"**Filters for: {mapping.name}**\n\n"
                    "Toggle media types or configure keyword filters.",
                    reply_markup=filters_menu(mapping_id, mapping.filters)
                )

        elif data.startswith("f_toggle_"):
            parts      = data.split("_")
            media_type = parts[2]
            mapping_id = int(parts[3])
            field_map  = {
                "photo":   "allow_photos",
                "video":   "allow_videos",
                "doc":     "allow_documents",
                "audio":   "allow_audio",
                "voice":   "allow_voice",
                "link":    "allow_links",
                "text":    "allow_text",
                "sticker": "allow_stickers",
                "tag":     "forward_tag",
                "mentions":"remove_mentions",
            }
            if media_type in field_map:
                f = toggle_filter_field(db, mapping_id, field_map[media_type])
                await callback_query.message.edit_reply_markup(
                    reply_markup=filters_menu(mapping_id, f)
                )

        elif data.startswith("f_custom_caption_"):
            mapping_id = int(data.split("_")[3])
            f = get_filter(db, mapping_id)
            current = f.custom_caption if f.custom_caption else "None (Keep Original)"
            
            sm.set_state(db_user.id, sm.STATE_CUSTOM_CAPTION, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id
            })
            
            await callback_query.message.edit_text(
                f"**Set Custom Caption**\n\n"
                f"Currently: `{current}`\n\n"
                f"Send me your custom caption format. You can use these placeholders:\n"
                f"`{{file_name}}` - The media file name\n"
                f"`{{file_size}}` - The media size in MB\n"
                f"`{{caption}}` - The original caption text\n\n"
                f"__Send /cancel to keep the current caption.__\n\n"
                f"Send `CLEAR` to disable custom captions and use the original."
            )

        # ── DOC TYPES ──────────────────────────────────────────────────────────
        elif data.startswith("f_doctypes_"):
            mapping_id = int(data.split("_")[2])
            f = get_filter(db, mapping_id)
            await callback_query.message.edit_text(
                "**File Type Filter**\n\n"
                "Select extensions to ALLOW. If none selected, all file types are forwarded.\n"
                "Checked = this type will be forwarded.",
                reply_markup=doc_types_menu(mapping_id, f)
            )

        elif data.startswith("f_dt_clear_"):
            mapping_id = int(data.split("_")[3])
            f = get_filter(db, mapping_id)
            if f:
                f.doc_types = []
                db.commit()
            f = get_filter(db, mapping_id)
            await callback_query.message.edit_reply_markup(
                reply_markup=doc_types_menu(mapping_id, f)
            )

        elif data.startswith("f_dt_"):
            parts      = data.split("_")
            ext        = "." + parts[2]
            mapping_id = int(parts[3])
            f = toggle_doc_type(db, mapping_id, ext)
            await callback_query.message.edit_reply_markup(
                reply_markup=doc_types_menu(mapping_id, f)
            )

        # ── CAPTION & TEXT SETTINGS ───────────────────────────────────────────
        elif data.startswith("caption_settings_"):
            mapping_id = int(data.split("_")[2])
            mapping = get_mapping(db, mapping_id)
            if mapping:
                await callback_query.message.edit_text(
                    f"✍️ **Caption & Text Settings**\n\n"
                    f"Customize how captions and texts are modified before forwarding:\n\n"
                    f"• **Strip Mentions**: Automatically removes Telegram `@usernames` and `t.me/` join links.\n"
                    f"• **Custom Caption**: Set a template with placeholders like `{{file_name}}`, `{{file_size}}`, and `{{caption}}`.\n"
                    f"• **Remove Words**: Specify specific words/phrases/links to delete from the text/caption.\n\n"
                    f"💡 _These modifications will run before the message is forwarded._",
                    reply_markup=caption_settings_menu(mapping_id, mapping.filters)
                )

        elif data.startswith("f_toggle_mentions_cs_"):
            mapping_id = int(data.split("_")[4])
            f = toggle_filter_field(db, mapping_id, "remove_mentions")
            await callback_query.message.edit_reply_markup(
                reply_markup=caption_settings_menu(mapping_id, f)
            )

        elif data.startswith("cs_custom_caption_"):
            mapping_id = int(data.split("_")[3])
            f = get_filter(db, mapping_id)
            current = f.custom_caption if f.custom_caption else "Keep Original"
            
            sm.set_state(db_user.id, sm.STATE_CUSTOM_CAPTION, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id
            })
            
            await callback_query.message.edit_text(
                f"✍️ **Set Custom Caption**\n\n"
                f"Currently: `{current}`\n\n"
                f"Send me your custom caption format. You can use these placeholders:\n"
                f"`{{file_name}}` - The media file name\n"
                f"`{{file_size}}` - The media size in MB\n"
                f"`{{caption}}` - The original caption text\n\n"
                f"__Send /cancel to keep the current caption.__\n\n"
                f"Send `CLEAR` to disable custom captions and use the original."
            )

        elif data.startswith("cs_remove_words_"):
            mapping_id = int(data.split("_")[3])
            f     = get_filter(db, mapping_id)
            words = list(f.remove_words or [])
            word_display = _format_word_list(words)
            await callback_query.message.edit_text(
                "**Remove Words**\n\n"
                "Specify words, links, or phrases that should be deleted/removed from forwarded message captions and text.\n\n"
                "Current list of words to remove:\n"
                + word_display,
                reply_markup=remove_words_menu(mapping_id, words)
            )

        elif data.startswith("cs_word_add_"):
            mapping_id = int(data.split("_")[3])
            sm.set_state(user_id, sm.STATE_ADD_REMOVE_WORD, {
                "mapping_id": mapping_id,
                "prompt_msg_id": callback_query.message.id
            })
            f = get_filter(db, mapping_id)
            existing = list(f.remove_words or [])
            word_display = _format_word_list(existing)
            await callback_query.message.edit_text(
                "**Add Words/Phrases to Remove**\n\n"
                "Type one or more words/phrases to remove, separated by commas.\n"
                "Example: `PromoText, Join Us, http://t.me/example`\n"
                "_(Not case-sensitive)_\n\n"
                "Current remove list:\n" + word_display + "\n\n"
                "Send /cancel to go back."
            )

        elif data.startswith("cs_word_clear_"):
            mapping_id = int(data.split("_")[3])
            update_remove_words(db, mapping_id, [])
            await callback_query.message.edit_text(
                "**Remove Words**\n\nAll remove words cleared.\n\n"
                + _format_word_list([]),
                reply_markup=remove_words_menu(mapping_id, [])
            )

        elif data.startswith("cs_delword_"):
            parts      = data.split("_")
            word_idx   = int(parts[2])
            mapping_id = int(parts[3])
            f = get_filter(db, mapping_id)
            words = list(f.remove_words or [])
            if 0 <= word_idx < len(words):
                words.pop(word_idx)
            update_remove_words(db, mapping_id, words)
            word_display = _format_word_list(words)
            await callback_query.message.edit_text(
                "**Remove Words**\n\n"
                "Specify words, links, or phrases that should be deleted/removed from forwarded message captions and text.\n\n"
                "Current list of words to remove:\n"
                + word_display,
                reply_markup=remove_words_menu(mapping_id, words)
            )

        # ── WHITELIST / BLACKLIST ──────────────────────────────────────────────
        elif data.startswith("f_white_"):
            mapping_id = int(data.split("_")[2])
            f     = get_filter(db, mapping_id)
            words = list(f.whitelist_words or [])
            word_display = _format_word_list(words)
            await callback_query.message.edit_text(
                "**Whitelist Words**\n\n"
                "Messages are forwarded ONLY if they contain at least one of these words.\n"
                "_(Empty = allow all messages)_\n\n"
                + word_display,
                reply_markup=word_list_menu(mapping_id, "white", words)
            )

        elif data.startswith("f_black_"):
            mapping_id = int(data.split("_")[2])
            f     = get_filter(db, mapping_id)
            words = list(f.blacklist_words or [])
            word_display = _format_word_list(words)
            await callback_query.message.edit_text(
                "**Blacklist Words**\n\n"
                "Messages containing ANY of these words will be blocked.\n\n"
                + word_display,
                reply_markup=word_list_menu(mapping_id, "black", words)
            )

        elif data.startswith("f_word_add_"):
            parts      = data.split("_")
            list_type  = parts[3]
            mapping_id = int(parts[4])
            state      = (sm.STATE_ADD_WHITELIST_WORD if list_type == "white"
                          else sm.STATE_ADD_BLACKLIST_WORD)
            sm.set_state(user_id, state, {
                "mapping_id": mapping_id,
                "list_type": list_type,
                "prompt_msg_id": callback_query.message.id
            })
            label = "whitelist" if list_type == "white" else "blacklist"
            # Show existing words so user can copy and append
            f = get_filter(db, mapping_id)
            existing = list((f.whitelist_words if list_type == "white" else f.blacklist_words) or [])
            word_display = _format_word_list(existing)
            await callback_query.message.edit_text(
                f"**Add to {label.title()}**\n\n"
                f"Type one or more words separated by commas.\n"
                f"Example: `hello, world, test`\n"
                f"_(Not case-sensitive)_\n\n"
                f"Current {label} words:\n{word_display}\n\n"
                f"Send /cancel to go back."
            )

        elif data.startswith("f_word_clear_"):
            parts      = data.split("_")
            list_type  = parts[3]
            mapping_id = int(parts[4])
            words = []
            if list_type == "white":
                update_whitelist(db, mapping_id, [])
            else:
                update_blacklist(db, mapping_id, [])
            label = "Whitelist" if list_type == "white" else "Blacklist"
            await callback_query.message.edit_text(
                f"**{label} Words**\n\nAll {label.lower()} words cleared.\n\n"
                + _format_word_list([]),
                reply_markup=word_list_menu(mapping_id, list_type, words)
            )

        elif data.startswith("f_delword_"):
            parts      = data.split("_")
            list_type  = parts[2]
            word_idx   = int(parts[3])
            mapping_id = int(parts[4])
            f = get_filter(db, mapping_id)
            if list_type == "white":
                words = list(f.whitelist_words or [])
                if 0 <= word_idx < len(words):
                    words.pop(word_idx)
                update_whitelist(db, mapping_id, words)
                title = "Whitelist Words"
                desc  = "Messages are forwarded ONLY if they contain at least one of these words.\n_(Empty = allow all messages)_"
            else:
                words = list(f.blacklist_words or [])
                if 0 <= word_idx < len(words):
                    words.pop(word_idx)
                update_blacklist(db, mapping_id, words)
                title = "Blacklist Words"
                desc  = "Messages containing ANY of these words will be blocked."
            word_display = _format_word_list(words)
            await callback_query.message.edit_text(
                f"**{title}**\n\n{desc}\n\n{word_display}",
                reply_markup=word_list_menu(mapping_id, list_type, words)
            )

        # ── START / STOP LIVE ──────────────────────────────────────────────────
        elif data.startswith("start_live_"):
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)

            if not mapping:
                await callback_query.answer("Mapping not found.", show_alert=True)
                return

            errors = []
            if not mapping.source_links:      errors.append("- No source channels selected")
            if not mapping.destination_links: errors.append("- No destination channels selected")
            if not mapping.account_id:        errors.append("- No forwarding bot/userbot assigned")

            if errors:
                await callback_query.answer(
                    "Cannot start — please fix:\n" + "\n".join(errors),
                    show_alert=True
                )
                return

            account = get_account(db, mapping.account_id)
            await start_mapping_client(mapping, account)
            update_mapping_status(db, mapping_id, True)
            mapping = get_mapping(db, mapping_id)
            await send_log_message(client, f"🟢 **Route Started**\n• Route: `{mapping.name}` ({getattr(mapping, 'route_type', 'normal')})")

            await callback_query.message.edit_text(
                _format_mapping_text(mapping),
                reply_markup=edit_mapping_menu(mapping)
            )
            await callback_query.answer("Live forwarding started!", show_alert=False)

        elif data.startswith("stop_live_"):
            mapping_id = int(data.split("_")[2])
            stop_mapping_client(mapping_id)
            update_mapping_status(db, mapping_id, False)
            mapping = get_mapping(db, mapping_id)
            await send_log_message(client, f"🔴 **Route Stopped**\n• Route: `{mapping.name}`")
            await callback_query.message.edit_text(
                _format_mapping_text(mapping),
                reply_markup=edit_mapping_menu(mapping)
            )
            await callback_query.answer("Live forwarding stopped.", show_alert=False)

        # ── DELETE MAPPING ─────────────────────────────────────────────────────
        elif data.startswith("delete_map_"):
            mapping_id = int(data.split("_")[2])
            mapping    = get_mapping(db, mapping_id)
            name = mapping.name if mapping else "Unknown"
            await callback_query.message.edit_text(
                f"Are you sure you want to delete route **{name}**?\n"
                "All filters and settings for this route will be permanently removed.",
                reply_markup=confirm_delete_menu(
                    f"confirm_del_map_{mapping_id}", f"edit_map_{mapping_id}"
                )
            )

        elif data.startswith("confirm_del_map_"):
            mapping_id = int(data.split("_")[3])
            m_obj = get_mapping(db, mapping_id)
            r_type = getattr(m_obj, "route_type", "normal") if m_obj else "normal"
            stop_mapping_client(mapping_id)
            delete_mapping(db, mapping_id)
            mappings = get_user_mappings(db, db_user.id, route_type=r_type)
            markup = webseries_mappings_menu(mappings) if r_type == "webseries" else manage_mappings_menu(mappings)
            await callback_query.message.edit_text(
                f"Route deleted.\n\n**Route Configurations** — {len(mappings)} remaining",
                reply_markup=markup
            )

        else:
            await callback_query.answer("Not implemented yet.", show_alert=True)

    except MessageNotModified:
        try:
            await callback_query.answer()
        except Exception:
            pass
    except Exception as e:
        print(f"[Callback Error] data={data} error={e}")
        import traceback; traceback.print_exc()
        try:
            await callback_query.answer(f"Error: {str(e)[:100]}", show_alert=True)
        except Exception:
            pass
    finally:
        db.close()


# ─── UNIFIED MESSAGE HANDLER ───────────────────────────────────────────────────

async def _respond_or_edit(client, chat_id: int, message, state_data: dict, text: str, reply_markup=None):
    """
    Tries to delete the user's message and edit the original prompt message.
    Falls back to sending a new message if editing fails or prompt_msg_id is missing.
    """
    try:
        await message.delete()
    except Exception as e:
        print(f"[respond_or_edit] Failed to delete user message: {e}")

    prompt_msg_id = state_data.get("prompt_msg_id") if state_data else None
    if prompt_msg_id:
        try:
            await client.edit_message_text(
                chat_id=chat_id,
                message_id=prompt_msg_id,
                text=text,
                reply_markup=reply_markup
            )
            return
        except Exception as e:
            print(f"[respond_or_edit] Failed to edit prompt message {prompt_msg_id}: {e}")

    await client.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)


async def handle_user_message(client, message):
    """
    Handles ALL incoming private messages when the user is in a flow:
      - Plain text  → used for naming, bot tokens, words
      - Forwarded messages → used for adding source/destination channels
                             (reads forward_from_chat automatically, no ID needed)
    """
    user_id = message.from_user.id
    if not _is_authorized(user_id):
        return

    text  = (message.text or "").strip()
    state = sm.get_state_name(user_id)
    state_data = sm.get_state_data(user_id)
    data = state_data

    if not state:
        return  # Not in any active flow

    # Cancel command
    if text.lower() in ("/cancel", "cancel"):
        sm.clear_state(user_id)
        
        db = get_session()
        try:
            db_user = get_user_by_telegram_id(db, user_id)
            if db_user:
                if state in (sm.STATE_CUSTOM_CAPTION, sm.STATE_ADD_REMOVE_WORD):
                    mapping_id = state_data.get("mapping_id")
                    mapping = get_mapping(db, mapping_id)
                    if mapping:
                        await _respond_or_edit(
                            client, message.chat.id, message, state_data,
                            f"❌ Cancelled. Returning to Caption Settings.",
                            reply_markup=caption_settings_menu(mapping_id, mapping.filters)
                        )
                        return

                elif state in (sm.STATE_ADD_WHITELIST_WORD, sm.STATE_ADD_BLACKLIST_WORD):
                    mapping_id = state_data.get("mapping_id")
                    mapping = get_mapping(db, mapping_id)
                    if mapping:
                        await _respond_or_edit(
                            client, message.chat.id, message, state_data,
                            f"❌ Cancelled. Returning to route configuration:\n\n{_format_mapping_text(mapping)}",
                            reply_markup=edit_mapping_menu(mapping)
                        )
                        return
                
                elif state == sm.STATE_ADD_SOURCE:
                    sources = get_user_sources(db, db_user.id)
                    await _respond_or_edit(
                        client, message.chat.id, message, state_data,
                        f"❌ Cancelled.\n\n**Source Channels** — {len(sources)} added",
                        reply_markup=manage_sources_menu(sources)
                    )
                    return
                
                elif state == sm.STATE_ADD_DEST:
                    dests = get_user_destinations(db, db_user.id)
                    await _respond_or_edit(
                        client, message.chat.id, message, state_data,
                        f"❌ Cancelled.\n\n**Destination Channels** — {len(dests)} added",
                        reply_markup=manage_destinations_menu(dests)
                    )
                    return
                
                elif state in (sm.STATE_ADD_BOT_TOKEN, sm.STATE_ADD_USERBOT_SESSION):
                    accounts = get_user_accounts(db, db_user.id)
                    await _respond_or_edit(
                        client, message.chat.id, message, state_data,
                        f"❌ Cancelled.\n\n**Bots / Userbots** — {len(accounts)} connected",
                        reply_markup=manage_accounts_menu(accounts)
                    )
                    return
                
                elif state == sm.STATE_CREATE_MAPPING:
                    r_type = state_data.get("route_type", "normal")
                    mappings = get_user_mappings(db, db_user.id, route_type=r_type)
                    markup = webseries_mappings_menu(mappings) if r_type == "webseries" else manage_mappings_menu(mappings)
                    await _respond_or_edit(
                        client, message.chat.id, message, state_data,
                        f"❌ Cancelled.\n\n**Route Configurations** — {len(mappings)} created",
                        reply_markup=markup
                    )
                    return

                elif state in (
                    sm.STATE_WS_SERIES_NAME, sm.STATE_WS_SERIES_YEAR,
                    sm.STATE_WS_LAST_EPISODE, sm.STATE_WS_END_EMOJI,
                    sm.STATE_WS_BATCH_SIZE, sm.STATE_WS_HEADER_FORMAT,
                    sm.STATE_WS_WAIT_HOURS, sm.STATE_WS_NOTIFY_MINS,
                ):
                    mapping_id = state_data.get("mapping_id")
                    mapping = get_mapping(db, mapping_id)
                    if mapping:
                        await _respond_or_edit(
                            client, message.chat.id, message, state_data,
                            f"❌ Cancelled.\n\n{_format_mapping_text(mapping)}",
                            reply_markup=edit_mapping_menu(mapping)
                        )
                        return

                elif state == sm.STATE_SET_LOG_CHANNEL:
                    log_id = get_setting(db, "log_channel_id")
                    log_title = get_setting(db, "log_channel_title") or log_id
                    status_str = f"`{log_title}` (`{log_id}`)" if log_id else "Not Configured"
                    await _respond_or_edit(
                        client, message.chat.id, message, state_data,
                        f"❌ Cancelled.\n\n📋 **Log Channel Configuration**\n\n📍 **Current Log Channel:** {status_str}",
                        reply_markup=log_channel_menu(bool(log_id))
                    )
                    return

                elif state in (sm.STATE_ADMIN_ADD_AUTH, sm.STATE_ADMIN_REVOKE_AUTH):
                    users = get_all_users(db)
                    auth_list = []
                    for u in users:
                        if u.is_authorized:
                            username_display = f"@{u.username}" if u.username else "No Username"
                            role = " (Admin)" if u.telegram_id == config.ADMIN_USER_ID else ""
                            auth_list.append(f"• `{u.telegram_id}` — {username_display}{role}")
                    
                    auth_list_str = "\n".join(auth_list) if auth_list else "_No users authorized yet._"
                    await _respond_or_edit(
                        client, message.chat.id, message, state_data,
                        "❌ Cancelled.\n\n"
                        "👥 **Admin User Access Panel**\n\n"
                        f"{auth_list_str}\n\n"
                        "Choose an action below to manage access:",
                        reply_markup=admin_access_menu()
                    )
                    return

                elif state == sm.STATE_ADMIN_BROADCAST:
                    await _respond_or_edit(
                        client, message.chat.id, message, state_data,
                        "❌ Broadcast cancelled.\n\n"
                        "🛠️ **Admin Controls & Tools**\n\n"
                        "Manage administrative tasks, monitor system status, and broadcast messages to users.",
                        reply_markup=admin_controls_menu()
                    )
                    return

                elif state == sm.STATE_SET_LAST_LINK:
                    source_id = state_data.get("source_id")
                    source = get_source(db, source_id)
                    if source:
                        await _respond_or_edit(
                            client, message.chat.id, message, state_data,
                            "❌ Cancelled.\n\n" + _format_forward_dashboard_detail(source),
                            reply_markup=forward_dashboard_detail_menu(source.id)
                        )
                        return
        except Exception as e:
            print(f"[Cancel Command Error] state={state} error={e}")
        finally:
            db.close()

        try:
            await message.delete()
        except Exception:
            pass
        is_adm = (user_id == config.ADMIN_USER_ID)
        await client.send_message(message.chat.id, "Cancelled. Returning to main menu.", reply_markup=main_menu(is_admin=is_adm))
        return


    db = get_session()
    try:
        db_user = get_user_by_telegram_id(db, user_id)
        if not db_user:
            sm.clear_state(user_id)
            await message.reply("Please send /start first.")
            return

        # ── ADD SOURCE ─────────────────────────────────────────────────────────
        if state == sm.STATE_ADD_SOURCE:
            chat_id, title = _extract_forward_chat(message)
            if chat_id is None:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "Please **forward a message** from the source channel to me.\n"
                    "Do not type anything — just forward a message directly.\n\n"
                    "Send /cancel to go back."
                )
                return
            add_source(db, db_user.id, chat_id, title)
            sm.clear_state(user_id)
            sources = get_user_sources(db, db_user.id)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"Source added: **{title}**\n`{chat_id}`\n\n"
                f"You now have **{len(sources)}** source(s).",
                reply_markup=manage_sources_menu(sources)
            )

        # ── ADD DESTINATION ────────────────────────────────────────────────────
        elif state == sm.STATE_ADD_DEST:
            chat_id, title = _extract_forward_chat(message)
            if chat_id is None:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "Please **forward a message** from the destination channel to me.\n"
                    "Do not type anything — just forward a message directly.\n\n"
                    "Send /cancel to go back."
                )
                return
            add_destination(db, db_user.id, chat_id, title)
            sm.clear_state(user_id)
            dests = get_user_destinations(db, db_user.id)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"Destination added: **{title}**\n`{chat_id}`\n\n"
                f"You now have **{len(dests)}** destination(s).",
                reply_markup=manage_destinations_menu(dests)
            )

        # ── ADD BOT TOKEN ──────────────────────────────────────────────────────
        elif state == sm.STATE_ADD_BOT_TOKEN:
            token = text.strip()
            if ":" not in token or len(token) < 30:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "That doesn't look like a valid bot token.\n"
                    "Format: `1234567890:AAHxxxxxxxxxxxxxxxx`\n\n"
                    "Try again or send /cancel."
                )
                return
            # Validate via HTTP API — does NOT start the bot, no startup message sent
            bot_name = await _validate_bot_token(token)
            if not bot_name:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "Could not verify that bot token. Make sure it is correct.\n\n"
                    "Try again or send /cancel."
                )
                return
            add_account(db, db_user.id, bot_name, token, is_bot=True)
            sm.clear_state(user_id)
            accounts = get_user_accounts(db, db_user.id)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"Bot added: **{bot_name}**\n\n"
                f"You now have **{len(accounts)}** account(s).",
                reply_markup=manage_accounts_menu(accounts)
            )

        # ── ADD USERBOT SESSION ────────────────────────────────────────────────
        elif state == sm.STATE_ADD_USERBOT_SESSION:
            session_string = text.strip()
            if len(session_string) < 100:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "That doesn't look like a valid Pyrogram session string.\n\n"
                    "Try again or send /cancel."
                )
                return
            add_account(db, db_user.id, "Userbot", session_string, is_bot=False)
            sm.clear_state(user_id)
            accounts = get_user_accounts(db, db_user.id)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"Userbot session added.\n\nYou now have **{len(accounts)}** account(s).",
                reply_markup=manage_accounts_menu(accounts)
            )

        # ── CREATE MAPPING ─────────────────────────────────────────────────────
        elif state == sm.STATE_CREATE_MAPPING:
            name = text.strip()
            if not name:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "Name cannot be empty. Try again or send /cancel."
                )
                return
            r_type = state_data.get("route_type", "normal")
            mapping = create_mapping(db, db_user.id, name, route_type=r_type)
            if r_type == "webseries":
                update_webseries_config(db, mapping.id, series_name=name)
                mapping = get_mapping(db, mapping.id)
            sm.clear_state(user_id)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"Route **{name}** created! Now configure it:\n\n{_format_mapping_text(mapping)}",
                reply_markup=edit_mapping_menu(mapping)
            )

        elif state == sm.STATE_WS_SERIES_NAME:
            mapping_id = state_data.get("mapping_id")
            extracted = extract_series_name_from_message(message)
            val = extracted if (getattr(message, "document", None) or getattr(message, "video", None) or getattr(message, "forward_from_chat", None)) else text.strip()
            if not val:
                val = text.strip()
            if not val:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "Could not detect Series Name. Forward a sample episode file or type the name, or send /cancel."
                )
                return
            mapping = update_webseries_config(db, mapping_id, series_name=val)
            sm.clear_state(user_id)
            await send_log_message(client, f"⚙️ **Webseries Updated**\n• Route: `{mapping.name}`\n• Series Name: `{val}`")
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ Series Name set to `{val}`!\n\n{_format_mapping_text(mapping)}",
                reply_markup=edit_mapping_menu(mapping)
            )

        elif state == sm.STATE_WS_SERIES_YEAR:
            mapping_id = state_data.get("mapping_id")
            val = text.strip()
            new_year = None if val.lower() in ("auto", "clear", "none") else val
            mapping = update_webseries_config(db, mapping_id, series_year=new_year)
            sm.clear_state(user_id)
            await send_log_message(client, f"⚙️ **Webseries Updated**\n• Route: `{mapping.name}`\n• Year: `{new_year or 'Auto'}`")
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ Series Year updated to `{new_year or 'Auto'}`!\n\n{_format_mapping_text(mapping)}",
                reply_markup=edit_mapping_menu(mapping)
            )

        elif state == sm.STATE_WS_LAST_EPISODE:
            import re as _re
            mapping_id = state_data.get("mapping_id")
            val = text.strip()
            m_se = _re.match(r"^[sS]?(\d{1,2})\s*[eE\s]+\s*(\d{1,4})$", val)
            if m_se:
                ls, le = int(m_se.group(1)), int(m_se.group(2))
            elif val.isdigit():
                ep_num = int(val)
                ls = 0 if ep_num == 0 else 1
                le = ep_num
            else:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ Invalid format. Send `S03E76`, `76`, or `0` to reset. Send /cancel to go back."
                )
                return
            mapping = update_webseries_config(db, mapping_id, last_season=ls, last_episode=le)
            sm.clear_state(user_id)
            ep_str = f"S{ls:02d}E{le:02d}" if le > 0 else "None (0)"
            await send_log_message(client, f"⚙️ **Webseries Updated**\n• Route: `{mapping.name}`\n• Last Episode: `{ep_str}`")
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ Last Episode updated to `{ep_str}`!\n\n{_format_mapping_text(mapping)}",
                reply_markup=edit_mapping_menu(mapping)
            )

        elif state == sm.STATE_WS_END_EMOJI:
            mapping_id = state_data.get("mapping_id")
            sticker_obj = getattr(message, "sticker", None)
            if sticker_obj and getattr(sticker_obj, "file_id", None):
                new_sticker = sticker_obj.file_id
                label = "Set ✅"
            elif text.strip().lower() in ("none", "clear", "off"):
                new_sticker = None
                label = "None"
            else:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ Please send a **Telegram Sticker** (or send `none` to disable).\n\n"
                    "Send /cancel to go back."
                )
                return
            mapping = update_webseries_config(db, mapping_id, end_emoji=new_sticker)
            sm.clear_state(user_id)
            await send_log_message(client, f"⚙️ **Webseries Updated**\n• Route: `{mapping.name}`\n• End Sticker: `{label}`")
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ Completion Sticker updated to `{label}`!\n\n{_format_mapping_text(mapping)}",
                reply_markup=edit_mapping_menu(mapping)
            )

        elif state == sm.STATE_WS_BATCH_SIZE:
            mapping_id = state_data.get("mapping_id")
            val = text.strip()
            if not val.isdigit() or int(val) < 1:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ Please send a positive number (e.g. `4`). Send /cancel to go back."
                )
                return
            bs = int(val)
            mapping = update_webseries_config(db, mapping_id, batch_size=bs)
            sm.clear_state(user_id)
            await send_log_message(client, f"⚙️ **Webseries Updated**\n• Route: `{mapping.name}`\n• Weekly Episodes: `{bs}`")
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ Weekly Episodes set to `{bs}`!\n\n{_format_mapping_text(mapping)}",
                reply_markup=edit_mapping_menu(mapping)
            )

        elif state == sm.STATE_WS_HEADER_FORMAT:
            mapping_id = state_data.get("mapping_id")
            val = text.strip()
            new_fmt = None if val.lower() in ("default", "reset") else val
            mapping = update_webseries_config(db, mapping_id, header_template=new_fmt)
            sm.clear_state(user_id)
            await send_log_message(client, f"⚙️ **Webseries Updated**\n• Route: `{mapping.name}`\n• Header Format: `{'Default' if not new_fmt else 'Custom'}`")
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ Header Format updated!\n\n{_format_mapping_text(mapping)}",
                reply_markup=edit_mapping_menu(mapping)
            )

        elif state == sm.STATE_WS_WAIT_HOURS:
            mapping_id = state_data.get("mapping_id")
            val = text.strip()
            if not val.isdigit() or int(val) < 0:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ Please send a non-negative integer for hours (e.g. `0`, `2`, `24`). Send /cancel to go back."
                )
                return
            hrs = int(val)
            mapping = update_webseries_config(db, mapping_id, quality_wait_hours=hrs)
            sm.clear_state(user_id)
            lbl = f"{hrs}h" if hrs > 0 else "Off (15s)"
            await send_log_message(client, f"⚙️ **Webseries Quality Wait Updated**\n• Route: `{mapping.name}`\n• Max Wait: `{lbl}`")
            wait_status = get_webseries_wait_status(mapping_id)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ Max Quality Wait set to `{lbl}`!\n\n{_format_ws_wait_text(mapping, wait_status)}",
                reply_markup=ws_wait_menu(mapping, has_buffer=bool(wait_status))
            )

        elif state == sm.STATE_WS_NOTIFY_MINS:
            mapping_id = state_data.get("mapping_id")
            val = text.strip()
            if not val.isdigit() or int(val) < 1:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ Please send a positive number of minutes (e.g. `15`, `60`, `120`). Send /cancel to go back."
                )
                return
            mins = int(val)
            mapping = update_webseries_config(db, mapping_id, wait_notify_interval_mins=mins)
            sm.clear_state(user_id)
            lbl = f"{mins // 60}h" if mins % 60 == 0 else f"{mins}m"
            await send_log_message(client, f"⚙️ **Webseries Notify Interval Updated**\n• Route: `{mapping.name}`\n• Interval: `{lbl}`")
            wait_status = get_webseries_wait_status(mapping_id)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ Notification Interval set to `Every {lbl}`!\n\n{_format_ws_wait_text(mapping, wait_status)}",
                reply_markup=ws_wait_menu(mapping, has_buffer=bool(wait_status))
            )

        elif state == sm.STATE_SET_LOG_CHANNEL:
            if user_id != config.ADMIN_USER_ID:
                sm.clear_state(user_id)
                return
            fwd_chat_id, fwd_title = _extract_forward_chat(message)
            if fwd_chat_id:
                log_chat_id = str(fwd_chat_id)
                log_title = fwd_title or log_chat_id
            elif text.strip().lstrip("-").isdigit():
                log_chat_id = text.strip()
                log_title = log_chat_id
                try:
                    chat_obj = await client.get_chat(int(log_chat_id))
                    log_title = chat_obj.title or log_chat_id
                except Exception:
                    pass
            else:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ Invalid channel. Forward a message from the Log Channel or send its numeric ID (e.g. `-1001234567890`).\n\nSend /cancel to go back."
                )
                return

            set_setting(db, "log_channel_id", log_chat_id)
            set_setting(db, "log_channel_title", log_title)
            sm.clear_state(user_id)
            await send_log_message(client, f"📋 **Log Channel Connected**\n• Channel: `{log_title}` (`{log_chat_id}`)")
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ **Log Channel Updated!**\n\n📍 **Current Log Channel:** `{log_title}` (`{log_chat_id}`)",
                reply_markup=log_channel_menu(True)
            )

        # ── ADD WHITELIST WORD(S) ──────────────────────────────────────────────
        elif state == sm.STATE_ADD_WHITELIST_WORD:
            mapping_id = data.get("mapping_id")
            # Accept comma-separated list of words
            new_words = [w.strip().lower() for w in text.split(",") if w.strip()]
            if not new_words:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "Please type at least one word. Try again or send /cancel."
                )
                return
            f = get_filter(db, mapping_id)
            words = list(f.whitelist_words or [])
            added = []
            for w in new_words:
                if w not in words:  # case-insensitive dedup (stored lowercase)
                    words.append(w)
                    added.append(w)
            update_whitelist(db, mapping_id, words)
            sm.clear_state(user_id)
            added_text = ", ".join(f"`{w}`" for w in added) if added else "_(all already existed)_"
            word_display = _format_word_list(words)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"Added: {added_text}\n\n"
                f"**Whitelist Words**\n\n"
                f"Messages are forwarded ONLY if they contain at least one of these words.\n"
                f"_(Empty = allow all messages)_\n\n"
                + word_display,
                reply_markup=word_list_menu(mapping_id, "white", words)
            )

        # ── ADD BLACKLIST WORD(S) ──────────────────────────────────────────────
        elif state == sm.STATE_ADD_BLACKLIST_WORD:
            mapping_id = data.get("mapping_id")
            # Accept comma-separated list of words
            new_words = [w.strip().lower() for w in text.split(",") if w.strip()]
            if not new_words:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "Please type at least one word. Try again or send /cancel."
                )
                return
            f = get_filter(db, mapping_id)
            words = list(f.blacklist_words or [])
            added = []
            for w in new_words:
                if w not in words:
                    words.append(w)
                    added.append(w)
            update_blacklist(db, mapping_id, words)
            sm.clear_state(user_id)
            added_text = ", ".join(f"`{w}`" for w in added) if added else "_(all already existed)_"
            word_display = _format_word_list(words)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"Added: {added_text}\n\n"
                f"**Blacklist Words**\n\n"
                f"Messages containing ANY of these words will be blocked.\n\n"
                + word_display,
                reply_markup=word_list_menu(mapping_id, "black", words)
            )

        # ─── CUSTOM CAPTION ────────────────────────────────────────────────────────
        elif state == sm.STATE_CUSTOM_CAPTION:
            mapping_id = data.get("mapping_id")
            new_caption = text.strip()
            
            f = get_filter(db, mapping_id)
            if new_caption.upper() == "CLEAR":
                f.custom_caption = None
                db.commit()
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "Custom caption cleared. Original captions will be used.",
                    reply_markup=caption_settings_menu(mapping_id, f)
                )
            else:
                f.custom_caption = new_caption
                db.commit()
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    f"Custom caption updated to:\n\n{new_caption}",
                    reply_markup=caption_settings_menu(mapping_id, f)
                )
            
            sm.clear_state(user_id)

        # ─── ADD REMOVE WORD ───────────────────────────────────────────────────────
        elif state == sm.STATE_ADD_REMOVE_WORD:
            mapping_id = data.get("mapping_id")
            f = get_filter(db, mapping_id)
            words = list(f.remove_words or [])
            
            # Allow splitting by comma or newlines
            new_words = [w.strip() for w in text.replace("\n", ",").split(",") if w.strip()]
            added = []
            for w in new_words:
                if w not in words:
                    words.append(w)
                    added.append(w)
            update_remove_words(db, mapping_id, words)
            sm.clear_state(user_id)
            
            added_text = ", ".join(f"`{w}`" for w in added) if added else "_(all already existed)_"
            word_display = _format_word_list(words)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"Added to remove list: {added_text}\n\n"
                f"**Remove Words**\n\n"
                f"These words/phrases will be removed from forwarded messages:\n\n"
                + word_display,
                reply_markup=remove_words_menu(mapping_id, words)
            )

        # ─── ADMIN ADD AUTH ────────────────────────────────────────────────────────
        elif state == sm.STATE_ADMIN_ADD_AUTH:
            if user_id != config.ADMIN_USER_ID:
                sm.clear_state(user_id)
                return
            
            target_id_str = text.strip()
            if not target_id_str.isdigit():
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ Invalid User ID. Please send a numeric Telegram User ID.\n\n"
                    "Try again or send /cancel."
                )
                return
            
            target_id = int(target_id_str)
            from database.models import User
            target_user = db.query(User).filter(User.telegram_id == target_id).first()
            if not target_user:
                target_user = User(telegram_id=target_id, is_authorized=True)
                db.add(target_user)
            else:
                target_user.is_authorized = True
            db.commit()
            
            sm.clear_state(user_id)
            
            users = get_all_users(db)
            auth_list = []
            for u in users:
                if u.is_authorized:
                    username_display = f"@{u.username}" if u.username else "No Username"
                    role = " (Admin)" if u.telegram_id == config.ADMIN_USER_ID else ""
                    auth_list.append(f"• `{u.telegram_id}` — {username_display}{role}")
            
            auth_list_str = "\n".join(auth_list)
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"✅ **Success!** User `{target_id}` is now authorized.\n\n"
                "👥 **Admin User Access Panel**\n\n"
                f"{auth_list_str}\n\n"
                "Choose an action below to manage access:",
                reply_markup=admin_access_menu()
            )

        # ─── ADMIN REVOKE AUTH ─────────────────────────────────────────────────────
        elif state == sm.STATE_ADMIN_REVOKE_AUTH:
            if user_id != config.ADMIN_USER_ID:
                sm.clear_state(user_id)
                return
            
            target_id_str = text.strip()
            if not target_id_str.isdigit():
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ Invalid User ID. Please send a numeric Telegram User ID.\n\n"
                    "Try again or send /cancel."
                )
                return
            
            target_id = int(target_id_str)
            if target_id == config.ADMIN_USER_ID:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "❌ You cannot revoke your own admin authorization!\n\n"
                    "Try a different User ID or send /cancel."
                )
                return
                
            from database.models import User
            target_user = db.query(User).filter(User.telegram_id == target_id).first()
            if target_user:
                target_user.is_authorized = False
                db.commit()
                msg = f"✅ **Success!** Authorization revoked for User `{target_id}`."
            else:
                msg = f"⚠️ User `{target_id}` was not found in the database, but access is blocked."
            
            sm.clear_state(user_id)
            
            users = get_all_users(db)
            auth_list = []
            for u in users:
                if u.is_authorized:
                    username_display = f"@{u.username}" if u.username else "No Username"
                    role = " (Admin)" if u.telegram_id == config.ADMIN_USER_ID else ""
                    auth_list.append(f"• `{u.telegram_id}` — {username_display}{role}")
            
            auth_list_str = "\n".join(auth_list) if auth_list else "_No users authorized yet._"
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                f"{msg}\n\n"
                "👥 **Admin User Access Panel**\n\n"
                f"{auth_list_str}\n\n"
                "Choose an action below to manage access:",
                reply_markup=admin_access_menu()
            )

        # ─── ADMIN BROADCAST ───────────────────────────────────────────────────────
        elif state == sm.STATE_ADMIN_BROADCAST:
            if user_id != config.ADMIN_USER_ID:
                sm.clear_state(user_id)
                return
            
            sm.clear_state(user_id)
            
            status_msg = await client.send_message(
                chat_id=message.chat.id,
                text="📢 **Starting broadcast...**\nPreparing to send message to all registered users."
            )
            
            users = get_all_users(db)
            success_count = 0
            fail_count = 0
            
            for u in users:
                try:
                    await client.copy_message(
                        chat_id=u.telegram_id,
                        from_chat_id=message.chat.id,
                        message_id=message.id
                    )
                    success_count += 1
                except Exception as ex:
                    print(f"[Broadcast] Failed to send message to {u.telegram_id}: {ex}")
                    fail_count += 1
            
            await status_msg.edit_text(
                f"📢 **Broadcast Completed!**\n\n"
                f"• Successful: `{success_count}`\n"
                f"• Failed: `{fail_count}`\n\n"
                f"Total targeted users: `{len(users)}`"
            )
            
            await client.send_message(
                chat_id=message.chat.id,
                text="🛠️ **Admin Controls & Tools**\n\n"
                     "Manage administrative tasks, monitor system status, and broadcast messages to users.",
                reply_markup=admin_controls_menu()
            )
            
            try:
                await message.delete()
            except Exception:
                pass
            return

        # ─── SET LAST FORWARDED LINK ──────────────────────────────────────────────
        elif state == sm.STATE_SET_LAST_LINK:
            if user_id != config.ADMIN_USER_ID:
                sm.clear_state(user_id)
                return

            source_id = state_data.get("source_id")
            new_link = None

            # Option A: Admin forwarded a message from the source channel
            fwd_chat = getattr(message, "forward_from_chat", None)
            fwd_msg_id = getattr(message, "forward_from_message_id", None)
            if fwd_chat and fwd_msg_id:
                if getattr(fwd_chat, "username", None):
                    new_link = f"https://t.me/{fwd_chat.username}/{fwd_msg_id}"
                elif str(fwd_chat.id).startswith("-100"):
                    new_link = f"https://t.me/c/{str(fwd_chat.id)[4:]}/{fwd_msg_id}"
            elif text:
                chat_ref, msg_id = parse_message_link(text)
                if chat_ref is not None and msg_id is not None:
                    new_link = text.strip()

            if not new_link:
                await _respond_or_edit(
                    client, message.chat.id, message, state_data,
                    "⚠️ **Invalid Message Link**\n\n"
                    "Please send a valid Telegram message link from the **Source Channel** "
                    "(e.g. `https://t.me/c/1234567890/100` or `https://t.me/channel/100`) "
                    "or forward a message from the Source Channel.\n\n"
                    "Send /cancel to go back."
                )
                return

            update_source_last_link(db, source_id, new_link)
            sm.clear_state(user_id)
            source = get_source(db, source_id)
            await send_log_message(client, f"🔗 **Last Source Link Updated**\n• Source: `{source.title or source.chat_id}`\n• Link: {new_link}")
            await _respond_or_edit(
                client, message.chat.id, message, state_data,
                "✅ **Last Source Message Link Updated!**\n\n" + _format_forward_dashboard_detail(source),
                reply_markup=forward_dashboard_detail_menu(source.id),
            )
            return



    except Exception as e:
        print(f"[Text Handler Error] state={state} error={e}")
        import traceback; traceback.print_exc()
        await message.reply(f"Something went wrong: {str(e)[:200]}")
    finally:
        db.close()


# ─── HELPER FUNCTIONS ──────────────────────────────────────────────────────────

def _extract_forward_chat(message):
    """
    Extract chat_id and title from a forwarded message.
    Works for forwarded channel posts and group messages.
    Returns (chat_id, title) or (None, None).
    """
    # Forwarded from a channel or supergroup
    fwd_chat = getattr(message, "forward_from_chat", None)
    if fwd_chat:
        chat_id = fwd_chat.id
        title   = fwd_chat.title or fwd_chat.username or str(fwd_chat.id)
        return chat_id, title

    # Forwarded from a hidden user (anonymous admin, etc.) with sender_chat
    sender_chat = getattr(message, "sender_chat", None)
    if sender_chat:
        chat_id = sender_chat.id
        title   = sender_chat.title or sender_chat.username or str(sender_chat.id)
        return chat_id, title

    return None, None


async def _validate_bot_token(token: str) -> str | None:
    """
    Validate a bot token using the Telegram HTTP Bot API (getMe).
    This does NOT start a Pyrogram client, so no startup message is sent.
    Returns the bot's display name or None if invalid.
    """
    try:
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.get(f"https://api.telegram.org/bot{token}/getMe")
            data = r.json()
            if data.get("ok"):
                me = data["result"]
                return f"@{me['username']}" if me.get("username") else me.get("first_name", "Bot")
    except Exception as e:
        print(f"[validate_bot_token] Error: {e}")
    return None


def _format_word_list(words: list) -> str:
    """
    Format a word list as a copyable monospace block.
    
    - If empty: shows a placeholder
    - If words exist: shows them comma-separated in a code block
      so the user can tap to copy the full list and append new words.
    
    Example output:
        `word1, word2, word3`
        _(tap to copy — then add new words with commas)_
    """
    if not words:
        return "_No words added yet._"
    csv = ", ".join(words)
    return f"`{csv}`\n_Tap above to copy — add new words separated by commas_"

