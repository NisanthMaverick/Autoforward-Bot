import asyncio
import re
from datetime import datetime
from pyrogram import Client
import config
from database.crud import get_session, get_mapping, record_forward_success
from forwarder.filters import passes_filters


def build_message_link(message) -> str | None:
    """Build a Telegram message link (t.me/username/id or t.me/c/id/id) from a Pyrogram Message."""
    if not message:
        return None
    link = getattr(message, "link", None)
    if link:
        return link
    chat = getattr(message, "chat", None)
    if not chat or not getattr(message, "id", None):
        return None
    username = getattr(chat, "username", None)
    if username:
        return f"https://t.me/{username}/{message.id}"
    cid_str = str(chat.id)
    if cid_str.startswith("-100"):
        return f"https://t.me/c/{cid_str[4:]}/{message.id}"
    return None


def parse_message_link(link: str) -> tuple[int | str | None, int | None]:
    """
    Parse a Telegram message link into (chat_ref, message_id).
    Supports:
      - https://t.me/c/1234567890/456  -> (-1001234567890, 456)
      - https://t.me/channel_name/456 -> ("channel_name", 456)
      - Optional query strings (?single, ?comment=...) and topic/thread IDs
    Returns (None, None) if invalid.
    """
    if not link:
        return None, None
    clean = link.strip().split("?")[0].rstrip("/")

    m_priv = re.match(
        r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/c/(\d+)(?:/\d+)?/(\d+)$",
        clean,
        re.IGNORECASE,
    )
    if m_priv:
        return int(f"-100{m_priv.group(1)}"), int(m_priv.group(2))

    m_pub = re.match(
        r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/([a-zA-Z0-9_]{3,})(?:/\d+)?/(\d+)$",
        clean,
        re.IGNORECASE,
    )
    if m_pub and m_pub.group(1).lower() != "c":
        return m_pub.group(1), int(m_pub.group(2))

    return None, None


async def _forward_batch(client, msgs, mapping, db_session) -> tuple[int, str | None]:
    """Filter and forward a sorted list of messages for a mapping."""
    from forwarder.message_handler import _process_message_content, _forward_message, _fix_chat_id

    valid_msgs = [
        m for m in msgs
        if m is not None and not getattr(m, "empty", False) and not getattr(m, "service", False)
    ]
    valid_msgs.sort(key=lambda m: m.id)

    forwarded = 0
    latest_link = None

    for message in valid_msgs:
        if not passes_filters(message, mapping.filters):
            continue

        content_info = _process_message_content(message, mapping.filters)
        new_caption = content_info["new_caption"]
        new_text = content_info["new_text"]
        should_copy = content_info["should_copy"]

        if mapping.delay > 0:
            await asyncio.sleep(mapping.delay)
        else:
            await asyncio.sleep(0.5)

        forwarded_any = False
        for dest_link in mapping.destination_links:
            dest_id = _fix_chat_id(dest_link.destination.chat_id)
            use_tag = getattr(mapping.filters, "forward_tag", True)
            if should_copy:
                use_tag = False
            try:
                await _forward_message(
                    client,
                    message,
                    dest_id,
                    use_forward_tag=use_tag,
                    new_caption=new_caption,
                    new_text=new_text,
                )
                forwarded_any = True
                await asyncio.sleep(0.3)
            except Exception as e:
                print(f"[Catchup] Mapping {mapping.id} -> Error to {dest_id}: {e}")

        if forwarded_any:
            msg_link = build_message_link(message)
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            record_forward_success(db_session, mapping.id, msg_link, now_str)
            forwarded += 1
            if msg_link:
                latest_link = msg_link

    return forwarded, latest_link


async def _probe_and_forward(client, chat_id: int, start_id: int, mapping, db_session, batch_size: int = 100) -> tuple[int, str | None]:
    """Probe message IDs forward in batches until an empty batch is reached."""
    total_forwarded = 0
    latest_link = None
    cur = start_id
    while True:
        batch_ids = list(range(cur, cur + batch_size))
        msgs = await client.get_messages(chat_id, message_ids=batch_ids)
        if not isinstance(msgs, list):
            msgs = [msgs]
        if not any(m is not None and not getattr(m, "empty", False) for m in msgs):
            break
        cnt, new_link = await _forward_batch(client, msgs, mapping, db_session)
        total_forwarded += cnt
        if new_link:
            latest_link = new_link
        cur += batch_size
    return total_forwarded, latest_link


