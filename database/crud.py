from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError
from .models import Base, User, Account, Source, Destination, Mapping, MappingSource, MappingDestination, Filter, BotSetting
from config import DATABASE_URL

connect_args = {}
if DATABASE_URL.startswith("sqlite"):
    connect_args["check_same_thread"] = False
    engine = create_engine(DATABASE_URL, connect_args=connect_args)
else:
    # PostgreSQL: enable pre-ping to detect dropped SSL connections,
    # and recycle connections every 5 minutes to avoid Neon idle timeouts.
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_recycle=300,
        pool_size=5,
        max_overflow=10,
    )
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def init_db():
    Base.metadata.create_all(bind=engine)
    
    # Auto-migration: check if is_authorized column exists
    from sqlalchemy import inspect, text
    inspector = inspect(engine)
    try:
        columns = [c['name'] for c in inspector.get_columns('users')]
        if 'is_authorized' not in columns:
            with engine.connect() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN is_authorized BOOLEAN DEFAULT FALSE"))
                conn.commit()
            print("[Database] Auto-migration: added column 'is_authorized' to users table.")
    except Exception as e:
        print(f"[Database] Auto-migration error: {e}")

    # Auto-migration: check if block_series column exists in filters
    try:
        columns = [c['name'] for c in inspector.get_columns('filters')]
        if 'block_series' not in columns:
            with engine.connect() as conn:
                conn.execute(text("ALTER TABLE filters ADD COLUMN block_series BOOLEAN DEFAULT FALSE NOT NULL"))
                conn.commit()
            print("[Database] Auto-migration: added column 'block_series' to filters table.")
    except Exception as e:
        print(f"[Database] Auto-migration filters 'block_series' error: {e}")

    # Auto-migration: check forward dashboard columns in mappings
    try:
        m_columns = [c['name'] for c in inspector.get_columns('mappings')]
        with engine.connect() as conn:
            if 'forwarded_count' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN forwarded_count INTEGER DEFAULT 0 NOT NULL"))
                conn.commit()
                print("[Database] Auto-migration: added column 'forwarded_count' to mappings table.")
            if 'last_forwarded_link' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN last_forwarded_link VARCHAR"))
                conn.commit()
                print("[Database] Auto-migration: added column 'last_forwarded_link' to mappings table.")
            if 'last_forwarded_at' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN last_forwarded_at VARCHAR"))
                conn.commit()
                print("[Database] Auto-migration: added column 'last_forwarded_at' to mappings table.")
    except Exception as e:
        print(f"[Database] Auto-migration mappings dashboard columns error: {e}")

    # Auto-migration: check forward dashboard columns in sources & destinations
    try:
        s_columns = [c['name'] for c in inspector.get_columns('sources')]
        d_columns = [c['name'] for c in inspector.get_columns('destinations')]
        with engine.connect() as conn:
            if 'processed_count' not in s_columns:
                conn.execute(text("ALTER TABLE sources ADD COLUMN processed_count INTEGER DEFAULT 0 NOT NULL"))
                conn.commit()
            if 'last_processed_link' not in s_columns:
                conn.execute(text("ALTER TABLE sources ADD COLUMN last_processed_link VARCHAR"))
                conn.commit()
            if 'last_processed_at' not in s_columns:
                conn.execute(text("ALTER TABLE sources ADD COLUMN last_processed_at VARCHAR"))
                conn.commit()
            if 'forwarded_count' not in d_columns:
                conn.execute(text("ALTER TABLE destinations ADD COLUMN forwarded_count INTEGER DEFAULT 0 NOT NULL"))
                conn.commit()
            if 'last_file_sig' not in d_columns:
                conn.execute(text("ALTER TABLE destinations ADD COLUMN last_file_sig VARCHAR"))
                conn.commit()
    except Exception as e:
        print(f"[Database] Auto-migration sources/destinations dashboard columns error: {e}")

    # Auto-migration: check webseries columns in mappings
    try:
        m_columns = [c['name'] for c in inspector.get_columns('mappings')]
        with engine.connect() as conn:
            if 'route_type' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN route_type VARCHAR DEFAULT 'normal' NOT NULL"))
                conn.commit()
            if 'series_name' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN series_name VARCHAR"))
                conn.commit()
            if 'series_year' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN series_year VARCHAR"))
                conn.commit()
            if 'last_season' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN last_season INTEGER DEFAULT 0 NOT NULL"))
                conn.commit()
            if 'last_episode' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN last_episode INTEGER DEFAULT 0 NOT NULL"))
                conn.commit()
            if 'batch_size' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN batch_size INTEGER DEFAULT 4 NOT NULL"))
                conn.commit()
            if 'end_emoji' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN end_emoji VARCHAR"))
                conn.commit()
            if 'header_template' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN header_template VARCHAR"))
                conn.commit()
            if 'bold_header' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN bold_header BOOLEAN DEFAULT TRUE NOT NULL"))
                conn.commit()
            if 'header_styles' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN header_styles JSON"))
                conn.commit()
            if 'allowed_qualities' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN allowed_qualities JSON DEFAULT '[]' NOT NULL"))
                conn.commit()
            if 'quality_wait_hours' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN quality_wait_hours INTEGER DEFAULT 2 NOT NULL"))
                conn.commit()
            if 'wait_notify_enabled' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN wait_notify_enabled BOOLEAN DEFAULT TRUE NOT NULL"))
                conn.commit()
            if 'wait_notify_interval_mins' not in m_columns:
                conn.execute(text("ALTER TABLE mappings ADD COLUMN wait_notify_interval_mins INTEGER DEFAULT 60 NOT NULL"))
                conn.commit()
    except Exception as e:
        print(f"[Database] Auto-migration mappings webseries columns error: {e}")

