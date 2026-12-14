import asyncio
import re
from datetime import datetime
from pyrogram import Client
import config
from database.crud import (
    get_session,
    get_source,
    record_forward_success,
    record_source_processed,
    record_destination_forwarded,
)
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


async def _forward_source_batch(
    client,
    msgs,
    source_chat_id: int,
    mappings: list,
    db_session,
) -> tuple[int, int, str | None]:
    """
    Process a batch of source messages through all target mappings (same logic as live forward).
    Updates Source.last_processed_link for every processed message, and increments
    Destination.forwarded_count for each target that receives a file.
    Returns (processed_count, forwarded_count, latest_source_link).
    """
    from forwarder.message_handler import _process_message_content, _forward_message, _fix_chat_id
    from clients_manager import _active_clients

    valid_msgs = [
        m for m in msgs
        if m is not None and not getattr(m, "empty", False) and not getattr(m, "service", False)
    ]
    valid_msgs.sort(key=lambda m: m.id)

    processed = 0
    forwarded = 0
    latest_link = None

    for message in valid_msgs:
        msg_link = build_message_link(message)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for mapping in mappings:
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

            # Use the mapping's own active client if running, otherwise the catchup client
            send_client = _active_clients.get(mapping.id) or client

            forwarded_any = False
            for dest_link in mapping.destination_links:
                dest = dest_link.destination
                dest_id = _fix_chat_id(dest.chat_id)
                use_tag = getattr(mapping.filters, "forward_tag", True)
                if should_copy:
                    use_tag = False
                try:
                    await _forward_message(
                        send_client,
                        message,
                        dest_id,
                        use_forward_tag=use_tag,
                        new_caption=new_caption,
                        new_text=new_text,
                    )
                    record_destination_forwarded(db_session, dest.id)
                    forwarded += 1
                    forwarded_any = True
                    await asyncio.sleep(0.3)
                except Exception as e:
                    print(f"[Catchup] Mapping {mapping.id} -> Error to {dest_id}: {e}")

            if forwarded_any:
                record_forward_success(db_session, mapping.id, msg_link, now_str)

        record_source_processed(db_session, source_chat_id, msg_link, now_str)
        processed += 1
        if msg_link:
            latest_link = msg_link

    return processed, forwarded, latest_link


async def _probe_and_forward(
    client,
    source_chat_id: int,
    start_id: int,
    mappings: list,
    db_session,
    batch_size: int = 100,
) -> tuple[int, int, str | None]:
    """Probe message IDs forward in batches until an empty batch is reached."""
    total_processed = 0
    total_forwarded = 0
    latest_link = None
    cur = start_id
    while True:
        batch_ids = list(range(cur, cur + batch_size))
        msgs = await client.get_messages(source_chat_id, message_ids=batch_ids)
        if not isinstance(msgs, list):
            msgs = [msgs]
        if not any(m is not None and not getattr(m, "empty", False) for m in msgs):
            break
        p_cnt, f_cnt, new_link = await _forward_source_batch(
            client, msgs, source_chat_id, mappings, db_session
        )
        total_processed += p_cnt
        total_forwarded += f_cnt
        if new_link:
            latest_link = new_link
        cur += batch_size
    return total_processed, total_forwarded, latest_link


