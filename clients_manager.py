from pyrogram import Client
from forwarder.message_handler import handle_new_message
import config
import datetime

# Active forwarding clients: { mapping_id: pyrogram.Client }
_active_clients: dict = {}
_starting_mappings: set = set()
_active_clients_start_time: dict = {}


def _fix_chat_id(chat_id: int) -> int:
    """
    Returns the chat_id directly. Previously modified newer Telegram channel IDs
    starting with -1003, but this corrupted valid 12-digit IDs.
    """
    return chat_id


def is_mapping_running(mapping_id: int) -> bool:
    return mapping_id in _active_clients


def get_mapping_uptime(mapping_id: int) -> str:
    if mapping_id not in _active_clients_start_time:
        return ""
    start_time = _active_clients_start_time[mapping_id]
    delta = datetime.datetime.now() - start_time
    
    seconds = int(delta.total_seconds())
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    
    parts = []
    if days > 0:
        parts.append(f"{days}d")
    if hours > 0:
        parts.append(f"{hours}h")
    if minutes > 0:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    
    return " ".join(parts)


async def start_mapping_client(mapping, account):
    """
    Start a Pyrogram client for a given mapping.
    Pre-resolves all source and destination peers so Pyrogram
    can forward messages without 'Peer id invalid' errors.
    """
    if mapping.id in _active_clients or mapping.id in _starting_mappings:
        print(f"[ClientsManager] Mapping {mapping.id} already running or starting.")
        return

    _starting_mappings.add(mapping.id)
    try:
        session_name = f"mapping_{mapping.id}_acc_{account.id}"

        if account.is_bot:
            client = Client(
                session_name,
                api_id=config.API_ID,
                api_hash=config.API_HASH,
                bot_token=account.session_string,
                in_memory=True,
            )
        else:
            client = Client(
                session_name,
                api_id=config.API_ID,
                api_hash=config.API_HASH,
                session_string=account.session_string,
                in_memory=True,
            )

        _mapping_id = mapping.id

        @client.on_message()
        async def _on_message(cli, message):
            await handle_new_message(cli, message, _mapping_id)

        await client.start()

        # ── Pre-resolve all source and destination peers ───────────────────────────
        # This is critical for bots: Pyrogram must know about a channel
        # before it can send messages to it. get_chat() populates the session cache.
        all_chat_ids = (
            [sl.source.chat_id for sl in mapping.source_links] +
            [dl.destination.chat_id for dl in mapping.destination_links]
        )
        for chat_id in all_chat_ids:
            fixed_id = _fix_chat_id(chat_id)
            if not account.is_bot:
                try:
                    await client.join_chat(fixed_id)
                    print(f"[ClientsManager] Userbot joined/verified chat: {fixed_id}")
                except Exception as je:
                    je_str = str(je)
                    if "USER_ALREADY_PARTICIPANT" in je_str or "UserAlreadyParticipant" in je_str:
                        print(f"[ClientsManager] Userbot already in chat: {fixed_id}")
                    else:
                        print(f"[ClientsManager] Userbot join_chat warning for {fixed_id}: {je}")
            try:
                chat = await client.get_chat(fixed_id)
                print(f"[ClientsManager] Resolved: {chat.title} ({fixed_id})")
            except Exception as e:
                print(f"[ClientsManager] Warning: could not resolve {fixed_id}: {e}")

        client.account_id = account.id
        _active_clients[mapping.id] = client
        _active_clients_start_time[mapping.id] = datetime.datetime.now()
        print(f"[ClientsManager] Mapping {mapping.id} started (account: {account.name})")
    finally:
        _starting_mappings.discard(mapping.id)


def stop_mapping_client(mapping_id: int):
    if mapping_id not in _active_clients:
        return

    client = _active_clients.pop(mapping_id)
    _active_clients_start_time.pop(mapping_id, None)

    import asyncio
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.ensure_future(client.stop())
        else:
            loop.run_until_complete(client.stop())
    except Exception as e:
        print(f"[ClientsManager] Error stopping mapping {mapping_id}: {e}")

    print(f"[ClientsManager] Mapping {mapping_id} stopped.")


async def stop_all_clients():
    for mapping_id in list(_active_clients.keys()):
        stop_mapping_client(mapping_id)


async def send_test_message(account, target_user_id: int) -> bool:
    """
    Send a test message to target_user_id from the given account.
    If the account is already running in one of the active mappings,
    it reuse the active client. Otherwise, it starts a temporary
    client, sends the message, and stops it.
    """
    # Try to find if there is an active client for this account
    for cli in _active_clients.values():
        if getattr(cli, "account_id", None) == account.id:
            await cli.send_message(
                chat_id=target_user_id,
                text=(
                    f"👋 **Test Connection Successful!**\n\n"
                    f"This is a test message from the bot/userbot **{account.name}**.\n"
                    f"Status: **Running & Connected** 🟢"
                )
            )
            return True

    # Otherwise, start a temporary client
    session_name = f"test_temp_{account.id}"
    if account.is_bot:
        temp_client = Client(
            session_name,
            api_id=config.API_ID,
            api_hash=config.API_HASH,
            bot_token=account.session_string,
            in_memory=True,
        )
    else:
        temp_client = Client(
            session_name,
            api_id=config.API_ID,
            api_hash=config.API_HASH,
            session_string=account.session_string,
            in_memory=True,
        )

    await temp_client.start()
    try:
        await temp_client.send_message(
            chat_id=target_user_id,
            text=(
                f"👋 **Test Connection Successful!**\n\n"
                f"This is a test message from the bot/userbot **{account.name}**.\n"
                f"Status: **Connected (Temporary session)** 🟡"
            )
        )
        return True
    finally:
        await temp_client.stop()


