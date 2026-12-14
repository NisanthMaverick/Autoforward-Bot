import asyncio
import html
import re
from datetime import datetime
from pyrogram.enums import ParseMode
from database.crud import (
    get_session,
    get_mapping,
    get_mapping_header_styles,
    update_webseries_config,
    record_forward_success,
    record_destination_forwarded,
)

# In-memory buffers per mapping_id: { mapping_id: list[dict] }
_webseries_buffers: dict[int, list[dict]] = {}
_webseries_timers: dict[int, asyncio.Task] = {}
_webseries_wait_tasks: dict[int, asyncio.Task] = {}
_webseries_wait_started: dict[int, datetime] = {}
_webseries_clients: dict[int, object] = {}
_webseries_locks: dict[int, asyncio.Lock] = {}

DEFAULT_HEADER_TEMPLATE = (
    "{series}{year_part} S{season} EP ({ep_range}) TRUE WEB-DL - {quality} - "
    "AVC - UNTOUCHED - [{langs}] - (AAC 2.0) - {size} - ESub :"
)

_QUALITY_ORDER = {
    "240p": 1,
    "360p": 2,
    "480p": 3,
    "540p": 4,
    "720p": 5,
    "1080p": 6,
    "2160p": 7,
    "4k": 8,
    "hd": 9,
}

_KNOWN_LANGUAGES = [
    "Tamil", "Telugu", "Malayalam", "Hindi", "Kannada", "English",
    "Bengali", "Marathi", "Punjabi", "Gujarati", "Odia",
    "Japanese", "Korean", "Chinese", "Spanish", "French", "Multi",
]


def _normalize_text(val: str) -> str:
    return re.sub(r"[._\-]+", " ", (val or "")).strip().lower()


def extract_series_name_from_message(message) -> str | None:
    """
    Extract a clean series name from a forwarded sample episode file or message.
    Example: 'Heart Beat S03E77 Weight of the Past!.mkv' -> 'Heart Beat'
    """
    raw = ""
    for attr in ("document", "video", "animation"):
        obj = getattr(message, attr, None)
        if obj and getattr(obj, "file_name", None):
            raw = obj.file_name
            break
    if not raw:
        raw = getattr(message, "caption", None) or getattr(message, "text", None) or ""
    if not raw:
        return None

    # Take first line, strip extension
    line = raw.splitlines()[0].strip()
    line = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", line)
    # Cut off at Season/Episode, Year, or Quality marker
    m_cut = re.search(
        r"(?:\(?\b(?:19\d{2}|20\d{2})\b\)?|\b[sS]\d{1,2}\s*\.?\s*(?:[eE]|[eE][pP]|[eE]pisode)|\b[sS]eason\b|\b(?:2160p|4k|1080p|720p|480p|360p)\b)",
        line,
        re.IGNORECASE,
    )
    if m_cut:
        line = line[:m_cut.start()]

    line = re.sub(r"[._]+", " ", line)
    line = re.sub(r"[\s\-–:|(\[]+$", "", line).strip()
    return line if line else None


