from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

# ─── HELPERS ──────────────────────────────────────────────────────────────────

def _back(cb): 
    return [InlineKeyboardButton("🔙 Back", callback_data=cb)]

def _check(val): 
    return "✅" if val else "❌"

# ─── MAIN MENU ────────────────────────────────────────────────────────────────

def main_menu(is_admin: bool = False):
    buttons = [
        [InlineKeyboardButton("📥 Source Channels",       callback_data="manage_sources"),
         InlineKeyboardButton("📤 Destination Channels",  callback_data="manage_destinations")],
        [InlineKeyboardButton("🤖 Bots / Userbots",       callback_data="manage_accounts"),
         InlineKeyboardButton("🔄 Map Source & Destination", callback_data="manage_mappings")]
    ]
    if is_admin:
        buttons.append([
            InlineKeyboardButton("🛠️ Admin Controls", callback_data="admin_controls")
        ])
    buttons.append([InlineKeyboardButton("🔙 Back to Welcome Menu", callback_data="welcome_menu")])
    return InlineKeyboardMarkup(buttons)

def welcome_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⚙️ Settings Menu", callback_data="main_menu")]
    ])

def admin_controls_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Status", callback_data="bot_status"),
         InlineKeyboardButton("👥 Admin Access", callback_data="admin_access")],
        [InlineKeyboardButton("📈 Forward Dashboard", callback_data="forward_dashboard"),
         InlineKeyboardButton("📋 Log Channel", callback_data="admin_log_channel")],
        [InlineKeyboardButton("📢 Broadcast", callback_data="broadcast_message")],
        _back("main_menu")
    ])


def log_channel_menu(has_log: bool):
    buttons = [
        [InlineKeyboardButton("➕ Set / Change Log Channel", callback_data="admin_set_log_channel")]
    ]
    if has_log:
        buttons.append([InlineKeyboardButton("🗑️ Remove Log Channel", callback_data="admin_clear_log_channel")])
    buttons.append(_back("admin_controls"))
    return InlineKeyboardMarkup(buttons)

def admin_access_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Authorize User ID", callback_data="admin_add_auth"),
         InlineKeyboardButton("➖ Revoke User ID",    callback_data="admin_revoke_auth")],
        _back("admin_controls")
    ])

def contact_admin_keyboard():
    import config
    url = f"https://t.me/{config.ADMIN_USERNAME}"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 Contact Admin", url=url)]
    ])

def status_keyboard():
    return InlineKeyboardMarkup([
        _back("admin_controls")
    ])


def forward_dashboard_menu(sources):
    buttons = []
    for s in sources:
        label = s.title or str(s.chat_id)
        warn = "" if s.last_processed_link else " ⚠️"
        count = s.processed_count or 0
        buttons.append([
            InlineKeyboardButton(
                f"📡 {label} ({count} processed){warn}",
                callback_data=f"fwd_dash_src_{s.id}"
            )
        ])
    buttons.append([InlineKeyboardButton("🔄 Refresh", callback_data="forward_dashboard")])
    buttons.append(_back("admin_controls"))
    return InlineKeyboardMarkup(buttons)


def forward_dashboard_detail_menu(source_id: int):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔗 Set / Update Last Source Link", callback_data=f"fwd_set_src_link_{source_id}")],
        [InlineKeyboardButton("▶️ Forward Old / Missed Files", callback_data=f"fwd_catchup_src_{source_id}")],
        [InlineKeyboardButton("🔄 Refresh", callback_data=f"fwd_dash_src_{source_id}")],
        _back("forward_dashboard")
    ])


def forward_live_sync_menu(source_id: int):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⏸️ Pause Sync", callback_data=f"fwd_pause_src_{source_id}")]
    ])


def forward_paused_sync_menu(source_id: int):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("▶️ Resume Sync", callback_data=f"fwd_catchup_src_{source_id}")],
        _back(f"fwd_dash_src_{source_id}")
    ])


def forward_mismatch_menu(source_id: int):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔗 Update Last Source Link", callback_data=f"fwd_set_src_link_{source_id}")],
        [InlineKeyboardButton("▶️ Force Sync Anyway", callback_data=f"fwd_force_catchup_src_{source_id}")],
        _back(f"fwd_dash_src_{source_id}")
    ])


# ─── SOURCES ──────────────────────────────────────────────────────────────────

