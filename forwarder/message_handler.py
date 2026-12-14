import asyncio
import re
from datetime import datetime
from database.crud import (
    get_session,
    get_active_mappings_for_source,
    record_forward_success,
    record_source_processed,
    record_destination_forwarded,
)
from forwarder.filters import passes_filters
from forwarder.catchup import build_message_link, get_message_signature, get_message_label
from forwarder.webseries import enqueue_webseries_message
from forwarder.logger import send_log_message


def _fix_chat_id(chat_id: int) -> int:
    """
    Returns the chat_id directly. Previously modified newer Telegram channel IDs
    starting with -1003, but this corrupted valid 12-digit IDs.
    """
    return chat_id


def _clean_caption(caption: str) -> str:
    if not caption:
        return ""
    
    # 1. Remove Telegram links like https://t.me/channel_name, t.me/channel_name
    caption = re.sub(r'(https?://)?(www\.)?(t|telegram)\.me/[a-zA-Z0-9_]{5,}', '', caption)
    
    # 2. Remove standard usernames like @username
    caption = re.sub(r'@[a-zA-Z0-9_]+', '', caption)
    
    # 3. Clean up extra whitespace/newlines left after removal
    caption = re.sub(r' +', ' ', caption)
    caption = re.sub(r'\n\s*\n', '\n', caption)
    return caption.strip()


def _remove_custom_words(text: str, remove_words: list) -> str:
    if not text or not remove_words:
        return text
    for word in remove_words:
        if not word:
            continue
        # Case-insensitive replacement of the exact word/phrase
        pattern = re.compile(re.escape(word), re.IGNORECASE)
        text = pattern.sub("", text)
    # Clean up whitespace/newlines
    text = re.sub(r' +', ' ', text)
    text = re.sub(r'\n\s*\n', '\n', text)
    return text.strip()