def parse_webseries_metadata(message, series_name: str = None) -> dict | None:
    """
    Extract Webseries metadata (season, episode, quality, languages, file_size, year)
    from a Pyrogram Message. Returns None if it does not match series_name or has no episode info.
    """
    file_name = ""
    file_size = 0
    for attr in ("document", "video", "animation"):
        obj = getattr(message, attr, None)
        if obj:
            file_name = getattr(obj, "file_name", "") or ""
            file_size = getattr(obj, "file_size", 0) or 0
            break

    if not file_name and not getattr(message, "video", None) and not getattr(message, "document", None):
        return None

    caption = getattr(message, "caption", "") or ""
    text = getattr(message, "text", "") or ""
    combined = f"{file_name} {caption} {text}".strip()

    if series_name:
        norm_series = _normalize_text(series_name)
        norm_combined = _normalize_text(combined)
        if norm_series and not re.search(rf"\b{re.escape(norm_series)}\b", norm_combined):
            return None

    # Season & Episode extraction
    season = 1
    episode = None
    m_se = re.search(r"[sS](\d{1,2})\s*\.?\s*(?:[eE]|[eE][pP]|[eE]pisode)\s*\.?\s*(\d{1,4})", combined)
    if m_se:
        season = int(m_se.group(1))
        episode = int(m_se.group(2))
    else:
        m_season_ep = re.search(
            r"[sS]eason\s*\.?\s*(\d{1,2}).*?(?:[eE]|[eE][pP]|[eE]pisode)\s*\.?\s*(\d{1,4})",
            combined,
            re.IGNORECASE,
        )
        if m_season_ep:
            season = int(m_season_ep.group(1))
            episode = int(m_season_ep.group(2))
        else:
            m_ep = re.search(r"(?<![a-zA-Z0-9])(?:[eE][pP]|[eE]pisode)\s*\.?\s*(\d{1,4})(?![a-zA-Z0-9])", combined, re.IGNORECASE)
            if m_ep:
                episode = int(m_ep.group(1))

    if episode is None:
        return None

    # Quality extraction
    m_q = re.search(r"(2160p|4k|1080p|720p|540p|480p|360p|240p)", combined, re.IGNORECASE)
    if m_q:
        q_raw = m_q.group(1).lower()
        quality = "4K" if q_raw in ("4k", "2160p") else q_raw
    else:
        quality = "HD"

    # Languages extraction (preserving order)
    langs = []
    lower_combined = combined.lower()
    for lang in _KNOWN_LANGUAGES:
        if re.search(rf"\b{re.escape(lang.lower())}\b", lower_combined):
            langs.append(lang)

    # Year extraction
    m_year = re.search(r"\b(19\d{2}|20\d{2})\b", combined)
    year = m_year.group(1) if m_year else None

    return {
        "season": season,
        "episode": episode,
        "quality": quality,
        "languages": langs,
        "file_size": file_size,
        "year": year,
        "file_name": file_name,
    }


def format_total_size(total_bytes: int) -> str:
    if total_bytes <= 0:
        return "0MB"
    if total_bytes >= 1024 * 1024 * 1024:
        return f"{total_bytes / (1024 * 1024 * 1024):.1f}GB"
    mb = max(1, round(total_bytes / (1024 * 1024)))
    return f"{mb}MB"


def build_webseries_header(mapping, items: list[dict]) -> str:
    """
    Build a formatted header using mapping.header_template (or DEFAULT_HEADER_TEMPLATE).
    Wraps in **bold** if mapping.bold_header is True.
    """
    series_name = mapping.series_name or mapping.name or "Webseries"
    year = mapping.series_year or next((it["meta"].get("year") for it in items if it["meta"].get("year")), None)
    year_part = f" ({year})" if year else ""

    season_num = items[0]["meta"]["season"]
    season_str = f"{season_num:02d}"
    start_ep = items[0]["meta"]["episode"]
    end_ep = items[-1]["meta"]["episode"]
    ep_range = f"{start_ep}-{end_ep}" if start_ep != end_ep else f"{start_ep:02d}"

    quality = items[0]["meta"]["quality"]

    seen_langs = []
    for it in items:
        for lang in it["meta"].get("languages", []):
            if lang not in seen_langs:
                seen_langs.append(lang)
    langs_str = " + ".join(seen_langs) if seen_langs else "Multi Audio"

    total_bytes = sum(it["meta"].get("file_size", 0) for it in items)
    size_str = format_total_size(total_bytes)

    template = getattr(mapping, "header_template", None) or DEFAULT_HEADER_TEMPLATE
    try:
        header = template.format(
            series=series_name,
            year=year or "",
            year_part=year_part,
            season=season_str,
            ep_range=ep_range,
            start_ep=f"{start_ep:02d}",
            end_ep=f"{end_ep:02d}",
            quality=quality,
            langs=langs_str,
            size=size_str,
        )
    except Exception:
        header = DEFAULT_HEADER_TEMPLATE.format(
            series=series_name,
            year=year or "",
            year_part=year_part,
            season=season_str,
            ep_range=ep_range,
            start_ep=f"{start_ep:02d}",
            end_ep=f"{end_ep:02d}",
            quality=quality,
            langs=langs_str,
            size=size_str,
        )

    header = re.sub(r" +", " ", header).strip()
    formatted = html.escape(header)
    styles = set(get_mapping_header_styles(mapping))

    # Apply inline formatting tags first, then outer block/spoiler tags
    if "code" in styles:
        formatted = f"<code>{formatted}</code>"
    if "bold" in styles:
        formatted = f"<b>{formatted}</b>"
    if "italic" in styles:
        formatted = f"<i>{formatted}</i>"
    if "underline" in styles:
        formatted = f"<u>{formatted}</u>"
    if "strike" in styles:
        formatted = f"<s>{formatted}</s>"
    if "spoiler" in styles:
        formatted = f"<spoiler>{formatted}</spoiler>"
    if "blockquote_expandable" in styles:
        formatted = f"<blockquote expandable>{formatted}</blockquote>"
    elif "blockquote" in styles:
        formatted = f"<blockquote>{formatted}</blockquote>"

    return formatted


