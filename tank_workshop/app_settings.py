"""Persisted per-user client selection.

The WoT client directory is chosen by the user (Vehicle tab or first-time
dialogs) and remembered in the same settings.json used for the UI language.
No machine-specific client directory is assumed anywhere in this module.
"""
from __future__ import annotations

import re
from pathlib import Path

from .i18n import load_preferences, save_preferences


def detect_client_version(client_root):
    """Read the version from <client>/version.xml, or return an empty string."""
    text_root = str(client_root or '').strip()
    if not text_root:
        return ''
    root = Path(text_root)
    if not root.is_dir():
        return ''
    for candidate in (root / 'version.xml', root / 'res' / 'version.xml'):
        try:
            text = candidate.read_text(encoding='utf-8-sig', errors='replace')
        except OSError:
            continue
        element = re.search(r'<version>\s*([^<]+)</version>', text)
        if not element:
            continue
        found = re.search(r'\d+(?:\.\d+){1,4}', element.group(1))
        if found:
            return found.group(0)
    return ''


def load_client_settings():
    values = load_preferences()
    root = str(values.get('client_root') or '').strip()
    version = str(values.get('client_version') or '').strip()
    return root, version


def save_client_settings(client_root, client_version):
    """Persist the user's choice; return False when no settings store is writable."""
    values = load_preferences()
    values['client_root'] = str(client_root or '').strip()
    values['client_version'] = str(client_version or '').strip()
    try:
        save_preferences(values)
    except OSError:
        return False
    return True