def get_session():
    return SessionLocal()

# ─── USER ────────────────────────────────────────────────────────────────────

def is_user_authorized(session, telegram_id: int) -> bool:
    import config
    if config.ADMIN_USER_ID != 0 and telegram_id == config.ADMIN_USER_ID:
        return True
    user = session.query(User).filter(User.telegram_id == telegram_id).first()
    return user is not None and user.is_authorized

def get_all_users(session):
    return session.query(User).all()

def get_or_create_user(session, telegram_id: int, username: str = None) -> User:
    import config
    user = session.query(User).filter(User.telegram_id == telegram_id).first()
    is_admin = (config.ADMIN_USER_ID != 0 and telegram_id == config.ADMIN_USER_ID)
    if not user:
        user = User(telegram_id=telegram_id, username=username, is_authorized=is_admin)
        session.add(user)
        session.commit()
        session.refresh(user)
    else:
        # If the user is the admin but is not authorized in DB, auto-authorize them
        if is_admin and not user.is_authorized:
            user.is_authorized = True
            session.commit()
            session.refresh(user)
    return user


def get_user_by_telegram_id(session, telegram_id: int) -> User:
    return session.query(User).filter(User.telegram_id == telegram_id).first()

# ─── ACCOUNTS ─────────────────────────────────────────────────────────────────

def add_account(session, user_id: int, name: str, session_string: str, is_bot: bool = True) -> Account:
    existing = session.query(Account).filter(
        Account.user_id == user_id,
        Account.session_string == session_string
    ).first()
    if existing:
        if existing.name != name:
            existing.name = name
            session.commit()
            session.refresh(existing)
        return existing
    account = Account(user_id=user_id, name=name, session_string=session_string, is_bot=is_bot)
    session.add(account)
    session.commit()
    session.refresh(account)
    return account

def get_user_accounts(session, user_id: int):
    return session.query(Account).filter(Account.user_id == user_id).all()

def get_account(session, account_id: int) -> Account:
    return session.query(Account).filter(Account.id == account_id).first()

def delete_account(session, account_id: int):
    account = session.query(Account).filter(Account.id == account_id).first()
    if account:
        session.delete(account)
        session.commit()
        return True
    return False

# ─── SOURCES ──────────────────────────────────────────────────────────────────

def add_source(session, user_id: int, chat_id: int, title: str) -> Source:
    existing = session.query(Source).filter(
        Source.user_id == user_id,
        Source.chat_id == chat_id
    ).first()
    if existing:
        if existing.title != title:
            existing.title = title
            session.commit()
            session.refresh(existing)
        return existing
    source = Source(user_id=user_id, chat_id=chat_id, title=title)
    session.add(source)
    session.commit()
    session.refresh(source)
    return source

def get_user_sources(session, user_id: int):
    return session.query(Source).filter(Source.user_id == user_id).all()

def get_source(session, source_id: int) -> Source:
    return session.query(Source).filter(Source.id == source_id).first()

def delete_source(session, source_id: int):
    source = session.query(Source).filter(Source.id == source_id).first()
    if source:
        session.delete(source)
        session.commit()
        return True
    return False

# ─── DESTINATIONS ─────────────────────────────────────────────────────────────