def manage_sources_menu(sources):
    buttons = []
    for s in sources:
        label = s.title or str(s.chat_id)
        buttons.append([InlineKeyboardButton(f"📡 {label}", callback_data=f"view_src_{s.id}")])
    buttons.append([InlineKeyboardButton("➕ Add Source Channel", callback_data="add_source")])
    buttons.append(_back("main_menu"))
    return InlineKeyboardMarkup(buttons)

def source_item_menu(source_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🗑️ Remove This Source", callback_data=f"confirm_del_src_{source_id}")],
        _back("manage_sources"),
    ])

def confirm_delete_menu(confirm_cb, back_cb):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Yes, Delete", callback_data=confirm_cb),
         InlineKeyboardButton("❌ Cancel",      callback_data=back_cb)],
    ])

# ─── DESTINATIONS ─────────────────────────────────────────────────────────────

def manage_destinations_menu(dests):
    buttons = []
    for d in dests:
        label = d.title or str(d.chat_id)
        buttons.append([InlineKeyboardButton(f"📬 {label}", callback_data=f"view_dst_{d.id}")])
    buttons.append([InlineKeyboardButton("➕ Add Destination Channel", callback_data="add_destination")])
    buttons.append(_back("main_menu"))
    return InlineKeyboardMarkup(buttons)

def dest_item_menu(dest_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🗑️ Remove This Destination", callback_data=f"confirm_del_dst_{dest_id}")],
        _back("manage_destinations"),
    ])

# ─── ACCOUNTS ─────────────────────────────────────────────────────────────────

def manage_accounts_menu(accounts):
    buttons = []
    for a in accounts:
        kind = "🤖" if a.is_bot else "👤"
        display_name = a.name.lstrip('@') if a.is_bot else a.name
        buttons.append([InlineKeyboardButton(f"{kind} {display_name}", callback_data=f"view_acc_{a.id}")])
    buttons.append([InlineKeyboardButton("➕ Add Bot Token",        callback_data="add_account_bot")])
    buttons.append([InlineKeyboardButton("➕ Add Userbot Session",  callback_data="add_account_user")])
    buttons.append(_back("main_menu"))
    return InlineKeyboardMarkup(buttons)

def account_item_menu(account_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🧪 Test Connection", callback_data=f"test_acc_{account_id}")],
        [InlineKeyboardButton("🗑️ Remove This Account", callback_data=f"confirm_del_acc_{account_id}")],
        _back("manage_accounts"),
    ])

# ─── MAPPINGS LIST ────────────────────────────────────────────────────────────

def route_config_type_menu():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎬 Normal Config", callback_data="normal_config_menu"),
            InlineKeyboardButton("📺 Webseries Config", callback_data="webseries_config_menu"),
        ],
        _back("main_menu"),
    ])

def webseries_mappings_menu(mappings):
    buttons = []
    for m in mappings:
        status = "🟢" if m.is_active else "🔴"
        buttons.append([InlineKeyboardButton(f"{status} {m.name}", callback_data=f"edit_map_{m.id}")])
    buttons.append([InlineKeyboardButton("➕ Create New Webseries Route", callback_data="create_ws_mapping")])
    buttons.append(_back("manage_mappings"))
    return InlineKeyboardMarkup(buttons)

def manage_mappings_menu(mappings):
    buttons = []
    for m in mappings:
        status = "🟢" if m.is_active else "🔴"
        buttons.append([InlineKeyboardButton(f"{status} {m.name}", callback_data=f"edit_map_{m.id}")])
    buttons.append([InlineKeyboardButton("➕ Create New Route Config", callback_data="create_mapping")])
    buttons.append(_back("manage_mappings"))
    return InlineKeyboardMarkup(buttons)

# ─── MAPPING DETAIL ───────────────────────────────────────────────────────────

def edit_mapping_menu(mapping):
    src_count  = len(mapping.source_links)
    dst_count  = len(mapping.destination_links)
    is_ws = getattr(mapping, "route_type", "normal") == "webseries"
    back_target = "webseries_config_menu" if is_ws else "normal_config_menu"

    rows = [
        [
            InlineKeyboardButton(f"📥 Dests ({dst_count})", callback_data=f"map_dst_{mapping.id}"),
            InlineKeyboardButton(f"📤 Sources ({src_count})", callback_data=f"map_src_{mapping.id}")
        ],
        [
            InlineKeyboardButton("⚙️ Settings", callback_data=f"map_settings_{mapping.id}")
        ],
        [
            InlineKeyboardButton("🧪 Test Connection", callback_data=f"test_map_{mapping.id}"),
            InlineKeyboardButton("🗑️ Delete", callback_data=f"delete_map_{mapping.id}")
        ],
        [
            InlineKeyboardButton("🟢 Forwarding: ON", callback_data=f"stop_live_{mapping.id}")
            if mapping.is_active else
            InlineKeyboardButton("🔴 Forwarding: OFF", callback_data=f"start_live_{mapping.id}")
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data=back_target)
        ]
    ]
    return InlineKeyboardMarkup(rows)


