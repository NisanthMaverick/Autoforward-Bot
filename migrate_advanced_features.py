import sys
from sqlalchemy import text
from database.crud import engine

def migrate():
    with engine.begin() as conn:
        try:
            conn.execute(text("ALTER TABLE mappings ADD COLUMN delay INTEGER DEFAULT 0 NOT NULL"))
            print("Added delay to mappings")
        except Exception as e:
            print(f"Error mapping: {e}")
            
        try:
            conn.execute(text("ALTER TABLE filters ADD COLUMN custom_caption VARCHAR"))
            print("Added custom_caption to filters")
        except Exception as e:
            print(f"Error caption: {e}")
            
        try:
            conn.execute(text("ALTER TABLE filters ADD COLUMN remove_mentions BOOLEAN DEFAULT FALSE NOT NULL"))
            print("Added remove_mentions to filters")
        except Exception as e:
            print(f"Error mentions: {e}")

if __name__ == "__main__":
    migrate()