async def catchup_source_messages(
    source_id: int,
    app_client=None,
    is_startup: bool = False,
) -> dict:
    """
    Identify and forward any messages sent in a Source channel after source.last_processed_link.
    Applies all active routes (or all configured routes on manual run) linked to this Source.
    If last_processed_link is empty and is_startup=True, notifies config.ADMIN_USER_ID.
    """
    from clients_manager import _active_clients

    db_session = get_session()
    temp_client = None
    try:
        source = get_source(db_session, source_id)
        if not source:
            return {"status": "not_found", "processed": 0, "forwarded": 0, "error": "Source not found."}

        src_title = source.title or str(source.chat_id)

        if not source.last_processed_link:
            if is_startup and app_client and config.ADMIN_USER_ID != 0:
                try:
                    await app_client.send_message(
                        chat_id=config.ADMIN_USER_ID,
                        text=(
                            f"⚠️ **Warning: Last Message Link is Empty**\n\n"
                            f"Source channel **{src_title}** has no Last Processed Message Link configured.\n"
                            f"Please open **Admin Controls → Forward Dashboard** to set the last message link "
                            f"so missed messages during downtime can be forwarded automatically."
                        ),
                    )
                except Exception as e:
                    print(f"[Catchup] Failed to notify admin about empty link for source {source.id}: {e}")
            return {"status": "empty_link", "processed": 0, "forwarded": 0, "error": "Last message link is empty."}

        chat_ref, last_msg_id = parse_message_link(source.last_processed_link)
        if chat_ref is None or last_msg_id is None:
            if is_startup and app_client and config.ADMIN_USER_ID != 0:
                try:
                    await app_client.send_message(
                        chat_id=config.ADMIN_USER_ID,
                        text=(
                            f"⚠️ **Invalid Last Message Link**\n\n"
                            f"Source channel **{src_title}** has an invalid link:\n`{source.last_processed_link}`\n"
                            f"Please update it in **Admin Controls → Forward Dashboard**."
                        ),
                    )
                except Exception as e:
                    print(f"[Catchup] Failed to notify admin about invalid link for source {source.id}: {e}")
            return {"status": "invalid_link", "processed": 0, "forwarded": 0, "error": "Invalid last message link format."}

        mappings = [
            sl.mapping for sl in source.mapping_links
            if sl.mapping and sl.mapping.is_active and sl.mapping.account and sl.mapping.destination_links
        ]
        if not mappings and not is_startup:
            mappings = [
                sl.mapping for sl in source.mapping_links
                if sl.mapping and sl.mapping.account and sl.mapping.destination_links
            ]
        if not mappings:
            return {
                "status": "no_mapping",
                "processed": 0,
                "forwarded": 0,
                "error": "No route with an assigned bot and destination is linked to this source.",
            }

        # Reuse an active client if available, otherwise start a temporary client
        client = None
        account = mappings[0].account
        for m in mappings:
            if m.id in _active_clients:
                client = _active_clients[m.id]
                account = m.account
                break

        if not client:
            session_name = f"catchup_src_{source.id}_{account.id}"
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

            for m in mappings:
                for dl in m.destination_links:
                    try:
                        await client.get_chat(dl.destination.chat_id)
                    except Exception:
                        pass

        try:
            source_chat = await client.get_chat(chat_ref)
        except Exception as e:
            return {"status": "error", "processed": 0, "forwarded": 0, "error": f"Could not access source chat: {e}"}

        total_processed = 0
        total_forwarded = 0
        latest_link = source.last_processed_link
        batch_size = 100

        if not account.is_bot:
            top_id = None
            try:
                async for m in client.get_chat_history(source_chat.id, limit=1):
                    top_id = m.id
                    break
            except Exception as e:
                print(f"[Catchup] get_chat_history failed for source {source.id}: {e}")

            if top_id is not None:
                if top_id <= last_msg_id:
                    return {"status": "ok", "processed": 0, "forwarded": 0, "last_link": latest_link}

                for cur in range(last_msg_id + 1, top_id + 1, batch_size):
                    batch_ids = list(range(cur, min(cur + batch_size, top_id + 1)))
                    msgs = await client.get_messages(source_chat.id, message_ids=batch_ids)
                    if not isinstance(msgs, list):
                        msgs = [msgs]
                    p_cnt, f_cnt, new_link = await _forward_source_batch(
                        client, msgs, source.chat_id, mappings, db_session
                    )
                    total_processed += p_cnt
                    total_forwarded += f_cnt
                    if new_link:
                        latest_link = new_link
            else:
                p_cnt, f_cnt, new_link = await _probe_and_forward(
                    client, source_chat.id, last_msg_id + 1, mappings, db_session, batch_size
                )
                total_processed += p_cnt
                total_forwarded += f_cnt
                if new_link:
                    latest_link = new_link
        else:
            p_cnt, f_cnt, new_link = await _probe_and_forward(
                client, source_chat.id, last_msg_id + 1, mappings, db_session, batch_size
            )
            total_processed += p_cnt
            total_forwarded += f_cnt
            if new_link:
                latest_link = new_link

        if is_startup and total_processed > 0 and app_client and config.ADMIN_USER_ID != 0:
            try:
                await app_client.send_message(
                    chat_id=config.ADMIN_USER_ID,
                    text=(
                        f"✅ **Auto-Catchup Complete**\n\n"
                        f"📡 **Source:** `{src_title}`\n"
                        f"• **Messages Processed:** `{total_processed}`\n"
                        f"• **Files Forwarded:** `{total_forwarded}`\n"
                        f"• **Updated Last Link:** {latest_link}"
                    ),
                )
            except Exception as e:
                print(f"[Catchup] Failed to notify admin after startup catchup for source {source.id}: {e}")

        return {
            "status": "ok",
            "processed": total_processed,
            "forwarded": total_forwarded,
            "last_link": latest_link,
        }

    except Exception as e:
        print(f"[Catchup] Unexpected error for source {source_id}: {e}")
        return {"status": "error", "processed": 0, "forwarded": 0, "error": str(e)}
    finally:
        if temp_client:
            try:
                await temp_client.stop()
            except Exception:
                pass
        db_session.close()