async def flush_webseries_buffer(mapping_id: int):
    """Group buffered episodes by quality, sort ascending, send header + files + end sticker sequentially."""
    from forwarder.message_handler import _process_message_content, _forward_message, _fix_chat_id
    from forwarder.catchup import build_message_link, get_message_signature
    from forwarder.logger import send_log_message
    from clients_manager import _active_clients

    lock = _webseries_locks.setdefault(mapping_id, asyncio.Lock())
    async with lock:
        items = _webseries_buffers.pop(mapping_id, [])
        _webseries_timers.pop(mapping_id, None)
        wait_task = _webseries_wait_tasks.pop(mapping_id, None)
        if wait_task and not wait_task.done() and wait_task is not asyncio.current_task():
            wait_task.cancel()
        _webseries_wait_started.pop(mapping_id, None)
        fallback_client = _webseries_clients.pop(mapping_id, None)

        if not items:
            return

        db_session = get_session()
        try:
            mapping = get_mapping(db_session, mapping_id)
            if not mapping or not mapping.destination_links:
                return

            client = _active_clients.get(mapping_id) or fallback_client
            if not client:
                return

            # Group by quality
            by_quality: dict[str, list[dict]] = {}
            for it in items:
                q = it["meta"]["quality"]
                by_quality.setdefault(q, []).append(it)

            sorted_qualities = sorted(
                by_quality.keys(),
                key=lambda q: _QUALITY_ORDER.get(q.lower(), 99),
            )

            max_season = mapping.last_season or 0
            max_episode = mapping.last_episode or 0
            uploaded_any = False
            uploaded_count = 0
            batch_limit = getattr(mapping, "batch_size", 4) or 4

            for q in sorted_qualities:
                q_all = by_quality[q]
                q_all.sort(key=lambda it: (it["meta"]["season"], it["meta"]["episode"]))

                # Chunk by batch_limit if multiple batches accumulated
                chunks = [q_all[i:i + batch_limit] for i in range(0, len(q_all), batch_limit)]

                for q_items in chunks:
                    header_text = build_webseries_header(mapping, q_items)

                    # 1. Send Header Message to all destinations
                    for dest_link in mapping.destination_links:
                        dest_id = _fix_chat_id(dest_link.destination.chat_id)
                        try:
                            await client.send_message(
                                chat_id=dest_id,
                                text=header_text,
                                parse_mode=ParseMode.HTML,
                            )
                            await asyncio.sleep(0.5)
                        except Exception as e:
                            print(f"[Webseries] Mapping {mapping_id} -> Header error to {dest_id}: {e}")

                    # 2. Upload EVERY file of this quality in ascending order before moving to next quality
                    for it in q_items:
                        message = it["message"]
                        meta = it["meta"]

                        content_info = _process_message_content(message, mapping.filters)
                        new_caption = content_info["new_caption"]
                        new_text = content_info["new_text"]
                        should_copy = content_info["should_copy"]

                        if mapping.delay > 0:
                            await asyncio.sleep(mapping.delay)

                        msg_sig = get_message_signature(message)
                        msg_link = build_message_link(message)
                        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        forwarded_any = False

                        for dest_link in mapping.destination_links:
                            dest = dest_link.destination
                            dest_id = _fix_chat_id(dest.chat_id)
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
                                record_destination_forwarded(db_session, dest.id, file_sig=msg_sig)
                                forwarded_any = True
                                await asyncio.sleep(0.5)
                            except Exception as e:
                                print(f"[Webseries] Mapping {mapping_id} -> File error to {dest_id}: {e}")

                        if forwarded_any:
                            uploaded_any = True
                            uploaded_count += 1
                            record_forward_success(db_session, mapping.id, msg_link, now_str)
                            if (meta["season"], meta["episode"]) > (max_season, max_episode):
                                max_season = meta["season"]
                                max_episode = meta["episode"]

            # 3. Send configured completion sticker & update last episode
            if uploaded_any:
                if mapping.end_emoji:
                    for dest_link in mapping.destination_links:
                        dest_id = _fix_chat_id(dest_link.destination.chat_id)
                        try:
                            await client.send_sticker(chat_id=dest_id, sticker=mapping.end_emoji)
                            await asyncio.sleep(0.3)
                        except Exception as e:
                            print(f"[Webseries] Mapping {mapping_id} -> Sticker error to {dest_id}: {e}")

                update_webseries_config(
                    db_session,
                    mapping.id,
                    last_season=max_season,
                    last_episode=max_episode,
                )
                await send_log_message(
                    client,
                    f"📺 **Webseries Batch Uploaded**\n\n"
                    f"• **Series:** `{mapping.series_name or mapping.name}`\n"
                    f"• **Qualities:** `{', '.join(sorted_qualities)}`\n"
                    f"• **Files Uploaded:** `{uploaded_count}`\n"
                    f"• **Updated Last Episode:** `S{max_season:02d}E{max_episode:02d}`",
                )

        except Exception as e:
            print(f"[Webseries] Flush error for mapping {mapping_id}: {e}")
        finally:
            db_session.close()


