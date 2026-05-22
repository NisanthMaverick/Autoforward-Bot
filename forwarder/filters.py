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


def passes_filters(message, filters) -> bool:
    """
    Returns True if a message should be forwarded according to the mapping's filters.
    """
    if not filters:
        return True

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
