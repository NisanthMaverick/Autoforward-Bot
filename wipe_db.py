import os
from sqlalchemy import create_engine, text
from config import DATABASE_URL

engine = create_engine(DATABASE_URL)

from sqlalchemy import MetaData

def drop_all_tables():
    meta = MetaData()
    meta.reflect(bind=engine)
    meta.drop_all(bind=engine)

if __name__ == "__main__":
    print("Wiping entire database...")
    drop_all_tables()
    print("Database wiped successfully.")
