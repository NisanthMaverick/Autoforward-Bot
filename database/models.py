from sqlalchemy import Column, Integer, String, BigInteger, Boolean, ForeignKey, JSON
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()

class User(Base):
    __tablename__ = 'users'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(BigInteger, unique=True, nullable=False)
    username = Column(String, nullable=True)
    is_authorized = Column(Boolean, default=False, nullable=False)

    accounts = relationship("Account", back_populates="user", cascade="all, delete-orphan")
    sources = relationship("Source", back_populates="user", cascade="all, delete-orphan")
    destinations = relationship("Destination", back_populates="user", cascade="all, delete-orphan")
    mappings = relationship("Mapping", back_populates="user", cascade="all, delete-orphan")


class Account(Base):
    """Represents a connected Telegram Bot or Userbot"""
    __tablename__ = 'accounts'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)
    name = Column(String, nullable=False)
    session_string = Column(String, nullable=False)  # Session string or bot token
    is_bot = Column(Boolean, default=True, nullable=False)

    user = relationship("User", back_populates="accounts")
    mappings = relationship("Mapping", back_populates="account")


class Source(Base):
    __tablename__ = 'sources'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)
    chat_id = Column(BigInteger, nullable=False)
    title = Column(String, nullable=True)
    processed_count = Column(Integer, default=0, nullable=False)
    last_processed_link = Column(String, nullable=True)
    last_processed_at = Column(String, nullable=True)

    user = relationship("User", back_populates="sources")
    mapping_links = relationship("MappingSource", back_populates="source", cascade="all, delete-orphan")


class Destination(Base):
    __tablename__ = 'destinations'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)
    chat_id = Column(BigInteger, nullable=False)
    title = Column(String, nullable=True)
    forwarded_count = Column(Integer, default=0, nullable=False)
    last_file_sig = Column(String, nullable=True)

    user = relationship("User", back_populates="destinations")
    mapping_links = relationship("MappingDestination", back_populates="destination", cascade="all, delete-orphan")


class Mapping(Base):
    """A forwarding configuration rule"""
    __tablename__ = 'mappings'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete="CASCADE"), nullable=False)
    account_id = Column(Integer, ForeignKey('accounts.id', ondelete="SET NULL"), nullable=True)
    name = Column(String, nullable=False)
    is_active = Column(Boolean, default=False, nullable=False)
    log_channel_id = Column(BigInteger, nullable=True)
    delay = Column(Integer, default=0, nullable=False)
    forwarded_count = Column(Integer, default=0, nullable=False)
    last_forwarded_link = Column(String, nullable=True)
    last_forwarded_at = Column(String, nullable=True)
    route_type = Column(String, default="normal", nullable=False)
    series_name = Column(String, nullable=True)
    series_year = Column(String, nullable=True)
    last_season = Column(Integer, default=0, nullable=False)
    last_episode = Column(Integer, default=0, nullable=False)
    batch_size = Column(Integer, default=4, nullable=False)
    end_emoji = Column(String, nullable=True)
    header_template = Column(String, nullable=True)
    bold_header = Column(Boolean, default=True, nullable=False)
    header_styles = Column(JSON, default=lambda: ["bold"], nullable=True)
    allowed_qualities = Column(JSON, default=list, nullable=False)
    quality_wait_hours = Column(Integer, default=2, nullable=False)
    wait_notify_enabled = Column(Boolean, default=True, nullable=False)
    wait_notify_interval_mins = Column(Integer, default=60, nullable=False)

    user = relationship("User", back_populates="mappings")
    account = relationship("Account", back_populates="mappings")
    
    source_links = relationship("MappingSource", back_populates="mapping", cascade="all, delete-orphan")
    destination_links = relationship("MappingDestination", back_populates="mapping", cascade="all, delete-orphan")
    filters = relationship("Filter", back_populates="mapping", uselist=False, cascade="all, delete-orphan")


class MappingSource(Base):
    """Many-to-many link between Mappings and Sources"""
    __tablename__ = 'mapping_sources'
    
    mapping_id = Column(Integer, ForeignKey('mappings.id', ondelete="CASCADE"), primary_key=True)
    source_id = Column(Integer, ForeignKey('sources.id', ondelete="CASCADE"), primary_key=True)

    mapping = relationship("Mapping", back_populates="source_links")
    source = relationship("Source", back_populates="mapping_links")


class MappingDestination(Base):
    """Many-to-many link between Mappings and Destinations"""
    __tablename__ = 'mapping_destinations'
    
    mapping_id = Column(Integer, ForeignKey('mappings.id', ondelete="CASCADE"), primary_key=True)
    destination_id = Column(Integer, ForeignKey('destinations.id', ondelete="CASCADE"), primary_key=True)

    mapping = relationship("Mapping", back_populates="destination_links")
    destination = relationship("Destination", back_populates="mapping_links")


class Filter(Base):
    """Granular filters applied to a specific mapping"""
    __tablename__ = 'filters'
    
    mapping_id = Column(Integer, ForeignKey('mappings.id', ondelete="CASCADE"), primary_key=True)
    
    # Keyword filters
    whitelist_words = Column(JSON, default=list, nullable=False)
    blacklist_words = Column(JSON, default=list, nullable=False)
    
    # Media type toggles
    allow_photos = Column(Boolean, default=True, nullable=False)
    allow_videos = Column(Boolean, default=True, nullable=False)
    allow_documents = Column(Boolean, default=True, nullable=False)
    allow_audio = Column(Boolean, default=True, nullable=False)
    allow_voice = Column(Boolean, default=True, nullable=False)
    allow_links = Column(Boolean, default=True, nullable=False)
    allow_text = Column(Boolean, default=True, nullable=False)
    allow_stickers = Column(Boolean, default=True, nullable=False)
    forward_tag = Column(Boolean, default=True, nullable=False)
    custom_caption = Column(String, nullable=True)
    remove_mentions = Column(Boolean, default=False, nullable=False)
    remove_words = Column(JSON, default=list, nullable=False)
    block_series = Column(Boolean, default=False, nullable=False)
    
    # Document extension whitelist (empty = allow all)
    # e.g. [".pdf", ".mkv", ".zip"]
    doc_types = Column(JSON, default=list, nullable=False)

    mapping = relationship("Mapping", back_populates="filters")


class BotSetting(Base):
    """Global bot settings (e.g. log_channel_id)"""
    __tablename__ = 'bot_settings'

    key = Column(String, primary_key=True)
    value = Column(String, nullable=True)