def _format_duration(seconds: float) -> str:
    total_mins = max(0, int(round(seconds / 60)))
    hours, mins = divmod(total_mins, 60)
    if hours > 0 and mins > 0:
        return f"{hours}h {mins}m"
    if hours > 0:
        return f"{hours}h"
    return f"{mins}m"


def _get_buffer_quality_summary(mapping, items: list[dict]):
    counts: dict[str, int] = {}
    for it in items:
        q = it["meta"]["quality"]
        counts[q] = counts.get(q, 0) + 1
    received = sorted(counts.keys(), key=lambda q: _QUALITY_ORDER.get(q.lower(), 99))
    allowed = list(getattr(mapping, "allowed_qualities", None) or [])
    present_lower = {q.lower() for q in received}
    missing = [q for q in allowed if q.lower() not in present_lower]
    missing.sort(key=lambda q: _QUALITY_ORDER.get(q.lower(), 99))
    return counts, received, missing


def get_webseries_wait_status(mapping_id: int) -> dict | None:
    items = _webseries_buffers.get(mapping_id)
    if not items:
        return None
    counts: dict[str, int] = {}
    for it in items:
        q = it["meta"]["quality"]
        counts[q] = counts.get(q, 0) + 1
    started = _webseries_wait_started.get(mapping_id)
    elapsed = (datetime.now() - started).total_seconds() if started else 0
    return {
        "total_files": len(items),
        "counts": counts,
        "elapsed_secs": elapsed,
        "is_waiting": mapping_id in _webseries_wait_tasks,
    }


