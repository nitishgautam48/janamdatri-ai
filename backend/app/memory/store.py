"""What the app remembers about a mother, with her consent.

Like a good ASHA didi, the app remembers what she has told it (she is vegetarian, dizziness keeps coming back, she
worries about the delivery, she is alone at home in the day) so later answers fit her life. The rules:

* Only with her consent: ``enabled`` is None until she is asked, then True or False. Nothing is collected while it is
  not True; saying "remember …" counts as a yes.
* She sees every item (``GET /memory``), deletes any of them, or all; deleting her account deletes it too.
* It stays in her own account (``users.preferences``) and is used only to help her. When online AI is on, the few
  items relevant to a question go with it after the usual redaction; when it is off, nothing leaves the server.
"""
from __future__ import annotations

import copy
import re
import uuid
from datetime import date, datetime

from app.database.base import utcnow
from app.database.models import User

MAX_ITEMS = 60
MAX_DATES = 12
KIND_ORDER = ["allergy", "food", "symptom", "concern", "support", "routine", "note"]
KIND_LABELS = {"allergy": ("Allergy", "एलर्जी"), "food": ("Food", "खान-पान"), "symptom": ("Symptoms you mentioned", "बताई तकलीफ़ें"),
               "concern": ("Worries", "चिंताएँ"), "support": ("Help at home", "घर पर मदद"), "routine": ("Your day", "आपका दिन"),
               "note": ("You asked me to remember", "आपने याद रखने को कहा")}
_WORD = re.compile(r"[^\W_]+", re.U)
_STOP = {"i", "me", "my", "a", "an", "the", "is", "am", "are", "to", "of", "and", "or", "in", "on", "for", "with", "that",
         "it", "do", "not", "have", "has", "was", "be", "what", "how", "can", "should", "mujhe", "mera", "meri", "hai",
         "hain", "ka", "ki", "ke", "ko", "se", "kya", "मुझे", "मेरा", "मेरी", "है", "का", "की", "के", "को", "से", "में", "क्या"}


def state(user: User | None) -> dict:
    mem = ((user.preferences or {}).get("memory") if user else None) or {}
    return {"enabled": mem.get("enabled"), "items": list(mem.get("items", []))}


def enabled(user: User | None) -> bool:
    return state(user)["enabled"] is True


def _save(user: User, mem: dict) -> None:
    prefs = copy.deepcopy(user.preferences or {})
    prefs["memory"] = mem
    user.preferences = prefs  # a new dict, so the JSON column is saved


def set_enabled(user: User, on: bool) -> dict:
    mem = state(user)
    mem["enabled"] = on
    _save(user, mem)
    return mem


def upsert(user: User, item: dict, today: date | None = None) -> dict:
    """Add a fact, or refresh it: a symptom told again on a new day counts once more."""
    today = today or date.today()
    mem = state(user)
    items = mem["items"]
    now = utcnow().isoformat()
    cur = next((i for i in items if i["key"] == item["key"]), None)
    if cur:
        dates = cur.get("dates", [])
        if today.isoformat() not in dates:
            dates = (dates + [today.isoformat()])[-MAX_DATES:]
            cur["count"] = cur.get("count", 1) + 1
        cur.update(dates=dates, last_at=now, text=item.get("text", cur["text"]), text_hi=item.get("text_hi", cur.get("text_hi")))
    else:
        cur = {"id": uuid.uuid4().hex[:10], "count": 1, "dates": [today.isoformat()], "first_at": now, "last_at": now,
               "source": "chat", **item}
        items.append(cur)
        if len(items) > MAX_ITEMS:  # keep allergies and her own notes; drop the oldest of the rest
            rest = sorted((i for i in items if i["kind"] not in ("allergy", "note")), key=lambda i: i["last_at"])
            if rest:
                items.remove(rest[0])
    mem["items"] = items
    _save(user, mem)
    return cur


def forget(user: User, item_id: str) -> bool:
    mem = state(user)
    before = len(mem["items"])
    mem["items"] = [i for i in mem["items"] if i["id"] != item_id]
    _save(user, mem)
    return len(mem["items"]) < before


def forget_matching(user: User, text: str) -> list[dict]:
    """"Forget that I am vegetarian": remove items sharing the meaningful words."""
    want = _words(text)
    mem = state(user)
    gone = [i for i in mem["items"] if want and len(want & (_words(i["text"]) | _words(i.get("text_hi") or "")
                                                         | _words(i["key"].replace(":", " ").replace("_", " ")))) >= max(1, len(want) // 2)]
    mem["items"] = [i for i in mem["items"] if i not in gone]
    _save(user, mem)
    return gone


def clear(user: User) -> None:
    mem = state(user)
    mem["items"] = []
    _save(user, mem)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP and len(w) > 2}


def recent(item: dict, days: int, today: date | None = None) -> int:
    """How many of the days she mentioned it fall in the last ``days`` days."""
    today = today or date.today()
    return sum(1 for d in item.get("dates", []) if (today - date.fromisoformat(d)).days < days)


def relevant(user: User | None, text: str, k: int = 5) -> list[dict]:
    """Items that help answer this message: always allergies and food habits, then matching words, then recency."""
    if not enabled(user):
        return []
    items = state(user)["items"]
    words = _words(text)

    def rank(i: dict):
        overlap = len(words & (_words(i["text"]) | _words(i.get("text_hi") or "") | _words(i["key"].replace(":", " ").replace("_", " "))))
        always = i["kind"] in ("allergy", "food")
        return (-(overlap * 2 + always * 3 + (i["kind"] == "note")), -datetime.fromisoformat(i["last_at"]).timestamp())
    return [i for i in sorted(items, key=rank) if i["kind"] in ("allergy", "food", "note") or
            len(words & (_words(i["text"]) | _words(i["key"].replace(":", " ").replace("_", " "))))][:k]


def for_prompt(items: list[dict]) -> str:
    def line(i: dict) -> str:
        if i["kind"] == "symptom":
            return f"- Has mentioned {i['text'].lower()} on {i.get('count', 1)} day(s), last {i['last_at'][:10]}"
        return f"- {i['text']}"
    return "\n".join(line(i) for i in items)
