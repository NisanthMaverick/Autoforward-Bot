import re


# Common document extensions for filtering
_DOC_EXTS = {
    "photo": None,   # handled separately via message.photo
    "video": None,   # handled separately via message.video
}


def _get_document_extension(message) -> str | None:
    """Extract the file extension from a document message, if any."""
    doc = getattr(message, "document", None)
    if doc and doc.file_name:
        _, ext = _split_ext(doc.file_name)
        return ext.lower() if ext else None
    return None


def _split_ext(filename: str):
    """Split filename into (name, .ext). Returns ('', '') if no extension."""
    dot = filename.rfind(".")
    if dot == -1:
        return filename, ""
    return filename[:dot], filename[dot:]


def is_series_message(message) -> bool:
    """
    Detect if a message represents a TV series/episode based on naming patterns.
    Checks message text, caption, and file names (document, video, animation).
    """
    texts = []
    if getattr(message, "text", None):
        texts.append(message.text)
    if getattr(message, "caption", None):
        texts.append(message.caption)

    for attr in ["document", "video", "animation"]:
        obj = getattr(message, attr, None)
        if obj and getattr(obj, "file_name", None):
            texts.append(obj.file_name)

    full_text = " ".join(texts)

    # Regex matching: S01E01, S1.E1, S01 Ep01, Ep01, Season 1, S01 (using lookarounds instead of \b to handle underscores/dots in filenames)
    series_regex = re.compile(
        r"("
        r"(?<![a-zA-Z0-9])[sS]\d{1,2}\.?[ \t]*[eE]\d{1,4}(?![a-zA-Z0-9])|"
        r"(?<![a-zA-Z0-9])[sS]\d{1,2}\.?[ \t]*(?:[eE][pP]|[eE]pisode)\.?[ \t]*\d{1,4}(?![a-zA-Z0-9])|"
        r"(?<![a-zA-Z0-9])(?:[eE][pP]|[eE]pisode)\.?[ \t]*\d{1,4}(?![a-zA-Z0-9])|"
        r"(?<![a-zA-Z0-9])[sS]eason\.?[ \t]*\d{1,2}(?![a-zA-Z0-9])|"
        r"(?<![a-zA-Z0-9])[sS]\d{2,4}(?![a-zA-Z0-9])"
        r")",
        re.IGNORECASE
    )
    return bool(series_regex.search(full_text))


def passes_filters(message, filters) -> bool:
    """
    Returns True if a message should be forwarded according to the mapping's filters.
    """
    if not filters:
        return True

    # ── Series block check ───────────────────────────────────────────────────
    if getattr(filters, "block_series", False):
        if is_series_message(message):
            return False

    # ── Media type checks ─────────────────────────────────────────────────────
    if getattr(message, "photo", None) and not filters.allow_photos:
        return False
    if getattr(message, "video", None) and not filters.allow_videos:
        return False
    if getattr(message, "audio", None) and not filters.allow_audio:
        return False
    if getattr(message, "voice", None) and not filters.allow_voice:
        return False
    if getattr(message, "sticker", None) and not filters.allow_stickers:
        return False

    if getattr(message, "document", None) and not filters.allow_documents:
        return False

    # ── Document extension whitelist ──────────────────────────────────────────
    # If doc_types is non-empty, the document's extension MUST be in the list
    if getattr(message, "document", None):
        doc_types = list(filters.doc_types or [])
        if doc_types:
            ext = _get_document_extension(message)
            if ext not in doc_types:
                return False

    # ── Text-only messages ────────────────────────────────────────────────────
    is_pure_text = (
        not getattr(message, "photo", None) and
        not getattr(message, "video", None) and
        not getattr(message, "audio", None) and
        not getattr(message, "voice", None) and
        not getattr(message, "document", None) and
        not getattr(message, "sticker", None) and
        not getattr(message, "animation", None)
    )
    if is_pure_text and not filters.allow_text:
        return False

    # ── Extract text content ──────────────────────────────────────────────────
    text = (message.text or message.caption or "").strip()

    # ── Link/URL check ────────────────────────────────────────────────────────
    if not filters.allow_links:
        if re.search(r"(https?://[^\s]+|t\.me/[^\s]+)", text, re.IGNORECASE):
            return False

    # ── Blacklist words ───────────────────────────────────────────────────────
    # If ANY blacklist word is found → drop message
    blacklist = list(filters.blacklist_words or [])
    for word in blacklist:
        if re.search(r"\b" + re.escape(word) + r"\b", text, re.IGNORECASE):
            return False

    # ── Whitelist words ───────────────────────────────────────────────────────
    # If whitelist is non-empty, AT LEAST ONE word must be present
    whitelist = list(filters.whitelist_words or [])
    if whitelist:
        found = any(
            re.search(r"\b" + re.escape(w) + r"\b", text, re.IGNORECASE)
            for w in whitelist
        )
        if not found:
            return False

    return True