async def _send_wait_alert(
    mapping_id: int,
    elapsed_secs: float,
    remaining_secs: float,
    expired: bool = False,
):
    from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    from forwarder.logger import send_log_message
    import config

    items = list(_webseries_buffers.get(mapping_id, []))
    if not items:
        return

    db_session = get_session()
    try:
        mapping = get_mapping(db_session, mapping_id)
        if not mapping:
            return
        series_label = mapping.series_name or mapping.name
        wait_hours = getattr(mapping, "quality_wait_hours", 2)
        counts, received, missing = _get_buffer_quality_summary(mapping, items)
        owner_id = mapping.user.telegram_id if mapping.user else 0
    finally:
        db_session.close()

    rec_str = ", ".join(f"{q} ({counts[q]})" for q in received) or "None"
    miss_str = ", ".join(missing) if missing else "Unknown (All Qualities enabled)"
    elapsed_str = _format_duration(elapsed_secs)

    if expired:
        title = "⏰ **Webseries Quality Wait Expired**"
        status_line = (
            f"• **Max Wait Reached:** `{wait_hours}h` (waited `{elapsed_str}`)\n"
            f"Files were **not** auto-uploaded because all qualities were not received. "
            f"Please choose to upload available files, extend wait, or dismiss to upload manually."
        )
        buttons = InlineKeyboardMarkup([
            [InlineKeyboardButton("📤 Upload Available Now", callback_data=f"ws_wait_upload_{mapping_id}")],
            [
                InlineKeyboardButton(f"⏳ Wait Another {wait_hours}h", callback_data=f"ws_wait_extend_{mapping_id}"),
                InlineKeyboardButton("🗑️ Dismiss (Manual)", callback_data=f"ws_wait_dismiss_{mapping_id}"),
            ],
        ])
    else:
        rem_str = _format_duration(remaining_secs)
        title = "⏳ **Webseries Waiting for Qualities**"
        status_line = (
            f"• **Waited:** `{elapsed_str}` | **Remaining:** `{rem_str}`\n"
            f"All expected qualities have not arrived yet. Upload available files now, continue waiting, or dismiss to upload manually?"
        )
        buttons = InlineKeyboardMarkup([
            [InlineKeyboardButton("📤 Upload Now", callback_data=f"ws_wait_upload_{mapping_id}")],
            [
                InlineKeyboardButton("⏳ Continue Waiting", callback_data=f"ws_wait_continue_{mapping_id}"),
                InlineKeyboardButton("🗑️ Dismiss (Manual)", callback_data=f"ws_wait_dismiss_{mapping_id}"),
            ],
        ])

    msg_text = (
        f"{title}\n\n"
        f"• **Series:** `{series_label}`\n"
        f"• **Received:** `{rec_str}`\n"
        f"• **Missing:** `{miss_str}`\n"
        f"{status_line}"
    )

    sender = None
    try:
        import main
        if getattr(main, "app", None) and getattr(main.app, "is_connected", False):
            sender = main.app
    except Exception:
        pass
    if not sender:
        sender = _webseries_clients.get(mapping_id)

    recipients = []
    if config.ADMIN_USER_ID:
        recipients.append(config.ADMIN_USER_ID)
    if owner_id and owner_id not in recipients:
        recipients.append(owner_id)

    if sender:
        for chat_id in recipients:
            try:
                await sender.send_message(chat_id=chat_id, text=msg_text, reply_markup=buttons)
            except Exception as e:
                print(f"[Webseries] Failed wait alert to {chat_id}: {e}")

    await send_log_message(
        sender,
        f"{title}\n"
        f"• **Series:** `{series_label}`\n"
        f"• **Received:** `{rec_str}`\n"
        f"• **Missing:** `{miss_str}`\n"
        f"• **Waited:** `{elapsed_str}`",
    )


async def _webseries_wait_loop(mapping_id: int):
    """Periodically notify admin while waiting for remaining qualities, until max wait expires."""
    try:
        next_notify_at = None
        while True:
            await asyncio.sleep(30)

            if not _webseries_buffers.get(mapping_id):
                break

            db_session = get_session()
            try:
                mapping = get_mapping(db_session, mapping_id)
                if not mapping:
                    break
                wait_hours = getattr(mapping, "quality_wait_hours", 2)
                notify_enabled = getattr(mapping, "wait_notify_enabled", True)
                interval_mins = max(1, getattr(mapping, "wait_notify_interval_mins", 60) or 60)
            finally:
                db_session.close()

            if wait_hours <= 0:
                await flush_webseries_buffer(mapping_id)
                break

            started = _webseries_wait_started.get(mapping_id)
            if not started:
                started = datetime.now()
                _webseries_wait_started[mapping_id] = started

            elapsed = (datetime.now() - started).total_seconds()
            max_wait_secs = wait_hours * 3600
            remaining = max_wait_secs - elapsed

            interval_secs = interval_mins * 60
            if next_notify_at is None:
                next_notify_at = interval_secs

            if remaining <= 0:
                await _send_wait_alert(mapping_id, elapsed, 0, expired=True)
                break

            if notify_enabled and elapsed >= next_notify_at:
                await _send_wait_alert(mapping_id, elapsed, remaining, expired=False)
                while next_notify_at <= elapsed:
                    next_notify_at += interval_secs
    except asyncio.CancelledError:
        pass


async def force_upload_webseries_buffer(mapping_id: int) -> bool:
    """Immediately flush whatever is buffered for mapping_id."""
    if not _webseries_buffers.get(mapping_id):
        return False
    old_timer = _webseries_timers.pop(mapping_id, None)
    if old_timer and not old_timer.done():
        old_timer.cancel()
    old_wait = _webseries_wait_tasks.pop(mapping_id, None)
    if old_wait and not old_wait.done():
        old_wait.cancel()
    _webseries_wait_started.pop(mapping_id, None)
    await flush_webseries_buffer(mapping_id)
    return True


