import asyncio
asyncio.set_event_loop(asyncio.new_event_loop())

from database.crud import get_session
from sqlalchemy import text

s = get_session()
result = s.execute(text(
    "SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name"
))
tables = [r[0] for r in result]
print("Tables in PostgreSQL DB:")
for t in tables:
    print(f"  [OK] {t}")
s.close()
print(f"\nTotal: {len(tables)} tables")