def add_destination(session, user_id: int, chat_id: int, title: str) -> Destination:
    existing = session.query(Destination).filter(
        Destination.user_id == user_id,
        Destination.chat_id == chat_id
    ).first()
    if existing:
        if existing.title != title:
            existing.title = title
            session.commit()
            session.refresh(existing)
        return existing
    destination = Destination(user_id=user_id, chat_id=chat_id, title=title)
    session.add(destination)
    session.commit()
    session.refresh(destination)
    return destination

def get_user_destinations(session, user_id: int):
    return session.query(Destination).filter(Destination.user_id == user_id).all()

def get_destination(session, dest_id: int) -> Destination:
    return session.query(Destination).filter(Destination.id == dest_id).first()

def delete_destination(session, dest_id: int):
    dest = session.query(Destination).filter(Destination.id == dest_id).first()
    if dest:
        session.delete(dest)
        session.commit()
        return True
    return False

# ─── MAPPINGS ─────────────────────────────────────────────────────────────────

def create_mapping(session, user_id: int, name: str, account_id: int = None, route_type: str = "normal") -> Mapping:
    mapping = Mapping(user_id=user_id, name=name, account_id=account_id, route_type=route_type)
    session.add(mapping)
    session.commit()
    
    # Create default empty filters
    filters = Filter(
        mapping_id=mapping.id,
        whitelist_words=[],
        blacklist_words=[],
        remove_words=[],
        doc_types=[]
    )
    session.add(filters)
    session.commit()
    session.refresh(mapping)
    return mapping

def get_mapping(session, mapping_id: int) -> Mapping:
    return session.query(Mapping).filter(Mapping.id == mapping_id).first()

def get_user_mappings(session, user_id: int, route_type: str = None):
    q = session.query(Mapping).filter(Mapping.user_id == user_id)
    if route_type:
        q = q.filter(Mapping.route_type == route_type)
    return q.all()

def get_setting(session, key: str) -> str | None:
    row = session.query(BotSetting).filter(BotSetting.key == key).first()
    return row.value if row else None

def set_setting(session, key: str, value: str | None):
    row = session.query(BotSetting).filter(BotSetting.key == key).first()
    if row:
        row.value = value
    else:
        row = BotSetting(key=key, value=value)
        session.add(row)
    session.commit()
    return row

def update_webseries_config(session, mapping_id: int, **kwargs):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        for k, v in kwargs.items():
            if hasattr(mapping, k):
                setattr(mapping, k, v)
        session.commit()
        session.refresh(mapping)
    return mapping

def get_mapping_header_styles(mapping) -> list[str]:
    """Return selected header formatting styles for a mapping, falling back to legacy bold_header."""
    styles = getattr(mapping, "header_styles", None)
    if styles is not None:
        return list(styles)
    return ["bold"] if getattr(mapping, "bold_header", True) else []


def toggle_webseries_header_style(session, mapping_id: int, style: str):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        current = get_mapping_header_styles(mapping)
        if style in current:
            current.remove(style)
        else:
            if style == "blockquote" and "blockquote_expandable" in current:
                current.remove("blockquote_expandable")
            elif style == "blockquote_expandable" and "blockquote" in current:
                current.remove("blockquote")
            current.append(style)
        mapping.header_styles = current
        mapping.bold_header = "bold" in current
        session.commit()
        session.refresh(mapping)
    return mapping


def clear_webseries_header_styles(session, mapping_id: int):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        mapping.header_styles = []
        mapping.bold_header = False
        session.commit()
        session.refresh(mapping)
    return mapping


def toggle_webseries_quality(session, mapping_id: int, quality: str):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        current = list(mapping.allowed_qualities or [])
        if quality in current:
            current.remove(quality)
        else:
            current.append(quality)
        mapping.allowed_qualities = current
        session.commit()
        session.refresh(mapping)
    return mapping

def get_all_mappings(session):
    return session.query(Mapping).order_by(Mapping.id).all()

def get_all_sources(session):
    return session.query(Source).order_by(Source.id).all()

def get_all_destinations(session):
    return session.query(Destination).order_by(Destination.id).all()

def record_source_processed(session, chat_id: int, message_link: str = None, timestamp_str: str = None):
    """Update last_processed_link and processed_count for all Source rows matching chat_id."""
    sources = session.query(Source).filter(Source.chat_id == chat_id).all()
    for src in sources:
        src.processed_count = (src.processed_count or 0) + 1
        if message_link:
            src.last_processed_link = message_link
        if timestamp_str:
            src.last_processed_at = timestamp_str
    if sources:
        session.commit()

