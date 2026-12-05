"""Printport's wiring of the reusable Sign in with ChatGPT package (``services.printport_chatgpt``).

Printport keeps its own OpenAI app registration, host ID and credential format; this
module only sets that identity and then *is* the package module (``sys.modules``
alias), so existing imports and tests keep one shared state.
"""
import sys
from pathlib import Path

from services.printport_chatgpt import auth as _auth

_auth.configure(_auth.AppIdentity(
    name='Printport', file_format='printport-chatgpt-credential', public_url_setting='PRINTPORT_PUBLIC_URL',
    helper_template=Path(__file__).parent / 'helpers' / 'printport-chatgpt-signin.py'))
sys.modules[__name__] = _auth