async def send_mapping_test(mapping, account, target_user_id: int) -> dict:
    """
    Send a test message to all configured source and destination channels
    for a mapping, using either the active client or a temporary client.
    Returns a dict with lists of source and destination test results.
    """
    # 1. Find active client or create temporary one
    client = None
    is_temp = False
    for cli in _active_clients.values():
        if getattr(cli, "account_id", None) == account.id:
            client = cli
            break

    if not client:
        is_temp = True
        session_name = f"test_temp_{account.id}"
        if account.is_bot:
            client = Client(
                session_name,
                api_id=config.API_ID,
                api_hash=config.API_HASH,
                bot_token=account.session_string,
                in_memory=True,
            )
        else:
            client = Client(
                session_name,
                api_id=config.API_ID,
                api_hash=config.API_HASH,
                session_string=account.session_string,
                in_memory=True,
            )
        await client.start()

    results = {"sources": [], "destinations": []}
    bot_display_name = account.name.lstrip('@')
    bot_username = f"@{bot_display_name}" if account.is_bot else bot_display_name

    try:
        # Pre-resolve peers if they aren't already resolved
        all_chat_ids = (
            [sl.source.chat_id for sl in mapping.source_links] +
            [dl.destination.chat_id for dl in mapping.destination_links]
        )
        for chat_id in all_chat_ids:
            fixed_id = _fix_chat_id(chat_id)
            if not account.is_bot:
                try:
                    await client.join_chat(fixed_id)
                except Exception:
                    pass
            try:
                await client.get_chat(fixed_id)
            except Exception:
                pass

        # Test Sources
        for sl in mapping.source_links:
            source = sl.source
            label = source.title or str(source.chat_id)
            fixed_id = _fix_chat_id(source.chat_id)
            try:
                # Try to send a test message to the source channel
                await client.send_message(
                    chat_id=fixed_id,
                    text=(
                        f"⚡ **Auto-Forward Test Connection**\n\n"
                        f"This channel is successfully connected as a source channel!\n\n"
                        f"📂 **Route:** {mapping.name}\n"
                        f"📥 **Source Channel:** **{label}**\n"
                        f"🤖 **Forwarding Client:** **{bot_username}**"
                    )
                )
                results["sources"].append({
                    "title": label,
                    "chat_id": source.chat_id,
                    "success": True,
                    "error": None
                })
            except Exception as e:
                # If sending message fails (e.g. ChatWriteForbidden because the bot has read-only access),
                # we fall back to get_chat (read verification) which is enough for forwarding.
                try:
                    await client.get_chat(fixed_id)
                    results["sources"].append({
                        "title": label,
                        "chat_id": source.chat_id,
                        "success": True,
                        "error": f"Read OK, but cannot send message (may be read-only): {e}"
                    })
                except Exception as read_err:
                    results["sources"].append({
                        "title": label,
                        "chat_id": source.chat_id,
                        "success": False,
                        "error": str(read_err)
                    })

        # Test Destinations
        for dl in mapping.destination_links:
            dest = dl.destination
            label = dest.title or str(dest.chat_id)
            fixed_id = _fix_chat_id(dest.chat_id)
            try:
                sources_str = ", ".join([f"**{sl.source.title}**" for sl in mapping.source_links]) if mapping.source_links else "None"
                
                await client.send_message(
                    chat_id=fixed_id,
                    text=(
                        f"⚡ **Auto-Forward Test Connection**\n\n"
                        f"This channel is successfully connected as a destination channel!\n\n"
                        f"📂 **Route:** {mapping.name}\n"
                        f"📥 **Source Channel(s):** {sources_str}\n"
                        f"📤 **Destination Channel:** **{label}**\n"
                        f"🤖 **Forwarding Client:** **{bot_username}**"
                    )
                )
                results["destinations"].append({
                    "title": label,
                    "chat_id": dest.chat_id,
                    "success": True,
                    "error": None
                })
            except Exception as e:
                results["destinations"].append({
                    "title": label,
                    "chat_id": dest.chat_id,
                    "success": False,
                    "error": str(e)
                })

        # Also send a summary/confirmation to the admin
        summary_text = (
            f"👋 **Route Connection Test Finished**\n\n"
            f"Route: `{mapping.name}`\n"
            f"Assigned Bot: **{account.name}**\n"
            f"Session: {'Running Live' if not is_temp else 'Temporary'}\n\n"
            f"Test messages have been sent to your configured channels."
        )
        try:
            await client.send_message(chat_id=target_user_id, text=summary_text)
        except Exception:
            pass

    finally:
        if is_temp:
            await client.stop()

    return results


# Legacy helpers
async def start_account_client(account, api_id, api_hash):
    pass

async def stop_account_client(account_id: int):
    pass
