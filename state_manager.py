# state_manager.py
# Manages per-user conversation state for multi-step input flows.
# States are stored in memory (dict) and cleared once consumed.

# State keys
STATE_IDLE = None
STATE_ADD_SOURCE          = "add_source"
STATE_ADD_DEST            = "add_dest"
STATE_ADD_BOT_TOKEN       = "add_bot_token"
STATE_ADD_USERBOT_SESSION = "add_userbot_session"
STATE_CREATE_MAPPING      = "create_mapping"
STATE_ADD_WHITELIST_WORD  = "add_whitelist_word"
STATE_ADD_BLACKLIST_WORD  = "add_blacklist_word"
STATE_CUSTOM_CAPTION      = "add_custom_caption"
STATE_ADD_REMOVE_WORD     = "add_remove_word"
STATE_ADMIN_ADD_AUTH      = "admin_add_auth"
STATE_ADMIN_REVOKE_AUTH   = "admin_revoke_auth"
STATE_ADMIN_BROADCAST     = "admin_broadcast"
STATE_SET_LAST_LINK       = "set_last_link"
STATE_WS_SERIES_NAME      = "ws_series_name"
STATE_WS_SERIES_YEAR      = "ws_series_year"
STATE_WS_LAST_EPISODE     = "ws_last_episode"
STATE_WS_END_EMOJI        = "ws_end_emoji"
STATE_WS_BATCH_SIZE       = "ws_batch_size"
STATE_WS_HEADER_FORMAT    = "ws_header_format"
STATE_WS_WAIT_HOURS       = "ws_wait_hours"
STATE_WS_NOTIFY_MINS      = "ws_notify_mins"
STATE_SET_LOG_CHANNEL     = "set_log_channel"


# In-memory store: { telegram_user_id: {"state": STATE_*, "data": {...}} }
_user_states: dict = {}


def set_state(user_id: int, state: str, data: dict = None):
    """Set a user's current conversation state with optional data payload."""
    _user_states[user_id] = {"state": state, "data": data or {}}


def get_state(user_id: int) -> dict:
    """Get the current state dict for a user, or idle if not set."""
    return _user_states.get(user_id, {"state": STATE_IDLE, "data": {}})


def clear_state(user_id: int):
    """Clear / reset the state for a user back to idle."""
    _user_states.pop(user_id, None)


def get_state_name(user_id: int) -> str:
    return get_state(user_id)["state"]


def get_state_data(user_id: int) -> dict:
    return get_state(user_id)["data"]