def mapping_settings_menu(mapping):
    is_ws = getattr(mapping, "route_type", "normal") == "webseries"
    fwd_tag_on = getattr(mapping.filters, "forward_tag", True) if mapping.filters else True

    rows = [
        [
            InlineKeyboardButton("🤖 Configure Bot", callback_data=f"map_acc_{mapping.id}"),
            InlineKeyboardButton(f"⏱️ Delay: {mapping.delay}s", callback_data=f"map_delay_{mapping.id}")
        ],
        [
            InlineKeyboardButton("✍️ Caption Settings", callback_data=f"caption_settings_{mapping.id}"),
            InlineKeyboardButton(f"🏷️ Forward Tag {_check(fwd_tag_on)}", callback_data=f"ws_toggle_tag_{mapping.id}")
        ],
    ]

    if is_ws:
        s_name = mapping.series_name or "Not Set"
        s_year = mapping.series_year or "Auto"
        last_s = getattr(mapping, "last_season", 0) or 0
        last_e = getattr(mapping, "last_episode", 0) or 0
        ep_label = f"S{last_s:02d}E{last_e:02d}" if last_e > 0 else "None (0)"
        sticker_label = "Set ✅" if mapping.end_emoji else "None"
        batch_sz = getattr(mapping, "batch_size", 4) or 4
        from database.crud import get_mapping_header_styles
        h_styles = get_mapping_header_styles(mapping)
        style_names = {k: lbl.split(" ", 1)[1] for k, lbl in SUPPORTED_HEADER_STYLES}
        if not h_styles:
            style_label = "Plain"
        elif len(h_styles) <= 2:
            style_label = " + ".join(style_names.get(s, s) for s in h_styles)
        else:
            style_label = f"{len(h_styles)} styles"
        q_list = getattr(mapping, "allowed_qualities", None) or []
        q_label = ", ".join(q_list) if q_list else "All"
        wait_hrs = getattr(mapping, "quality_wait_hours", 2)
        wait_label = f"{wait_hrs}h" if wait_hrs > 0 else "Off"
        notify_on = getattr(mapping, "wait_notify_enabled", True)
        notify_mins = getattr(mapping, "wait_notify_interval_mins", 60) or 60
        n_int_label = f"{notify_mins // 60}h" if notify_mins % 60 == 0 else f"{notify_mins}m"
        notify_label = f"ON ({n_int_label})" if notify_on else "OFF"
        rows.extend([
            [
                InlineKeyboardButton(f"🎬 Series: {s_name}", callback_data=f"ws_set_name_{mapping.id}"),
                InlineKeyboardButton(f"📅 Year: {s_year}", callback_data=f"ws_set_year_{mapping.id}"),
            ],
            [
                InlineKeyboardButton(f"🔢 Last Ep: {ep_label}", callback_data=f"ws_set_ep_{mapping.id}"),
                InlineKeyboardButton(f"📦 Weekly Eps: {batch_sz}", callback_data=f"ws_set_batch_{mapping.id}"),
            ],
            [
                InlineKeyboardButton(f"🎞️ Qualities: {q_label}", callback_data=f"ws_qualities_{mapping.id}"),
                InlineKeyboardButton(f"📝 Header Format", callback_data=f"ws_set_header_{mapping.id}"),
            ],
            [
                InlineKeyboardButton(f"⏳ Quality Wait: {wait_label}", callback_data=f"ws_wait_menu_{mapping.id}"),
                InlineKeyboardButton(f"🔔 Notify: {notify_label}", callback_data=f"ws_wait_ntoggle_m_{mapping.id}"),
            ],
            [
                InlineKeyboardButton(f"🎨 Header Style: {style_label}", callback_data=f"ws_header_styles_{mapping.id}"),
                InlineKeyboardButton(f"🎭 End Sticker: {sticker_label}", callback_data=f"ws_set_emoji_{mapping.id}"),
            ],
        ])

    rows.append(_back(f"edit_map_{mapping.id}"))
    return InlineKeyboardMarkup(rows)

# ─── SOURCE MULTI-SELECT ──────────────────────────────────────────────────────

