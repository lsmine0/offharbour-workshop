"""Runtime interface languages and the on-disk language preference.

The application keeps the Chinese source strings as translation keys.  Only the
startup shell (home page, workbench bar, window titles and the first-run
language dialog) is routed through this module for now; further dialogs can
call ``trs`` without changing the storage format.

The chosen language is written to a small per-user JSON file.  Tests and
diagnostics can redirect it with ``WOT_WORKSHOP_CONFIG_DIR``.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

# code, native name, English name.  Codes use full locale names so they match
# the locales/<code>.json file names (en_US, ru_RU, ...).
LANGUAGES = (
    ('zh_CN', '简体中文', 'Chinese (Simplified)'),
    ('en_US', 'English', 'English'),
    ('ru_RU', 'Русский', 'Russian'),
    ('fr_FR', 'Français', 'French'),
    ('de_DE', 'Deutsch', 'German'),
    ('sv_SE', 'Svenska', 'Swedish'),
)
DEFAULT_LANGUAGE = 'en_US'

# Accept previously saved short codes and map them to the full locale names.
_SHORT_CODE = {'en': 'en_US', 'ru': 'ru_RU', 'fr': 'fr_FR', 'de': 'de_DE', 'sv': 'sv_SE'}


def _normalize_code(code):
    return _SHORT_CODE.get(code, code)
LANGUAGE_CODES = tuple(code for code, _, _ in LANGUAGES)

_current = DEFAULT_LANGUAGE

# Chinese source text -> (English, Russian, French)
# The former _TRANSLATIONS dict (2697 entries) now lives in locales/*.json;
# trs()/text_for() read from those files.  See the key->word section below.



def language_codes():
    return LANGUAGE_CODES


def native_name(code):
    for candidate, native, _english in LANGUAGES:
        if candidate == code:
            return native
    return code


def english_name(code):
    for candidate, _native, english in LANGUAGES:
        if candidate == code:
            return english
    return code


def get_language():
    return _current


def set_language(code):
    """Set the in-process language, used by the app and by tests."""
    global _current
    code = _normalize_code(code)
    if code not in LANGUAGE_CODES:
        raise ValueError('unsupported language: %r' % (code,))
    _current = code
    return _current


def text_for(code, text):
    """Translate for an explicit language code.

    Looks ``text`` up as a key in the locale JSON for ``code``, falling back to
    English and then to ``text`` itself.  The whole former ``_TRANSLATIONS``
    dict now lives in those JSON files, keyed by generic English keys.
    """
    code = _normalize_code(code)
    if code not in LANGUAGE_CODES:
        return text
    word = _load_locale(code).get(text)
    if word is None:
        word = _load_locale(DEFAULT_LANGUAGE).get(text)
    return text if word is None else word


def trs(text):
    """Backward-compatible wrapper: translate for the active language."""
    return text_for(_current, text)


# ---------------------------------------------------------------------------
# Key -> word locale files (locales/<lang>.json).  New code should use static
# keys such as ``BUTTON_CONFIRM`` and call ``tr('BUTTON_CONFIRM')``; the active
# language's JSON supplies the word, falling back to English and then to the
# key itself.  This lets more languages be added by dropping in a new JSON file.
# ---------------------------------------------------------------------------

_LOCALE_DIR = Path(__file__).resolve().parent / 'locales'
_locale_cache = {}


def _load_locale(code):
    if code in _locale_cache:
        return _locale_cache[code]
    data = {}
    try:
        raw = json.loads((_LOCALE_DIR / (code + '.json')).read_text(encoding='utf-8'))
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        pass
    _locale_cache[code] = data
    return data


def tr(key, *args):
    """Return the word for a static key in the active language.

    Falls back to English, then to the key itself.  ``args`` are applied with
    ``str.format`` when present (e.g. ``tr('MSG_PROGRESS', 42)``).
    """
    word = _load_locale(_current).get(key)
    if word is None:
        word = _load_locale(DEFAULT_LANGUAGE).get(key)
    if word is None:
        word = key
    if args:
        try:
            word = word.format(*args)
        except (IndexError, KeyError):
            pass
    return word


_active_preferences_path = None


def config_candidates():
    """Writable settings locations, most preferred first.

    ``WOT_WORKSHOP_CONFIG_DIR`` is an explicit override used by tests and
    diagnostics and is honoured exclusively.  Otherwise the per-user config
    directory is tried first, followed by fallbacks so a read-only profile or
    a sandboxed launch cannot stop the application from starting.
    """
    override = os.environ.get('WOT_WORKSHOP_CONFIG_DIR')
    if override:
        return [Path(override) / 'settings.json']
    paths = []
    if os.name == 'nt':
        for variable in ('LOCALAPPDATA', 'APPDATA'):
            base = os.environ.get(variable)
            if base:
                paths.append(Path(base) / 'WoTWorkshop' / 'settings.json')
        paths.append(Path.home() / '.wotworkshop' / 'settings.json')
        if getattr(sys, 'frozen', False):
            paths.append(Path(sys.executable).resolve().parent / 'WoTWorkshop_settings' / 'settings.json')
        else:
            paths.append(Path(__file__).resolve().parent.parent / 'WoTWorkshop_settings' / 'settings.json')
    else:
        paths.append(Path(os.environ.get('XDG_CONFIG_HOME') or (Path.home() / '.config')) / 'WoTWorkshop' / 'settings.json')
        paths.append(Path.home() / '.wotworkshop' / 'settings.json')
    paths.append(Path(tempfile.gettempdir()) / 'WoTWorkshop' / 'settings.json')
    unique = []
    seen = set()
    for path in paths:
        key = str(path).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def config_dir():
    override = os.environ.get('WOT_WORKSHOP_CONFIG_DIR')
    if override:
        return Path(override)
    return config_candidates()[0].parent


def preferences_path():
    return _active_preferences_path or config_candidates()[0]


def load_preferences():
    global _active_preferences_path
    candidates = config_candidates()
    if _active_preferences_path not in candidates:
        _active_preferences_path = None
    for path in candidates:
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(value, dict):
            _active_preferences_path = path
            return value
    return {}


def save_preferences(values):
    global _active_preferences_path
    text = json.dumps(values, ensure_ascii=False, indent=2) + '\n'
    candidates = config_candidates()
    if _active_preferences_path in candidates:
        candidates = [_active_preferences_path] + [path for path in candidates if path != _active_preferences_path]
    last_error = None
    for path in candidates:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            _active_preferences_path = path
            return path
        except OSError as exc:
            last_error = exc
    raise last_error or OSError('no writable settings location')


def saved_language():
    value = _normalize_code(load_preferences().get('language'))
    return value if value in LANGUAGE_CODES else None


def is_first_run():
    return saved_language() is None


def save_language(code):
    if code not in LANGUAGE_CODES:
        raise ValueError('unsupported language: %r' % (code,))
    values = load_preferences()
    values['language'] = code
    return save_preferences(values)


def initialize_language(parent=None):
    """Apply the saved language, or ask once on the very first launch.

    The dialog is shown only from the normal application entry point.  Direct
    Window construction in tests and diagnostics keeps the deterministic
    Chinese default and never touches the user's preference file.
    """
    code = saved_language()
    if code:
        set_language(code)
        return code
    from PySide6.QtWidgets import QApplication
    from .language_dialog import choose_language
    app = QApplication.instance()
    previous = app.quitOnLastWindowClosed() if app is not None else None
    if app is not None:
        # The dialog closes before the main window exists.  With the default
        # quitOnLastWindowClosed=True Qt sees the last window close and quits
        # the application, so the main window never stays open.
        app.setQuitOnLastWindowClosed(False)
    try:
        code = choose_language(parent, current=DEFAULT_LANGUAGE, first_run=True)
    finally:
        if app is not None:
            app.setQuitOnLastWindowClosed(previous)
    if code:
        set_language(code)
        try:
            save_language(code)
        except OSError:
            # The interface language still applies to this session; the next
            # launch simply asks again if no writable settings path exists.
            pass
        return code
    set_language(DEFAULT_LANGUAGE)
    return DEFAULT_LANGUAGE
