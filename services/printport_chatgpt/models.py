"""Model discovery for Sign in with ChatGPT (account-specific catalogue)."""
from __future__ import annotations

import re
from typing import Any

MODEL_RE = re.compile(r'^[A-Za-z0-9._:/@+-]{1,128}$')


def parse_models(data: Any) -> list[dict]:
    """``GET /v1/models`` with a ChatGPT access token answers ``{"models": [...]}``.

    Only ``visibility == "list"`` models are user-selectable; the server order (priority) is kept.
    ``slug`` is the identifier, ``display_name`` the label and ``input_modalities`` says whether
    the model accepts images. Specialty models are listed but never chosen as defaults."""
    rows = data.get('models') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        rows = data.get('data', []) if isinstance(data, dict) else []
    out = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        slug = m.get('slug') or m.get('id')
        if not isinstance(slug, str) or not MODEL_RE.match(slug) or m.get('visibility', 'list') != 'list':
            continue
        modalities = m.get('input_modalities')
        vision = ('image' in modalities) if isinstance(modalities, list) else None
        name = m.get('display_name') if isinstance(m.get('display_name'), str) else slug
        specialty = m.get('model_specialty') if isinstance(m.get('model_specialty'), str) else None
        out.append({'id': slug, 'name': name[:80], 'vision': vision, 'specialty': specialty})
    return out[:200]


def default_models(models: list[dict]) -> tuple[str | None, str | None]:
    """The first general-purpose listed model for text, and the first image-capable one for photos."""
    general = [m for m in models if not m.get('specialty')]
    text = general[0]['id'] if general else None
    vision = next((m['id'] for m in general if m.get('vision')), None)
    return text, vision