async def catchup_mapping_messages(
    mapping_id: int,
    app_client=None,
    is_startup: bool = False,
) -> dict:
    """
    Identify and forward any messages sent after mapping.last_forwarded_link.
    If last_forwarded_link is empty and is_startup=True, notifies config.ADMIN_USER_ID.
    """
    from clients_manager import _active_clients

    db_session = get_session()
    temp_client = None
    try:
        mapping = get_mapping(db_session, mapping_id)
        if not mapping:
            return {"status": "not_found", "forwarded": 0, "error": "Route not found."}
        if not mapping.account:
            return {"status": "no_account", "forwarded": 0, "error": "No forwarding bot/userbot assigned."}
        if not mapping.destination_links:
            return {"status": "no_dests", "forwarded": 0, "error": "No destination channels configured."}

        if not mapping.last_forwarded_link:
            if is_startup and app_client and config.ADMIN_USER_ID != 0:
                try:
                    await app_client.send_message(
                        chat_id=config.ADMIN_USER_ID,
                        text=(
                            f"⚠️ **Last Message Link is Empty**\n\n"
                            f"Route **{mapping.name}** has no Last Forwarded Message Link configured.\n"
                            f"Please update it in **Admin Controls → Forward Dashboard** so missed messages "
                            f"can be identified and forwarded automatically on restart."
                        ),
                    )
                except Exception as e:
                    print(f"[Catchup] Failed to notify admin about empty link for {mapping.id}: {e}")
            return {"status": "empty_link", "forwarded": 0, "error": "Last message link is empty."}

        chat_ref, last_msg_id = parse_message_link(mapping.last_forwarded_link)
        if chat_ref is None or last_msg_id is None:
            if is_startup and app_client and config.ADMIN_USER_ID != 0:
                try:
                    await app_client.send_message(
                        chat_id=config.ADMIN_USER_ID,
                        text=(
                            f"⚠️ **Invalid Last Message Link**\n\n"
                            f"Route **{mapping.name}** has an invalid link:\n`{mapping.last_forwarded_link}`\n"
                            f"Please update it in **Admin Controls → Forward Dashboard**."
                        ),
                    )
                except Exception as e:
                    print(f"[Catchup] Failed to notify admin about invalid link for {mapping.id}: {e}")
            return {"status": "invalid_link", "forwarded": 0, "error": "Invalid last message link format."}

        account = mapping.account
        client = _active_clients.get(mapping_id)
        if not client:
            session_name = f"catchup_temp_{mapping.id}_{account.id}"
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
            client = temp_client

            # Pre-resolve destination peers for temporary client
            for dl in mapping.destination_links:
                try:
                    await client.get_chat(dl.destination.chat_id)
                except Exception:
                    pass

        try:
            source_chat = await client.get_chat(chat_ref)
        except Exception as e:
            return {"status": "error", "forwarded": 0, "error": f"Could not access source chat: {e}"}

        total_forwarded = 0
        latest_link = mapping.last_forwarded_link
        batch_size = 100

        if not account.is_bot:
            top_id = None
            try:
                async for m in client.get_chat_history(source_chat.id, limit=1):
                    top_id = m.id
                    break
            except Exception as e:
                print(f"[Catchup] get_chat_history failed for {mapping.id}: {e}")

            if top_id is not None:
                if top_id <= last_msg_id:
                    return {"status": "ok", "forwarded": 0, "last_link": latest_link}

                for cur in range(last_msg_id + 1, top_id + 1, batch_size):
                    batch_ids = list(range(cur, min(cur + batch_size, top_id + 1)))
                    msgs = await client.get_messages(source_chat.id, message_ids=batch_ids)
                    if not isinstance(msgs, list):
                        msgs = [msgs]
                    cnt, new_link = await _forward_batch(client, msgs, mapping, db_session)
                    total_forwarded += cnt
                    if new_link:
                        latest_link = new_link
            else:
                cnt, new_link = await _probe_and_forward(client, source_chat.id, last_msg_id + 1, mapping, db_session, batch_size)
                total_forwarded += cnt
                if new_link:
                    latest_link = new_link
        else:
            cnt, new_link = await _probe_and_forward(client, source_chat.id, last_msg_id + 1, mapping, db_session, batch_size)
            total_forwarded += cnt
            if new_link:
                latest_link = new_link

        if is_startup and total_forwarded > 0 and app_client and config.ADMIN_USER_ID != 0:
            try:
                await app_client.send_message(
                    chat_id=config.ADMIN_USER_ID,
                    text=(
                        f"✅ **Auto-Catchup Complete**\n\n"
                        f"Route **{mapping.name}** identified and forwarded **{total_forwarded}** "
                        f"missed message(s) after restart.\n"
                        f"🔗 **Updated Last Link:** {latest_link}"
                    ),
                )
            except Exception as e:
                print(f"[Catchup] Failed to notify admin after startup catchup for {mapping.id}: {e}")

        return {"status": "ok", "forwarded": total_forwarded, "last_link": latest_link}

    except Exception as e:
        print(f"[Catchup] Unexpected error for mapping {mapping_id}: {e}")
        return {"status": "error", "forwarded": 0, "error": str(e)}
    finally:
        if temp_client:
            try:
                await temp_client.stop()
            except Exception:
                pass
        db_session.close()