SUPPORTED_WEBSERIES_QUALITIES = ["360p", "480p", "720p", "1080p", "4K"]

SUPPORTED_HEADER_STYLES = [
    ("bold", "🅱️ Bold"),
    ("italic", "ℹ️ Italic"),
    ("underline", "🇺 Underline"),
    ("strike", "〰️ Strikethrough"),
    ("code", "💻 Monospace"),
    ("spoiler", "🫣 Spoiler"),
    ("blockquote", "💬 Quote"),
    ("blockquote_expandable", "📜 Expandable Quote"),
]


def ws_header_styles_menu(mapping_id: int, selected_styles: list):
    selected = list(selected_styles or [])
    buttons = []
    row = []
    for key, label in SUPPORTED_HEADER_STYLES:
        checked = "✅" if key in selected else "⬜"
        row.append(InlineKeyboardButton(f"{checked} {label}", callback_data=f"ws_hs_toggle_{key}_{mapping_id}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    if selected:
        buttons.append([InlineKeyboardButton("🗑️ Clear All (Plain Text)", callback_data=f"ws_hs_clear_{mapping_id}")])
    buttons.append(_back(f"map_settings_{mapping_id}"))
    return InlineKeyboardMarkup(buttons)


def ws_qualities_menu(mapping_id: int, allowed_qualities: list):
    selected = list(allowed_qualities or [])
    buttons = []
    row = []
    for q in SUPPORTED_WEBSERIES_QUALITIES:
        checked = "✅" if q in selected else "⬜"
        row.append(InlineKeyboardButton(f"{checked} {q}", callback_data=f"ws_q_toggle_{q}_{mapping_id}"))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    if selected:
        buttons.append([InlineKeyboardButton("🗑️ Allow All Qualities", callback_data=f"ws_q_clear_{mapping_id}")])
    buttons.append([InlineKeyboardButton("⏳ Quality Wait & Notify Settings", callback_data=f"ws_wait_menu_{mapping_id}")])
    buttons.append(_back(f"map_settings_{mapping_id}"))
    return InlineKeyboardMarkup(buttons)


def ws_wait_menu(mapping, has_buffer: bool = False):
    wait_hrs = getattr(mapping, "quality_wait_hours", 2)
    notify_on = getattr(mapping, "wait_notify_enabled", True)
    notify_mins = getattr(mapping, "wait_notify_interval_mins", 60) or 60
    mid = mapping.id

    def _wbtn(label, hrs):
        mark = "✅ " if wait_hrs == hrs else ""
        return InlineKeyboardButton(f"{mark}{label}", callback_data=f"ws_wait_set_{hrs}_{mid}")

    def _nbtn(label, mins):
        mark = "✅ " if notify_mins == mins else ""
        return InlineKeyboardButton(f"{mark}{label}", callback_data=f"ws_wait_nint_{mins}_{mid}")

    buttons = [
        [
            _wbtn("Off (15s)", 0),
            _wbtn("1h", 1),
            _wbtn("2h (Default)", 2),
        ],
        [
            _wbtn("6h", 6),
            _wbtn("12h", 12),
            _wbtn("24h", 24),
        ],
        [
            InlineKeyboardButton("✏️ Custom Wait Hours", callback_data=f"ws_wait_custom_{mid}"),
        ],
        [
            InlineKeyboardButton(
                f"🔔 Admin Notifications: {'✅ ON' if notify_on else '❌ OFF'}",
                callback_data=f"ws_wait_ntoggle_{mid}",
            ),
        ],
        [
            _nbtn("30m", 30),
            _nbtn("1h (Default)", 60),
            _nbtn("2h", 120),
            _nbtn("4h", 240),
        ],
        [
            InlineKeyboardButton("✏️ Custom Notify Interval (mins)", callback_data=f"ws_wait_ncustom_{mid}"),
        ],
    ]
    if has_buffer:
        buttons.append([
            InlineKeyboardButton("📤 Upload Buffered Now", callback_data=f"ws_wait_upload_{mid}"),
            InlineKeyboardButton("🗑️ Dismiss Buffer", callback_data=f"ws_wait_dismiss_{mid}"),
        ])
    buttons.append(_back(f"map_settings_{mid}"))
    return InlineKeyboardMarkup(buttons)


def select_sources_menu(all_sources, selected_ids: list, mapping_id: int):
    """Show all sources with checkmarks for currently selected ones."""
    buttons = []
    for s in all_sources:
        label    = s.title or str(s.chat_id)
        checked  = "✅" if s.id in selected_ids else "⬜"
        buttons.append([InlineKeyboardButton(
            f"{checked} {label}", callback_data=f"toggle_msrc_{s.id}_{mapping_id}"
        )])
    buttons.append([InlineKeyboardButton("💾 Save Sources", callback_data=f"done_msrc_{mapping_id}")])
    buttons.append(_back(f"edit_map_{mapping_id}"))
    return InlineKeyboardMarkup(buttons)

# ─── DESTINATION MULTI-SELECT ─────────────────────────────────────────────────

def select_dests_menu(all_dests, selected_ids: list, mapping_id: int):
    """Show all destinations with checkmarks for currently selected ones."""
    buttons = []
    for d in all_dests:
        label   = d.title or str(d.chat_id)
        checked = "✅" if d.id in selected_ids else "⬜"
        buttons.append([InlineKeyboardButton(
            f"{checked} {label}", callback_data=f"toggle_mdst_{d.id}_{mapping_id}"
        )])
    buttons.append([InlineKeyboardButton("💾 Save Destinations", callback_data=f"done_mdst_{mapping_id}")])
    buttons.append(_back(f"edit_map_{mapping_id}"))
    return InlineKeyboardMarkup(buttons)

# ─── ACCOUNT PICKER ───────────────────────────────────────────────────────────

def select_account_menu(accounts, mapping_id: int, current_account_id=None):
    buttons = []
    for a in accounts:
        kind    = "🤖" if a.is_bot else "👤"
        checked = "✅ " if a.id == current_account_id else ""
        display_name = a.name.lstrip('@') if a.is_bot else a.name
        buttons.append([InlineKeyboardButton(
            f"{checked}{kind} {display_name}", callback_data=f"set_macc_{a.id}_{mapping_id}"
        )])
    if not accounts:
        buttons.append([InlineKeyboardButton("⚠️ No bots added yet", callback_data="manage_accounts")])
    buttons.append(_back(f"map_settings_{mapping_id}"))
    return InlineKeyboardMarkup(buttons)

# ─── FILTERS MENU ─────────────────────────────────────────────────────────────

def filters_menu(mapping_id: int, f):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"📸 Photos {_check(f.allow_photos)}",   callback_data=f"f_toggle_photo_{mapping_id}"),
            InlineKeyboardButton(f"🎥 Videos {_check(f.allow_videos)}",   callback_data=f"f_toggle_video_{mapping_id}"),
        ],
        [
            InlineKeyboardButton(f"📄 Docs {_check(f.allow_documents)}",  callback_data=f"f_toggle_doc_{mapping_id}"),
            InlineKeyboardButton(f"🎵 Audio {_check(f.allow_audio)}",     callback_data=f"f_toggle_audio_{mapping_id}"),
        ],
        [
            InlineKeyboardButton(f"🎤 Voice {_check(f.allow_voice)}",     callback_data=f"f_toggle_voice_{mapping_id}"),
            InlineKeyboardButton(f"🔗 Links {_check(f.allow_links)}",     callback_data=f"f_toggle_link_{mapping_id}"),
        ],
        [
            InlineKeyboardButton(f"📝 Text {_check(f.allow_text)}",       callback_data=f"f_toggle_text_{mapping_id}"),
            InlineKeyboardButton(f"🎭 Stickers {_check(f.allow_stickers)}", callback_data=f"f_toggle_sticker_{mapping_id}"),
        ],
        [
            InlineKeyboardButton(f"🏷️ Forward Tag {_check(getattr(f, 'forward_tag', True))}", callback_data=f"f_toggle_tag_{mapping_id}"),
        ],
        [
            InlineKeyboardButton("📂 File Type Filter",    callback_data=f"f_doctypes_{mapping_id}")
        ],
        [
            InlineKeyboardButton("✅ Whitelist Words",      callback_data=f"f_white_{mapping_id}"),
            InlineKeyboardButton("⛔ Blacklist Words",      callback_data=f"f_black_{mapping_id}")
        ],
        _back(f"edit_map_{mapping_id}"),
    ])

