import asyncio
import re
import time
import traceback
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

# In-memory live catch-up job state: { source_id: dict }
_catchup_jobs: dict[int, dict] = {}
# Pending 2-minute auto-forward tasks: { source_id: asyncio.Task }
_pending_auto_timers: dict[int, asyncio.Task] = {}


def get_catchup_job(source_id: int) -> dict | None:
    return _catchup_jobs.get(source_id)


def request_pause_catchup(source_id: int) -> bool:
    job = _catchup_jobs.get(source_id)
    if job and job.get("status") == "running":
        job["pause_requested"] = True
        return True
    return False


def cancel_auto_timer(source_id: int):
    task = _pending_auto_timers.pop(source_id, None)
    if task and not task.done():
        task.cancel()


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
    Returns (None, None) if invalid.
    """
    if not link:
        return None, None


def get_message_signature(message) -> str | None:
    """
    Build a consistent signature for a Telegram message (file_unique_id, file_name|size, or text)
    so we can compare if a Source message and a Target message are the same file/content.
    """
    if not message:
        return None
    for attr in ("document", "video", "audio", "animation", "voice", "sticker", "video_note"):
        media_obj = getattr(message, attr, None)
        if media_obj:
            uid = getattr(media_obj, "file_unique_id", None)
            if uid:
                return f"uid:{uid}"
            fname = getattr(media_obj, "file_name", None) or attr
            fsize = getattr(media_obj, "file_size", 0) or 0
            return f"media:{fname}|{fsize}"
    photo = getattr(message, "photo", None)
    if photo:
        largest = photo[-1] if isinstance(photo, list) else photo
        uid = getattr(largest, "file_unique_id", None)
        if uid:
            return f"uid:{uid}"
    content = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    if content:
        return f"text:{content[:120]}"
    return None


def get_message_label(message) -> str:
    """Return a short human-readable label (file name or text preview) for a message."""
    if not message:
        return "Unknown/Deleted"
    for attr in ("document", "video", "audio", "animation"):
        media_obj = getattr(message, attr, None)
        if media_obj and getattr(media_obj, "file_name", None):
            return media_obj.file_name
    if getattr(message, "photo", None):
        return "Photo"
    if getattr(message, "voice", None):
        return "Voice Message"
    content = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    if content:
        return (content[:40] + "...") if len(content) > 40 else content
    return f"Message #{getattr(message, 'id', '?')}"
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


def get_message_signature(message) -> str | None:
    """
    Build a consistent signature for a Telegram message (file_unique_id, file_name|size, or text)
    so we can compare if a Source message and a Target message are the same file/content.
    """
    if not message:
        return None
    for attr in ("document", "video", "audio", "animation", "voice", "sticker", "video_note"):
        media_obj = getattr(message, attr, None)
        if media_obj:
            uid = getattr(media_obj, "file_unique_id", None)
            if uid:
                return f"uid:{uid}"
            fname = getattr(media_obj, "file_name", None) or attr
            fsize = getattr(media_obj, "file_size", 0) or 0
            return f"media:{fname}|{fsize}"
    photo = getattr(message, "photo", None)
    if photo:
        largest = photo[-1] if isinstance(photo, list) else photo
        uid = getattr(largest, "file_unique_id", None)
        if uid:
            return f"uid:{uid}"
    content = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    if content:
        return f"text:{content[:120]}"
    return None


def get_message_label(message) -> str:
    """Return a short human-readable label (file name or text preview) for a message."""
    if not message:
        return "Unknown/Deleted"
    for attr in ("document", "video", "audio", "animation"):
        media_obj = getattr(message, attr, None)
        if media_obj and getattr(media_obj, "file_name", None):
            return media_obj.file_name
    if getattr(message, "photo", None):
        return "Photo"
    if getattr(message, "voice", None):
        return "Voice Message"
    content = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    if content:
        return (content[:40] + "...") if len(content) > 40 else content
    return f"Message #{getattr(message, 'id', '?')}"


async def _create_temp_client(account, session_prefix: str) -> Client:
    session_name = f"{session_prefix}_{account.id}_{int(time.time() * 1000)}"
    if account.is_bot:
        cli = Client(
            session_name,
            api_id=config.API_ID,
            api_hash=config.API_HASH,
            bot_token=account.session_string,
            in_memory=True,
        )
    else:
        cli = Client(
            session_name,
            api_id=config.API_ID,
            api_hash=config.API_HASH,
            session_string=account.session_string,
            in_memory=True,
        )
    await cli.start()
    return cli


async def _find_latest_message_id(client, source_chat_id: int, is_bot: bool, start_after_id: int) -> tuple[int, list]:
    """
    Find the latest existing message ID after start_after_id and collect all valid messages.
    Works for both Userbots and Bots.
    Returns (top_id, list_of_valid_messages).
    """
    batch_size = 100
    collected = []

    if not is_bot:
        top_id = None
        try:
            async for m in client.get_chat_history(source_chat_id, limit=1):
                top_id = m.id
                break
        except Exception as e:
            print(f"[Catchup] get_chat_history failed: {e}")

        if top_id is not None:
            if top_id <= start_after_id:
                return top_id, []
            for cur in range(start_after_id + 1, top_id + 1, batch_size):
                batch_ids = list(range(cur, min(cur + batch_size, top_id + 1)))
                msgs = await client.get_messages(source_chat_id, message_ids=batch_ids, replies=0)
                if not isinstance(msgs, list):
                    msgs = [msgs]
                valid = [
                    m for m in msgs
                    if m is not None and not getattr(m, "empty", False) and not getattr(m, "service", False)
                ]
                collected.extend(valid)
            collected.sort(key=lambda m: m.id)
            return top_id, collected

    # Bot mode (or userbot fallback): probe forward in batches of 100
    cur = start_after_id + 1
    top_id = start_after_id
    while True:
        batch_ids = list(range(cur, cur + batch_size))
        msgs = await client.get_messages(source_chat_id, message_ids=batch_ids, replies=0)
        if not isinstance(msgs, list):
            msgs = [msgs]
        existing = [m for m in msgs if m is not None and not getattr(m, "empty", False)]
        if not existing:
            break
        top_id = max(top_id, max(m.id for m in existing))
        valid = [m for m in existing if not getattr(m, "service", False)]
        collected.extend(valid)
        cur += batch_size

    collected.sort(key=lambda m: m.id)
    return top_id, collected


async def check_source_sync_status(source_id: int) -> dict:
    """
    Check if a Source channel has missed messages compared to source.last_processed_link.
    Returns dict with status: 'up_to_date' | 'missing' | 'empty_link' | 'invalid_link' | 'no_mapping' | 'error'.
    """
    from clients_manager import _active_clients

    db_session = get_session()
    temp_client = None
    try:
        source = get_source(db_session, source_id)
        if not source:
            return {"status": "error", "error": "Source not found."}

        src_title = source.title or str(source.chat_id)
        if not source.last_processed_link:
            return {"status": "empty_link", "source_title": src_title}

        chat_ref, last_msg_id = parse_message_link(source.last_processed_link)
        if chat_ref is None or last_msg_id is None:
            return {"status": "invalid_link", "source_title": src_title, "link": source.last_processed_link}

        mappings = [
            sl.mapping for sl in source.mapping_links
            if sl.mapping and sl.mapping.is_active and sl.mapping.account and sl.mapping.destination_links
        ]
        if not mappings:
            return {"status": "no_mapping", "source_title": src_title}

        client = None
        account = mappings[0].account
        for m in mappings:
            if m.id in _active_clients:
                client = _active_clients[m.id]
                account = m.account
                break

        if not client:
            temp_client = await _create_temp_client(account, f"chk_src_{source.id}")
            client = temp_client

        target_chat_id = source.chat_id
        try:
            source_chat = await client.get_chat(chat_ref)
            target_chat_id = source_chat.id
        except Exception as ge:
            print(f"[StartupCheck] get_chat({chat_ref}) warning for source {source.id}: {ge}")

        top_id, missing_msgs = await _find_latest_message_id(
            client, target_chat_id, account.is_bot, last_msg_id
        )

        if not missing_msgs or top_id <= last_msg_id:
            return {
                "status": "up_to_date",
                "source_title": src_title,
                "last_msg_id": last_msg_id,
                "top_id": top_id,
                "missing_count": 0,
            }

        return {
            "status": "missing",
            "source_title": src_title,
            "last_msg_id": last_msg_id,
            "top_id": top_id,
            "missing_count": len(missing_msgs),
        }
    except Exception as e:
        traceback.print_exc()
        return {"status": "error", "source_title": locals().get("src_title", f"Source #{source_id}"), "error": str(e)}
    finally:
        if temp_client:
            try:
                await temp_client.stop()
            except Exception:
                pass
        db_session.close()


async def verify_source_target_match(source_id: int) -> dict:
    """
    Compare the Source channel's message at source.last_processed_link with the live latest
    message in the Target channel(s) (fetched directly from Telegram, not from DB, so manual
    forwards by the admin to the Target channel are detected).
    Returns {'matched': True} if they match, or {'matched': False, ...} if mismatched.
    """
    from clients_manager import _active_clients
    from database.models import Account

    db_session = get_session()
    temp_clients_by_acc: dict[int, Client] = {}
    try:
        source = get_source(db_session, source_id)
        if not source or not source.last_processed_link:
            return {"matched": True}

        chat_ref, last_msg_id = parse_message_link(source.last_processed_link)
        if chat_ref is None or last_msg_id is None:
            return {"matched": True}

        mappings = [
            sl.mapping for sl in source.mapping_links
            if sl.mapping and sl.mapping.is_active and sl.mapping.account and sl.mapping.destination_links
        ]
        if not mappings:
            mappings = [
                sl.mapping for sl in source.mapping_links
                if sl.mapping and sl.mapping.account and sl.mapping.destination_links
            ]
        if not mappings:
            return {"matched": True}

        async def _get_cli_for_account(acc):
            for mid, cli in _active_clients.items():
                if getattr(cli, "account_id", None) == acc.id:
                    return cli
            if acc.id in temp_clients_by_acc:
                return temp_clients_by_acc[acc.id]
            cli = await _create_temp_client(acc, f"ver_src_{source.id}")
            temp_clients_by_acc[acc.id] = cli
            return cli

        reader_m = next((m for m in mappings if m.id in _active_clients), mappings[0])
        reader_cli = await _get_cli_for_account(reader_m.account)
        src_chat = await reader_cli.get_chat(chat_ref)
        src_msg = await reader_cli.get_messages(src_chat.id, message_ids=last_msg_id, replies=0)

        if not src_msg or getattr(src_msg, "empty", False):
            return {
                "matched": False,
                "source_title": source.title or str(source.chat_id),
                "dest_title": "N/A",
                "src_label": f"Message #{last_msg_id} (Not found / deleted)",
                "dst_label": "N/A",
            }

        src_sig = get_message_signature(src_msg)
        src_label = get_message_label(src_msg)

        # Find any userbot account for the user as a fallback to read Target channel history
        # when a route uses a Bot (since Telegram forbids get_chat_history for Bots).
        fallback_userbot = (
            db_session.query(Account)
            .filter(Account.user_id == source.user_id, Account.is_bot == False)
            .first()
        )

        for m in mappings:
            history_acc = m.account if not m.account.is_bot else fallback_userbot
            if not history_acc:
                # No userbot available to read live target channel history
                continue

            cli = await _get_cli_for_account(history_acc)
            for dl in m.destination_links:
                dest = dl.destination
                if not dest:
                    continue
                d_title = dest.title or str(dest.chat_id)

                dst_last = None
                try:
                    async for dm in cli.get_chat_history(dest.chat_id, limit=1):
                        dst_last = dm
                        break
                except Exception as e:
                    print(f"[Verify] get_chat_history failed for dest {dest.chat_id}: {e}")
                    continue

                if not dst_last:
                    continue

                fwd_orig_id = getattr(dst_last, "forward_from_message_id", None)
                dst_sig = get_message_signature(dst_last)
                if fwd_orig_id == src_msg.id:
                    continue
                if src_sig and dst_sig and src_sig == dst_sig:
                    continue

                return {
                    "matched": False,
                    "source_title": source.title or str(source.chat_id),
                    "dest_title": d_title,
                    "src_label": src_label,
                    "dst_label": get_message_label(dst_last),
                }

        return {"matched": True}
    except Exception as e:
        print(f"[Verify] Error verifying source-target match for {source_id}: {e}")
        return {"matched": True}
    finally:
        for cli in temp_clients_by_acc.values():
            try:
                await cli.stop()
            except Exception:
                pass
        db_session.close()


async def catchup_source_messages(
    source_id: int,
    app_client=None,
    is_startup: bool = False,
    on_progress=None,
    skip_target_check: bool = False,
) -> dict:
    """
    Identify and forward any messages sent in a Source channel after source.last_processed_link.
    Supports live progress updates (on_progress) and pausing via request_pause_catchup(source_id).
    Forwards to ALL active target routes/destinations matching filters just like live forwarding.
    """
    from forwarder.message_handler import _process_message_content, _forward_message, _fix_chat_id
    from clients_manager import _active_clients

    # Cancel any pending 2-minute startup timer for this source
    cancel_auto_timer(source_id)

    if _catchup_jobs.get(source_id, {}).get("status") == "running":
        return {"status": "already_running", "processed": 0, "forwarded": 0, "error": "Sync already running."}

    db_session = get_session()
    temp_clients_by_acc: dict[int, Client] = {}
    try:
        source = get_source(db_session, source_id)
        if not source:
            return {"status": "not_found", "processed": 0, "forwarded": 0, "error": "Source not found."}

        src_title = source.title or str(source.chat_id)

        if not source.last_processed_link:
            return {"status": "empty_link", "processed": 0, "forwarded": 0, "error": "Last message link is empty."}

        if not skip_target_check:
            match_res = await verify_source_target_match(source_id)
            if not match_res.get("matched", True):
                return {
                    "status": "target_mismatch",
                    "processed": 0,
                    "forwarded": 0,
                    "source_title": match_res.get("source_title", src_title),
                    "dest_title": match_res.get("dest_title", "Target"),
                    "src_label": match_res.get("src_label", ""),
                    "dst_label": match_res.get("dst_label", ""),
                    "error": (
                        f"Source last message ({match_res.get('src_label')}) does not match "
                        f"Target ({match_res.get('dest_title')}) last message ({match_res.get('dst_label')})."
                    ),
                }

        chat_ref, last_msg_id = parse_message_link(source.last_processed_link)
        if chat_ref is None or last_msg_id is None:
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

        # Ensure we have a client for every mapping's account
        async def _get_client_for_mapping(m):
            if m.id in _active_clients:
                return _active_clients[m.id]
            if m.account_id in temp_clients_by_acc:
                return temp_clients_by_acc[m.account_id]
            cli = await _create_temp_client(m.account, f"catchup_src_{source.id}")
            temp_clients_by_acc[m.account_id] = cli
            for dl in m.destination_links:
                try:
                    await cli.get_chat(dl.destination.chat_id)
                except Exception:
                    pass
            return cli

        reader_mapping = mappings[0]
        for m in mappings:
            if m.id in _active_clients:
                reader_mapping = m
                break

        reader_client = await _get_client_for_mapping(reader_mapping)
        try:
            source_chat = await reader_client.get_chat(chat_ref)
        except Exception as e:
            return {"status": "error", "processed": 0, "forwarded": 0, "error": f"Could not access source chat: {e}"}

        top_id, missing_msgs = await _find_latest_message_id(
            reader_client, source_chat.id, reader_mapping.account.is_bot, last_msg_id
        )

        # Count unique target channels across all mappings
        unique_dests = {}
        for m in mappings:
            for dl in m.destination_links:
                d = dl.destination
                if d:
                    unique_dests[d.id] = d.title or str(d.chat_id)

        job = {
            "source_id": source.id,
            "source_title": src_title,
            "status": "running",
            "pause_requested": False,
            "total": len(missing_msgs),
            "processed": 0,
            "remaining": len(missing_msgs),
            "forwarded": 0,
            "target_channels_count": len(unique_dests),
            "target_counts": {name: 0 for name in unique_dests.values()},
            "current_link": source.last_processed_link,
        }
        _catchup_jobs[source_id] = job

        if not missing_msgs:
            job["status"] = "completed"
            return {
                "status": "ok",
                "processed": 0,
                "forwarded": 0,
                "last_link": source.last_processed_link,
                "target_counts": job["target_counts"],
            }

        last_ui_update = 0.0
        if on_progress:
            try:
                await on_progress(dict(job))
                last_ui_update = time.monotonic()
            except Exception:
                pass

        for message in missing_msgs:
            if job["pause_requested"]:
                job["status"] = "paused"
                if on_progress:
                    try:
                        await on_progress(dict(job))
                    except Exception:
                        pass
                return {
                    "status": "paused",
                    "processed": job["processed"],
                    "remaining": job["remaining"],
                    "forwarded": job["forwarded"],
                    "last_link": job["current_link"],
                    "target_counts": job["target_counts"],
                }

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
                    await asyncio.sleep(0.3)

                send_client = await _get_client_for_mapping(mapping)
                forwarded_any = False

                for dest_link in mapping.destination_links:
                    dest = dest_link.destination
                    dest_id = _fix_chat_id(dest.chat_id)
                    dest_name = dest.title or str(dest.chat_id)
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
                        record_destination_forwarded(
                            db_session, dest.id, file_sig=get_message_signature(message)
                        )
                        job["forwarded"] += 1
                        job["target_counts"][dest_name] = job["target_counts"].get(dest_name, 0) + 1
                        forwarded_any = True
                        await asyncio.sleep(0.2)
                    except Exception as e:
                        print(f"[Catchup] Mapping {mapping.id} -> Error to {dest_id}: {e}")

                if forwarded_any:
                    record_forward_success(db_session, mapping.id, msg_link, now_str)

            record_source_processed(db_session, source.chat_id, msg_link, now_str)
            job["processed"] += 1
            job["remaining"] = max(0, job["total"] - job["processed"])
            if msg_link:
                job["current_link"] = msg_link

            now_mono = time.monotonic()
            if on_progress and (now_mono - last_ui_update >= 2.0 or job["remaining"] == 0):
                try:
                    await on_progress(dict(job))
                    last_ui_update = now_mono
                except Exception:
                    pass

        job["status"] = "completed"
        if job["forwarded"] > 0:
            from forwarder.logger import send_log_message
            await send_log_message(
                app_client or reader_client,
                f"✅ **Old Files Synced**\n"
                f"• **Source:** `{src_title}`\n"
                f"• **Processed:** `{job['processed']}` | **Forwarded:** `{job['forwarded']}`\n"
                f"• **Last Link:** {job['current_link']}",
            )
        return {
            "status": "ok",
            "processed": job["processed"],
            "remaining": 0,
            "forwarded": job["forwarded"],
            "last_link": job["current_link"],
            "target_counts": job["target_counts"],
        }

    except Exception as e:
        print(f"[Catchup] Unexpected error for source {source_id}: {e}")
        if source_id in _catchup_jobs:
            _catchup_jobs[source_id]["status"] = "error"
        return {"status": "error", "processed": 0, "forwarded": 0, "error": str(e)}
    finally:
        for cli in temp_clients_by_acc.values():
            try:
                await cli.stop()
            except Exception:
                pass
        db_session.close()


def format_live_sync_text(job: dict) -> str:
    """Format the real-time catch-up sync screen."""
    total = job.get("total", 0)
    processed = job.get("processed", 0)
    remaining = job.get("remaining", 0)
    forwarded = job.get("forwarded", 0)
    target_cnt = job.get("target_channels_count", 0)
    current_link = job.get("current_link") or "N/A"
    status = job.get("status", "running")

    pct = int((processed / total) * 100) if total > 0 else 100
    filled = int(round(10 * pct / 100))
    bar = "■" * filled + "□" * (10 - filled)

    header = "🔄 **SYNCING OLD / MISSED FILES (LIVE)**"
    if status == "paused":
        header = "⏸️ **SYNC PAUSED**"

    target_lines = []
    for t_name, t_cnt in (job.get("target_counts") or {}).items():
        target_lines.append(f"   • **{t_name}:** `{t_cnt}` file(s)")
    targets_block = "\n".join(target_lines) if target_lines else "   _No targets_"

    return (
        f"{header}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📡 **Source:** `{job.get('source_title', 'Unknown')}`\n"
        f"📊 **Progress:** `[{bar}] {pct}%`\n"
        f"📨 **Processed:** `{processed} / {total}`\n"
        f"⏳ **Remaining:** `{remaining}` message(s)\n"
        f"📦 **Total Forwarded:** `{forwarded}` file(s)\n"
        f"📤 **Target Channels ({target_cnt}):**\n{targets_block}\n\n"
        f"🔗 **Live Last Link:**\n{current_link}"
    )


async def startup_check_and_schedule(source_id: int, app_client):
    """
    On bot restart:
      - If last link is empty -> warn admin with button to set it.
      - If up to date -> notify admin that files are up to date.
      - If missing files exist -> notify admin with 'Forward Missing Files Now' button,
        and auto-trigger catch-up after 2 minutes if admin doesn't click.
    """
    if not app_client or config.ADMIN_USER_ID == 0:
        return

    from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

    status_info = await check_source_sync_status(source_id)
    st = status_info.get("status")
    src_title = status_info.get("source_title", f"Source #{source_id}")

    if st == "empty_link":
        try:
            await app_client.send_message(
                chat_id=config.ADMIN_USER_ID,
                text=(
                    f"⚠️ **Warning: Last Message Link is Empty**\n\n"
                    f"📡 **Source Channel:** `{src_title}`\n\n"
                    f"No Last Processed Message Link is set. Please set it now so missing files "
                    f"during bot downtime can be identified and forwarded automatically."
                ),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔗 Set Last Source Link", callback_data=f"fwd_set_src_link_{source_id}")],
                    [InlineKeyboardButton("📈 Open Forward Dashboard", callback_data="forward_dashboard")],
                ]),
            )
        except Exception as e:
            print(f"[StartupCheck] Failed empty_link notify for {source_id}: {e}")
        return

    if st == "invalid_link":
        try:
            await app_client.send_message(
                chat_id=config.ADMIN_USER_ID,
                text=(
                    f"⚠️ **Invalid Last Source Link**\n\n"
                    f"📡 **Source Channel:** `{src_title}`\n"
                    f"🔗 `{status_info.get('link', '')}`\n\n"
                    f"Please update it in **Forward Dashboard**."
                ),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔗 Update Last Source Link", callback_data=f"fwd_set_src_link_{source_id}")],
                ]),
            )
        except Exception as e:
            print(f"[StartupCheck] Failed invalid_link notify for {source_id}: {e}")
        return

    if st == "up_to_date":
        try:
            await app_client.send_message(
                chat_id=config.ADMIN_USER_ID,
                text=(
                    f"✅ **Last Files Are Up to Date!**\n\n"
                    f"📡 **Source Channel:** `{src_title}`\n"
                    f"📌 **Last Message ID:** `#{status_info.get('last_msg_id')}` "
                    f"(matches latest message in channel — no missing files)."
                ),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📈 Open Forward Dashboard", callback_data="forward_dashboard")],
                ]),
            )
        except Exception as e:
            print(f"[StartupCheck] Failed up_to_date notify for {source_id}: {e}")
        return

    if st == "error":
        try:
            await app_client.send_message(
                chat_id=config.ADMIN_USER_ID,
                text=(
                    f"⚠️ **Startup Sync Check Error**\n\n"
                    f"📡 **Source Channel:** `{src_title}`\n"
                    f"❗ **Reason:** `{status_info.get('error', 'Unknown error')}`"
                ),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📈 Open Forward Dashboard", callback_data="forward_dashboard")],
                ]),
            )
        except Exception as e:
            print(f"[StartupCheck] Failed error notify for {source_id}: {e}")
        return

    if st == "missing":
        match_res = await verify_source_target_match(source_id)
        if not match_res.get("matched", True):
            try:
                await app_client.send_message(
                    chat_id=config.ADMIN_USER_ID,
                    text=(
                        f"⚠️ **Source & Target Last Message Mismatch!**\n\n"
                        f"📡 **Source:** `{src_title}`\n"
                        f"   • Last Link File: `{match_res.get('src_label')}`\n"
                        f"📤 **Target:** `{match_res.get('dest_title')}`\n"
                        f"   • Target Last File: `{match_res.get('dst_label')}`\n\n"
                        f"Please update the **Last Source Message Link** to sync properly before forwarding."
                    ),
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("🔗 Update Last Source Link", callback_data=f"fwd_set_src_link_{source_id}")],
                        [InlineKeyboardButton("▶️ Force Sync Anyway", callback_data=f"fwd_force_catchup_src_{source_id}")],
                        [InlineKeyboardButton("📈 Open Forward Dashboard", callback_data="forward_dashboard")],
                    ]),
                )
            except Exception as e:
                print(f"[StartupCheck] Failed mismatch notify for {source_id}: {e}")
            return

        missing_count = status_info.get("missing_count", 0)
        last_id = status_info.get("last_msg_id")
        top_id = status_info.get("top_id")

        from forwarder.logger import send_log_message
        await send_log_message(
            app_client,
            f"🔎 **Old / Missing Files Detected**\n"
            f"• **Source:** `{src_title}`\n"
            f"• **Missing:** `{missing_count}` message(s) (`#{last_id}` ➡️ `#{top_id}`)",
        )

        try:
            alert_msg = await app_client.send_message(
                chat_id=config.ADMIN_USER_ID,
                text=(
                    f"⚠️ **Missing Files Detected After Restart!**\n\n"
                    f"📡 **Source Channel:** `{src_title}`\n"
                    f"📌 **Last Processed:** `#{last_id}`\n"
                    f"🆕 **Latest in Channel:** `#{top_id}`\n"
                    f"📦 **Missing Messages:** `{missing_count}`\n\n"
                    f"Click **▶️ Forward Missing Files Now** below, or the bot will "
                    f"**automatically start forwarding in 2 minutes**."
                ),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("▶️ Forward Missing Files Now", callback_data=f"fwd_catchup_src_{source_id}")],
                    [InlineKeyboardButton("📈 Open Forward Dashboard", callback_data="forward_dashboard")],
                ]),
            )
        except Exception as e:
            print(f"[StartupCheck] Failed missing notify for {source_id}: {e}")
            return

        async def _auto_trigger():
            try:
                await asyncio.sleep(120)
                if _catchup_jobs.get(source_id, {}).get("status") == "running":
                    return

                async def _on_prog(job_snap):
                    try:
                        await alert_msg.edit_text(
                            format_live_sync_text(job_snap),
                            reply_markup=InlineKeyboardMarkup([
                                [InlineKeyboardButton("⏸️ Pause Sync", callback_data=f"fwd_pause_src_{source_id}")],
                            ]),
                            disable_web_page_preview=True,
                        )
                    except Exception:
                        pass

                res = await catchup_source_messages(
                    source_id, app_client=app_client, is_startup=True, on_progress=_on_prog
                )
                if res.get("status") == "ok":
                    t_lines = [
                        f"   • **{k}:** `{v}` file(s)"
                        for k, v in (res.get("target_counts") or {}).items()
                    ]
                    t_block = "\n".join(t_lines) if t_lines else "   _None_"
                    await alert_msg.edit_text(
                        f"✅ **Old Files Synced (Auto-Triggered)!**\n\n"
                        f"📡 **Source:** `{src_title}`\n"
                        f"📨 **Messages Processed:** `{res.get('processed', 0)}`\n"
                        f"📦 **Files Forwarded:** `{res.get('forwarded', 0)}`\n"
                        f"📤 **Targets:**\n{t_block}\n\n"
                        f"🔗 **Updated Last Link:**\n{res.get('last_link', 'N/A')}",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("📈 Open Forward Dashboard", callback_data="forward_dashboard")],
                        ]),
                        disable_web_page_preview=True,
                    )
                elif res.get("status") == "paused":
                    await alert_msg.edit_text(
                        f"⏸️ **Auto-Sync Paused**\n\n"
                        f"📡 **Source:** `{src_title}`\n"
                        f"📨 **Processed:** `{res.get('processed', 0)}` | **Remaining:** `{res.get('remaining', 0)}`\n"
                        f"🔗 **Last Link Saved:**\n{res.get('last_link', 'N/A')}",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("▶️ Resume Sync", callback_data=f"fwd_catchup_src_{source_id}")],
                            [InlineKeyboardButton("📈 Open Forward Dashboard", callback_data="forward_dashboard")],
                        ]),
                        disable_web_page_preview=True,
                    )
            except asyncio.CancelledError:
                pass
            except Exception as ex:
                print(f"[StartupCheck] Auto-trigger error for {source_id}: {ex}")
            finally:
                _pending_auto_timers.pop(source_id, None)

        cancel_auto_timer(source_id)
        _pending_auto_timers[source_id] = asyncio.create_task(_auto_trigger())
