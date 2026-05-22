import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

import asyncio
asyncio.set_event_loop(asyncio.new_event_loop())

from database.crud import get_session
from database.models import User, Account, Source, Destination, Mapping

s = get_session()
try:
    print("=== USERS ===")
    for u in s.query(User).all():
        print(f"User ID: {u.id}, Telegram ID: {u.telegram_id}, Username: {u.username}")

    print("\n=== ACCOUNTS ===")
    for a in s.query(Account).all():
        # Mask session string for privacy
        session_snippet = (a.session_string[:15] + "...") if a.session_string else "None"
        print(f"Account ID: {a.id}, Name: {a.name}, Is Bot: {a.is_bot}, Session/Token: {session_snippet}")

    print("\n=== SOURCES ===")
    for src in s.query(Source).all():
        print(f"Source ID: {src.id}, Title: {src.title}, Chat ID: {src.chat_id}")

    print("\n=== DESTINATIONS ===")
    for d in s.query(Destination).all():
        print(f"Dest ID: {d.id}, Title: {d.title}, Chat ID: {d.chat_id}")

    print("\n=== MAPPINGS ===")
    for m in s.query(Mapping).all():
        print(f"Mapping ID: {m.id}, Name: {m.name}, Is Active: {m.is_active}, Account ID: {m.account_id}")
        print("  Sources:")
        for ms in m.source_links:
            print(f"    - {ms.source.title} (Chat ID: {ms.source.chat_id})")
        print("  Destinations:")
        for md in m.destination_links:
            print(f"    - {md.destination.title} (Chat ID: {md.destination.chat_id})")

finally:
    s.close()
