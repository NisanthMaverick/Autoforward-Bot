import sys
from sqlalchemy import text
from database.crud import engine

def migrate():
    with engine.begin() as conn:
        try:
            # Attempt to add remove_words as JSON (PostgreSQL/SQLite compatible)
            conn.execute(text("ALTER TABLE filters ADD COLUMN remove_words JSON DEFAULT '[]' NOT NULL"))
            print("Successfully added remove_words column to filters table (JSON type)")
        except Exception as e:
            print(f"Failed to add JSON column, trying TEXT fallback: {e}")
            try:
                conn.execute(text("ALTER TABLE filters ADD COLUMN remove_words TEXT DEFAULT '[]' NOT NULL"))
                print("Successfully added remove_words column to filters table (TEXT fallback)")
            except Exception as ex:
                print(f"Migration failed: {ex}")

if __name__ == "__main__":
    migrate()
