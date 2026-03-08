"""
Lightweight i18n — dict-based translation with JSON locale files.

Usage:
    from i18n import init, t
    init("zh")           # Call once at startup
    t("tui.header.title") # => "信号融合"
    t("tui.status.refresh", count=5) # => "刷新 #5"
"""
import json
import os
import logging

logger = logging.getLogger(__name__)

_strings: dict[str, str] = {}
_fallback: dict[str, str] = {}
_current_lang: str = "en"

_LOCALE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")


def init(language: str = "en") -> None:
    """Load translation strings for the given language."""
    global _strings, _fallback, _current_lang
    _current_lang = language

    # Always load English as fallback
    en_path = os.path.join(_LOCALE_DIR, "en.json")
    with open(en_path, "r", encoding="utf-8") as f:
        _fallback = json.load(f)

    if language == "en":
        _strings = _fallback
    else:
        lang_path = os.path.join(_LOCALE_DIR, f"{language}.json")
        if os.path.exists(lang_path):
            with open(lang_path, "r", encoding="utf-8") as f:
                _strings = json.load(f)
        else:
            logger.warning(f"Locale file not found: {lang_path}, falling back to English")
            _strings = _fallback


def t(key: str, **kwargs) -> str:
    """
    Translate a key. Falls back to English if key is missing in target language.
    Supports {placeholder} substitution via kwargs.
    """
    value = _strings.get(key) or _fallback.get(key) or key
    if kwargs:
        try:
            value = value.format(**kwargs)
        except (KeyError, IndexError):
            pass
    return value


def get_language() -> str:
    """Return the current language code."""
    return _current_lang