def record_destination_forwarded(session, dest_id: int, file_sig: str = None):
    dest = session.query(Destination).filter(Destination.id == dest_id).first()
    if dest:
        dest.forwarded_count = (dest.forwarded_count or 0) + 1
        if file_sig:
            dest.last_file_sig = file_sig
        session.commit()

def update_source_last_link(session, source_id: int, link: str | None):
    src = session.query(Source).filter(Source.id == source_id).first()
    if src:
        src.last_processed_link = link
        session.commit()
    return src

def record_forward_success(session, mapping_id: int, message_link: str = None, timestamp_str: str = None):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        mapping.forwarded_count = (mapping.forwarded_count or 0) + 1
        if message_link:
            mapping.last_forwarded_link = message_link
        if timestamp_str:
            mapping.last_forwarded_at = timestamp_str
        session.commit()

def update_mapping_last_link(session, mapping_id: int, link: str | None):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        mapping.last_forwarded_link = link
        session.commit()
    return mapping

def update_mapping_status(session, mapping_id: int, is_active: bool):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        mapping.is_active = is_active
        session.commit()

def update_mapping_account(session, mapping_id: int, account_id: int):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        mapping.account_id = account_id
        session.commit()

def delete_mapping(session, mapping_id: int):
    mapping = session.query(Mapping).filter(Mapping.id == mapping_id).first()
    if mapping:
        session.delete(mapping)
        session.commit()
        return True
    return False

def set_mapping_sources(session, mapping_id: int, source_ids: list):
    session.query(MappingSource).filter(MappingSource.mapping_id == mapping_id).delete()
    for s_id in source_ids:
        session.add(MappingSource(mapping_id=mapping_id, source_id=s_id))
    session.commit()

def set_mapping_destinations(session, mapping_id: int, dest_ids: list):
    session.query(MappingDestination).filter(MappingDestination.mapping_id == mapping_id).delete()
    for d_id in dest_ids:
        session.add(MappingDestination(mapping_id=mapping_id, destination_id=d_id))
    session.commit()

def get_mapping_source_ids(session, mapping_id: int) -> list:
    links = session.query(MappingSource).filter(MappingSource.mapping_id == mapping_id).all()
    return [l.source_id for l in links]

def get_mapping_dest_ids(session, mapping_id: int) -> list:
    links = session.query(MappingDestination).filter(MappingDestination.mapping_id == mapping_id).all()
    return [l.destination_id for l in links]

# ─── FILTERS ──────────────────────────────────────────────────────────────────

def get_filter(session, mapping_id: int) -> Filter:
    return session.query(Filter).filter(Filter.mapping_id == mapping_id).first()

def toggle_filter_field(session, mapping_id: int, field: str):
    f = session.query(Filter).filter(Filter.mapping_id == mapping_id).first()
    if f and hasattr(f, field):
        setattr(f, field, not getattr(f, field))
        session.commit()
    return f

def update_whitelist(session, mapping_id: int, words: list):
    f = session.query(Filter).filter(Filter.mapping_id == mapping_id).first()
    if f:
        f.whitelist_words = words
        session.commit()
    return f

def update_blacklist(session, mapping_id: int, words: list):
    f = session.query(Filter).filter(Filter.mapping_id == mapping_id).first()
    if f:
        f.blacklist_words = words
        session.commit()
    return f

def update_remove_words(session, mapping_id: int, words: list):
    f = session.query(Filter).filter(Filter.mapping_id == mapping_id).first()
    if f:
        f.remove_words = words
        session.commit()
    return f

def toggle_doc_type(session, mapping_id: int, ext: str):
    """Toggle a file extension in the doc_types filter list."""
    f = session.query(Filter).filter(Filter.mapping_id == mapping_id).first()
    if f:
        current = list(f.doc_types or [])
        if ext in current:
            current.remove(ext)
        else:
            current.append(ext)
        f.doc_types = current
        session.commit()
    return f

# ─── FORWARDER ────────────────────────────────────────────────────────────────

def get_active_mappings_for_source(session, chat_id: int):
    """
    Returns all active Mappings where chat_id is one of the Sources.
    """
    return (
        session.query(Mapping)
        .join(MappingSource)
        .join(Source)
        .filter(
            Mapping.is_active == True,
            Source.chat_id == chat_id
        )
        .all()
    )

