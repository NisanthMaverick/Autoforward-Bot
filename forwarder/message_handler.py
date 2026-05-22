import asyncio
from database.crud import get_session, get_active_mappings_for_source
from forwarder.filters import passes_filters


def _fix_chat_id(chat_id: int) -> int:
    """
    Returns the chat_id directly. Previously modified newer Telegram channel IDs
    starting with -1003, but this corrupted valid 12-digit IDs.
    """
    return chat_id


async def handle_new_message(client, message, mapping_id: int):
    """
    Called whenever a forwarding client receives a new message.
    Routes the message to all configured destinations if it passes filters.
    """
    chat_id = message.chat.id

    db_session = get_session()
    try:
        all_active = get_active_mappings_for_source(db_session, chat_id)
        mappings = [m for m in all_active if m.id == mapping_id]

        for mapping in mappings:
            if not passes_filters(message, mapping.filters):
                continue

            for dest_link in mapping.destination_links:
                dest = dest_link.destination
                dest_id = _fix_chat_id(dest.chat_id)
                use_tag = getattr(mapping.filters, "forward_tag", True)
                try:
                    await _forward_message(client, message, dest_id, use_forward_tag=use_tag)
                    await asyncio.sleep(0.3)
                except Exception as e:
                    print(f"[Forwarder] Mapping {mapping_id} -> Error to {dest_id}: {e}")

    finally:
        db_session.close()


async def _forward_message(client, message, dest_id: int, use_forward_tag: bool = True):
    """
    Forward a message to a destination.
    1. Pre-resolve the peer (populates session cache).
    2. Try forward_messages (keeps original appearance) if use_forward_tag is True.
    3. Fallback to copy (resends as new message).
    4. Fallback to send_cached_media (for media bypass).
    5. Fallback to send_message (for text bypass).
    """
    # Pre-resolve the destination peer
    try:
        await client.get_chat(dest_id)
    except Exception:
        pass

    src_id = _fix_chat_id(message.chat.id)

    # Try forwarding
    e1 = None
    if use_forward_tag:
        try:
            await client.forward_messages(
                chat_id=dest_id,
                from_chat_id=src_id,
                message_ids=message.id
            )
            return
        except Exception as e:
            e1 = e
            print(f"[Forwarder] forward_messages failed ({dest_id}): {e1}, trying copy...")

    # Fallback 1: copy using client.copy_message with normalized source chat id
    try:
        await client.copy_message(
            chat_id=dest_id,
            from_chat_id=src_id,
            message_id=message.id
        )
        return
    except Exception as e2:
        print(f"[Forwarder] copy_message failed ({dest_id}): {e2}, trying send_cached_media...")

    # Fallback 2: if it has media, try sending cached media using file_id (VJ-Forward-Bot style)
    if message.media:
        try:
            media_type = message.media.value if hasattr(message.media, "value") else str(message.media)
            media_obj = getattr(message, media_type, None)
            if media_obj:
                file_id = getattr(media_obj, "file_id", None)
                if file_id:
                    caption_html = message.caption.html if message.caption else None
                    await client.send_cached_media(
                        chat_id=dest_id,
                        file_id=file_id,
                        caption=caption_html
                    )
                    return
        except Exception as e3:
            print(f"[Forwarder] send_cached_media failed ({dest_id}): {e3}, trying direct send_message...")

    # Fallback 3: if it has text or caption, try sending as a plain text message
    text_content = message.text or message.caption
    if text_content:
        try:
            # If it's a Message object with formatting, we try to preserve html/markdown
            text_str = text_content.html if hasattr(text_content, "html") else str(text_content)
            await client.send_message(
                chat_id=dest_id,
                text=text_str
            )
            return
        except Exception as e4:
            print(f"[Forwarder] send_message fallback failed ({dest_id}): {e4}")
            raise e4
    else:
        # Re-raise copy_message error if no fallback worked
        raise e2