# ─── DOC TYPES MENU ───────────────────────────────────────────────────────────

SUPPORTED_EXTENSIONS = [
    ".pdf", ".mkv", ".mp4", ".avi", ".mov",
    ".zip", ".rar", ".7z", ".tar",
    ".epub", ".apk", ".exe", ".iso",
    ".mp3", ".flac", ".wav",
    ".docx", ".xlsx", ".pptx",
    ".jpg", ".png", ".gif",
]

def doc_types_menu(mapping_id: int, f):
    """Show toggleable list of common file extensions."""
    selected = list(f.doc_types or [])
    hint = "✅ = only allow this type | empty = allow all"
    buttons = []
    row = []
    for ext in SUPPORTED_EXTENSIONS:
        checked = "✅" if ext in selected else "⬜"
        row.append(InlineKeyboardButton(
            f"{checked}{ext}", callback_data=f"f_dt_{ext.lstrip('.')}_{mapping_id}"
        ))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    
    if selected:
        buttons.append([InlineKeyboardButton("🗑️ Clear All (Allow All Types)", callback_data=f"f_dt_clear_{mapping_id}")])
    buttons.append(_back(f"map_filters_{mapping_id}"))
    return InlineKeyboardMarkup(buttons)

# ─── WORD LIST MENUS ──────────────────────────────────────────────────────────

