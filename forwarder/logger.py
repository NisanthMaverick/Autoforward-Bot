from database.crud import get_session, get_setting


async def send_log_message(client, text: str):
    """
    Send a log message to the globally configured Log Channel (if set).
    Prefers the Master Bot (main.app) since the admin adds Master Bot to the Log Channel,
    falling back to the passed client.
    """
    if not text:
        return
    db = get_session()
    try:
        log_chat_id = get_setting(db, "log_channel_id")
        if not log_chat_id:
            return
        try:
            chat_id = int(log_chat_id)
        except ValueError:
            chat_id = log_chat_id

        sender = None
        try:
            import main
            if getattr(main, "app", None) and getattr(main.app, "is_connected", False):
                sender = main.app
        except Exception:
            pass
        if not sender:
            sender = client
        if not sender:
            return

        await sender.send_message(chat_id=chat_id, text=text, disable_web_page_preview=True)
    except Exception as e:
        print(f"[LogChannel] Failed to send log: {e}")
    finally:
        db.close()