async def dismiss_webseries_buffer(mapping_id: int) -> int:
    """Discard buffered files for mapping_id without uploading."""
    lock = _webseries_locks.setdefault(mapping_id, asyncio.Lock())
    async with lock:
        items = _webseries_buffers.pop(mapping_id, [])
        old_timer = _webseries_timers.pop(mapping_id, None)
        if old_timer and not old_timer.done():
            old_timer.cancel()
        old_wait = _webseries_wait_tasks.pop(mapping_id, None)
        if old_wait and not old_wait.done():
            old_wait.cancel()
        _webseries_wait_started.pop(mapping_id, None)
        _webseries_clients.pop(mapping_id, None)
        return len(items)


async def extend_webseries_wait(mapping_id: int) -> bool:
    """Restart the wait timer for mapping_id if buffer still has items."""
    if not _webseries_buffers.get(mapping_id):
        return False
    _webseries_wait_started[mapping_id] = datetime.now()
    old_wait = _webseries_wait_tasks.pop(mapping_id, None)
    if old_wait and not old_wait.done():
        old_wait.cancel()
    _webseries_wait_tasks[mapping_id] = asyncio.create_task(_webseries_wait_loop(mapping_id))
    return True


async def enqueue_webseries_message(client, message, mapping):
    """
    Validate incoming message against series_name and last_season/last_episode,
    buffer it by quality, wait for all configured qualities if quality_wait_hours > 0,
    and schedule a debounced flush once ready.
    """
    from forwarder.logger import send_log_message

    meta = parse_webseries_metadata(message, series_name=mapping.series_name)
    if not meta:
        return

    # Filter by allowed qualities if configured
    allowed_q = [q.lower() for q in (getattr(mapping, "allowed_qualities", None) or [])]
    if allowed_q and meta["quality"].lower() not in allowed_q:
        return

    # Skip episodes already forwarded
    cur_s = mapping.last_season or 0
    cur_e = mapping.last_episode or 0
    if (meta["season"], meta["episode"]) <= (cur_s, cur_e):
        return

    buf = _webseries_buffers.setdefault(mapping.id, [])
    # Deduplicate by (season, episode, quality)
    key = (meta["season"], meta["episode"], meta["quality"])
    if any((x["meta"]["season"], x["meta"]["episode"], x["meta"]["quality"]) == key for x in buf):
        return

    buf.append({"message": message, "meta": meta})
    _webseries_clients[mapping.id] = client

    wait_hours = getattr(mapping, "quality_wait_hours", 2)
    all_ep_keys = {(x["meta"]["season"], x["meta"]["episode"]) for x in buf}
    eps_by_q: dict[str, set[tuple[int, int]]] = {}
    for x in buf:
        ql = x["meta"]["quality"].lower()
        eps_by_q.setdefault(ql, set()).add((x["meta"]["season"], x["meta"]["episode"]))

    # Every selected quality must be present AND have every episode seen in the buffer
    all_qualities_arrived = (
        bool(allowed_q)
        and all(q in eps_by_q and eps_by_q[q] == all_ep_keys for q in allowed_q)
    )

    # If wait is disabled (0) OR all selected qualities have arrived, use 15s debounce flush
    if wait_hours <= 0 or all_qualities_arrived:
        old_task = _webseries_timers.get(mapping.id)
        if old_task and not old_task.done():
            old_task.cancel()

        async def _delayed_flush():
            try:
                await asyncio.sleep(15)
                await flush_webseries_buffer(mapping.id)
            except asyncio.CancelledError:
                pass

        _webseries_timers[mapping.id] = asyncio.create_task(_delayed_flush())
        return

    # Otherwise, cancel any pending 15s flush and hold in buffer until all qualities/episodes arrive
    old_task = _webseries_timers.pop(mapping.id, None)
    if old_task and not old_task.done():
        old_task.cancel()

    if mapping.id not in _webseries_wait_started:
        _webseries_wait_started[mapping.id] = datetime.now()
        counts, received, missing = _get_buffer_quality_summary(mapping, buf)
        rec_str = ", ".join(received)
        miss_str = ", ".join(missing) if missing else "Other qualities"
        await send_log_message(
            client,
            f"⏳ **Webseries Waiting for Qualities**\n"
            f"• **Series:** `{mapping.series_name or mapping.name}`\n"
            f"• **First Received:** `{rec_str}`\n"
            f"• **Waiting For:** `{miss_str}`\n"
            f"• **Max Wait:** `{wait_hours}h`",
        )

    existing_wait = _webseries_wait_tasks.get(mapping.id)
    if not existing_wait or existing_wait.done():
        _webseries_wait_tasks[mapping.id] = asyncio.create_task(_webseries_wait_loop(mapping.id))
