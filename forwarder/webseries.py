import asyncio
import re
from datetime import datetime
from database.crud import (
    get_session,
    get_mapping,
    update_webseries_config,
    record_forward_success,
    record_destination_forwarded,
)

# In-memory buffers per mapping_id: { mapping_id: list[dict] }
_webseries_buffers: dict[int, list[dict]] = {}
_webseries_timers: dict[int, asyncio.Task] = {}
_webseries_clients: dict[int, object] = {}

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
        if norm_series and norm_series not in norm_combined:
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
        quality = "4K" if q_raw == "4k" else q_raw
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
    Build a formatted header matching:
    Heart Beat (2026) S03 EP (77-80) TRUE WEB-DL - 480p - AVC - UNTOUCHED - [Tamil + Telugu + Malayalam] - (AAC 2.0) - 300MB - ESub :
    """
    series_name = mapping.series_name or mapping.name or "Webseries"
    year = mapping.series_year or next((it["meta"].get("year") for it in items if it["meta"].get("year")), None)
    year_part = f" ({year})" if year else ""

    season = items[0]["meta"]["season"]
    start_ep = items[0]["meta"]["episode"]
    end_ep = items[-1]["meta"]["episode"]
    ep_range = f"({start_ep}-{end_ep})" if start_ep != end_ep else f"({start_ep:02d})"

    quality = items[0]["meta"]["quality"]

    seen_langs = []
    for it in items:
        for lang in it["meta"].get("languages", []):
            if lang not in seen_langs:
                seen_langs.append(lang)
    langs_str = " + ".join(seen_langs) if seen_langs else "Multi Audio"

    total_bytes = sum(it["meta"].get("file_size", 0) for it in items)
    size_str = format_total_size(total_bytes)

    return (
        f"{series_name}{year_part} S{season:02d} EP {ep_range} "
        f"TRUE WEB-DL - {quality} - AVC - UNTOUCHED - [{langs_str}] - "
        f"(AAC 2.0) - {size_str} - ESub :"
    )


async def flush_webseries_buffer(mapping_id: int):
    """Group buffered episodes by quality, sort ascending, send header + files + end emoji."""
    from forwarder.message_handler import _process_message_content, _forward_message, _fix_chat_id
    from forwarder.catchup import build_message_link, get_message_signature
    from clients_manager import _active_clients

    items = _webseries_buffers.pop(mapping_id, [])
    _webseries_timers.pop(mapping_id, None)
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

        for q in sorted_qualities:
            q_items = by_quality[q]
            q_items.sort(key=lambda it: (it["meta"]["season"], it["meta"]["episode"]))

            header_text = build_webseries_header(mapping, q_items)

            # 1. Send Header Message to all destinations
            for dest_link in mapping.destination_links:
                dest_id = _fix_chat_id(dest_link.destination.chat_id)
                try:
                    await client.send_message(chat_id=dest_id, text=header_text)
                    await asyncio.sleep(0.3)
                except Exception as e:
                    print(f"[Webseries] Mapping {mapping_id} -> Header error to {dest_id}: {e}")

            # 2. Upload each episode file line by line in ascending order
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
                        await asyncio.sleep(0.3)
                    except Exception as e:
                        print(f"[Webseries] Mapping {mapping_id} -> File error to {dest_id}: {e}")

                if forwarded_any:
                    uploaded_any = True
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
                        await asyncio.sleep(0.2)
                    except Exception as e:
                        print(f"[Webseries] Mapping {mapping_id} -> Sticker error to {dest_id}: {e}")

            update_webseries_config(
                db_session,
                mapping.id,
                last_season=max_season,
                last_episode=max_episode,
            )

    except Exception as e:
        print(f"[Webseries] Flush error for mapping {mapping_id}: {e}")
    finally:
        db_session.close()


async def enqueue_webseries_message(client, message, mapping):
    """
    Validate incoming message against series_name and last_season/last_episode,
    buffer it by quality, and schedule a debounced flush.
    """
    meta = parse_webseries_metadata(message, series_name=mapping.series_name)
    if not meta:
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

    # Reset debounce timer (15s after last file arrives)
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