def word_list_menu(mapping_id: int, list_type: str, words: list):
    """list_type is 'white' or 'black'
    
    Shows each word as a delete button (two per row).
    The message text above this keyboard shows the copyable monospace list.
    """
    label = "Whitelist" if list_type == "white" else "Blacklist"

    buttons = []
    # Two delete buttons per row
    row = []
    for i, word in enumerate(words):
        row.append(InlineKeyboardButton(
            f"❌ {word}", callback_data=f"f_delword_{list_type}_{i}_{mapping_id}"
        ))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([InlineKeyboardButton(
        f"➕ Add {label} Word(s)", callback_data=f"f_word_add_{list_type}_{mapping_id}"
    )])
    if words:
        buttons.append([InlineKeyboardButton(
            f"🗑️ Clear All {label} Words", callback_data=f"f_word_clear_{list_type}_{mapping_id}"
        )])
    buttons.append(_back(f"map_filters_{mapping_id}"))
    return InlineKeyboardMarkup(buttons)

# ─── DELAY MENU ───────────────────────────────────────────────────────────────

def delay_menu(mapping_id: int, current_delay: int):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"{'✅ ' if current_delay==0 else ''}0s (Instant)", callback_data=f"set_delay_0_{mapping_id}"),
            InlineKeyboardButton(f"{'✅ ' if current_delay==5 else ''}5s", callback_data=f"set_delay_5_{mapping_id}")
        ],
        [
            InlineKeyboardButton(f"{'✅ ' if current_delay==10 else ''}10s", callback_data=f"set_delay_10_{mapping_id}"),
            InlineKeyboardButton(f"{'✅ ' if current_delay==15 else ''}15s", callback_data=f"set_delay_15_{mapping_id}")
        ],
        [
            InlineKeyboardButton(f"{'✅ ' if current_delay==30 else ''}30s", callback_data=f"set_delay_30_{mapping_id}"),
            InlineKeyboardButton(f"{'✅ ' if current_delay==60 else ''}60s", callback_data=f"set_delay_60_{mapping_id}")
        ],
        _back(f"map_settings_{mapping_id}")
    ])


# ─── CAPTION SETTINGS MENU ───────────────────────────────────────────────────

def caption_settings_menu(mapping_id: int, f):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"🚫 Strip Mentions {_check(getattr(f, 'remove_mentions', False))}", callback_data=f"f_toggle_mentions_cs_{mapping_id}")
        ],
        [
            InlineKeyboardButton("📝 Custom Caption", callback_data=f"cs_custom_caption_{mapping_id}"),
            InlineKeyboardButton("✂️ Remove Words", callback_data=f"cs_remove_words_{mapping_id}")
        ],
        _back(f"map_settings_{mapping_id}")
    ])


# ─── REMOVE WORDS MENU ────────────────────────────────────────────────────────

def remove_words_menu(mapping_id: int, words: list):
    buttons = []
    row = []
    for i, word in enumerate(words):
        row.append(InlineKeyboardButton(
            f"❌ {word}", callback_data=f"cs_delword_{i}_{mapping_id}"
        ))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([InlineKeyboardButton(
        "➕ Add Word(s) to Remove", callback_data=f"cs_word_add_{mapping_id}"
    )])
    if words:
        buttons.append([InlineKeyboardButton(
            "🗑️ Clear All Remove Words", callback_data=f"cs_word_clear_{mapping_id}"
        )])
    buttons.append(_back(f"caption_settings_{mapping_id}"))
    return InlineKeyboardMarkup(buttons)
