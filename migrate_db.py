import asyncio
asyncio.set_event_loop(asyncio.new_event_loop())
from database.crud import get_session
from sqlalchemy import text

db = get_session()
try:
    migrations = [
        "ALTER TABLE filters ADD COLUMN IF NOT EXISTS allow_text BOOLEAN DEFAULT TRUE NOT NULL;",
        "ALTER TABLE filters ADD COLUMN IF NOT EXISTS allow_stickers BOOLEAN DEFAULT TRUE NOT NULL;",
        "ALTER TABLE filters ADD COLUMN IF NOT EXISTS doc_types JSON DEFAULT '[]'::json NOT NULL;",
    ]
    for sql in migrations:
        db.execute(text(sql))
        print(f"OK: {sql[:60]}...")
    db.commit()
    print("\nAll columns migrated successfully!")

    # Verify
    result = db.execute(text("""
        SELECT column_name FROM information_schema.columns
        WHERE table_name = 'filters'
        ORDER BY ordinal_position
    """))
    print("\nCurrent filters columns:")
    for row in result:
        print(f"  - {row[0]}")
except Exception as e:
    print("Migration error:", e)
    db.rollback()
finally:
    db.close()
