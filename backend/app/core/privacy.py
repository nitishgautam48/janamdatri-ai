"""A mother's choice to keep her data off online AI services, applied to the whole request.

When she turns "Use online AI" off (``preferences.ai_cloud = false``), nothing about her is sent to Gemini, Groq,
OpenRouter, Azure Speech or OCR.space during her requests: answers come from a local model if one runs, otherwise from
the built-in knowledge base; voice notes and report photos are read on the server or not at all.

The choice is looked up once per request in the request middleware (``set_from_headers``) and kept in a context
variable, so every model call made while serving her request sees it without being passed around. The answer is
cached per user and refreshed when she changes the setting.
"""
from __future__ import annotations

import logging
from contextvars import ContextVar

from app.core.cache import get_store

log = logging.getLogger(__name__)

_cloud_off: ContextVar[bool] = ContextVar("cloud_off", default=False)
CACHE_SECONDS = 3600


def cloud_allowed() -> bool:
    """False while serving a mother who switched online AI off."""
    return not _cloud_off.get()


def _key(user_id: str) -> str:
    return f"ai_cloud_off:{user_id}"


def remember_choice(user_id, cloud_off: bool) -> None:
    get_store().set(_key(str(user_id)), "1" if cloud_off else "0", ex=CACHE_SECONDS)


def set_from_headers(headers) -> None:
    _cloud_off.set(False)
    auth = headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return
    try:
        from app.core.security import decode_token

        payload = decode_token(auth.split(" ", 1)[1].strip())
    except Exception:
        return  # the endpoint itself reports a bad token
    if payload.get("role") != "mother" or not payload.get("sub"):
        return
    uid = payload["sub"]
    cached = get_store().get(_key(uid))
    if cached is None:
        try:
            import uuid

            from app.database.models import User
            from app.database.session import SessionLocal

            with SessionLocal() as db:
                user = db.get(User, uuid.UUID(uid))
                off = bool(user and (user.preferences or {}).get("ai_cloud") is False)
            remember_choice(uid, off)
        except Exception as exc:  # never block a request on this lookup; the default is the app's normal behaviour
            log.warning("privacy lookup failed: %s", exc)
            return
    else:
        off = cached in ("1", b"1")
    _cloud_off.set(off)