def _process_message_content(message, filters):
    """
    Processes the message caption/text based on filters (custom_caption, remove_mentions, remove_words).
    Returns a dict with:
      - 'new_caption': modified caption string if media and modified, else None
      - 'new_text': modified text string if text message and modified, else None
      - 'should_copy': True if we had to modify and thus must bypass native forwarding
    """
    if not filters:
        return {"new_caption": None, "new_text": None, "should_copy": False}

    custom_caption = getattr(filters, "custom_caption", None)
    remove_mentions = getattr(filters, "remove_mentions", False)
    remove_words = getattr(filters, "remove_words", [])

    if not custom_caption and not remove_mentions and not remove_words:
        return {"new_caption": None, "new_text": None, "should_copy": False}

    # Extract media info if needed
    file_name = "Unknown"
    file_size_mb = "0.00 MB"
    if message.media:
        # Check media attribute
        for attr in ["document", "video", "audio", "animation", "voice", "photo", "sticker", "video_note"]:
            media_obj = getattr(message, attr, None)
            if media_obj:
                if isinstance(media_obj, list):  # photo has a list of PhotoSize objects
                    if len(media_obj) > 0:
                        largest = media_obj[-1]
                        file_size_bytes = getattr(largest, "file_size", 0)
                        file_name = "Photo"
                else:
                    file_name = getattr(media_obj, "file_name", "Unknown") or "Unknown"
                    file_size_bytes = getattr(media_obj, "file_size", 0)
                
                if file_size_bytes:
                    file_size_mb = f"{file_size_bytes / (1024 * 1024):.2f} MB"
                break

    # If it's a media message
    if message.media:
        orig_caption = message.caption or ""
        if remove_mentions:
            orig_caption = _clean_caption(orig_caption)
        if remove_words:
            orig_caption = _remove_custom_words(orig_caption, remove_words)
        
        if custom_caption:
            caption_text = custom_caption
            caption_text = caption_text.replace("{file_name}", file_name)
            caption_text = caption_text.replace("{file_size}", file_size_mb)
            caption_text = caption_text.replace("{caption}", orig_caption)
            new_caption = caption_text
        else:
            new_caption = orig_caption
        
        # Check if the caption actually changed from original
        actual_orig = message.caption or ""
        if new_caption != actual_orig:
            return {"new_caption": new_caption, "new_text": None, "should_copy": True}
            
    # If it's a text message (no media)
    else:
        orig_text = message.text or ""
        if remove_mentions:
            orig_text = _clean_caption(orig_text)
        if remove_words:
            orig_text = _remove_custom_words(orig_text, remove_words)
            
        if custom_caption:
            text_val = custom_caption
            text_val = text_val.replace("{file_name}", file_name)
            text_val = text_val.replace("{file_size}", file_size_mb)
            text_val = text_val.replace("{caption}", orig_text)
            new_text = text_val
        else:
            new_text = orig_text
            
        actual_orig = message.text or ""
        if new_text != actual_orig:
            return {"new_caption": None, "new_text": new_text, "should_copy": True}

    return {"new_caption": None, "new_text": None, "should_copy": False}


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

        if mappings:
            msg_link = build_message_link(message)
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            record_source_processed(db_session, chat_id, msg_link, now_str)

        for mapping in mappings:
            if not passes_filters(message, mapping.filters):
                continue

            if getattr(mapping, "route_type", "normal") == "webseries":
                await enqueue_webseries_message(client, message, mapping)
                continue

            # Process custom caption / mention removal
            content_info = _process_message_content(message, mapping.filters)
            new_caption = content_info["new_caption"]
            new_text = content_info["new_text"]
            should_copy = content_info["should_copy"]

            # If delay is configured, wait
            if mapping.delay > 0:
                print(f"[Forwarder] Mapping {mapping_id} -> Delaying for {mapping.delay}s...")
                await asyncio.sleep(mapping.delay)

            forwarded_any = False
            msg_sig = get_message_signature(message)
            for dest_link in mapping.destination_links:
                dest = dest_link.destination
                dest_id = _fix_chat_id(dest.chat_id)
                
                # If we had to modify content (caption or text), we cannot use forward_tag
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
                        new_text=new_text
                    )
                    record_destination_forwarded(db_session, dest.id, file_sig=msg_sig)
                    forwarded_any = True
                    await asyncio.sleep(0.3)
                except Exception as e:
                    print(f"[Forwarder] Mapping {mapping_id} -> Error to {dest_id}: {e}")

            if forwarded_any:
                msg_link = build_message_link(message)
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                record_forward_success(db_session, mapping.id, msg_link, now_str)
                await send_log_message(
                    client,
                    f"📤 **File Forwarded**\n"
                    f"• **Route:** `{mapping.name}`\n"
                    f"• **File:** `{get_message_label(message)}`\n"
                    f"• **Link:** {msg_link or 'N/A'}",
                )

    finally:
        db_session.close()


async def _forward_message(
    client, 
    message, 
    dest_id: int, 
    use_forward_tag: bool = True,
    new_caption: str = None,
    new_text: str = None
):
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
        kwargs = {}
        if new_caption is not None:
            kwargs["caption"] = new_caption

        # If it's a text message and we have custom/new text, we MUST send it as a message
        # because copy_message does not allow modifying text of text messages.
        if not message.media and new_text is not None:
            await client.send_message(
                chat_id=dest_id,
                text=new_text
            )
            return

        await client.copy_message(
            chat_id=dest_id,
            from_chat_id=src_id,
            message_id=message.id,
            **kwargs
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
                    caption_val = new_caption if new_caption is not None else (message.caption.html if message.caption else None)
                    await client.send_cached_media(
                        chat_id=dest_id,
                        file_id=file_id,
                        caption=caption_val
                    )
                    return
        except Exception as e3:
            print(f"[Forwarder] send_cached_media failed ({dest_id}): {e3}, trying direct send_message...")

    # Fallback 3: if it has text or caption, try sending as a plain text message
    text_content = new_text if new_text is not None else (new_caption if new_caption is not None else (message.text or message.caption))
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
