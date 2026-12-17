"""Her memory and her insights: ``/memory`` (what the app remembers, with her consent) and ``/insights``."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import DB, CurrentMother
from app.core.audit import audit
from app.core.exceptions import NotFound, ValidationFailed
from app.memory import extract, insights, store

router = APIRouter(tags=["Memory & insights"])


def _view(mother) -> dict:
    mem = store.state(mother.user)
    items = sorted(mem["items"], key=lambda i: (store.KIND_ORDER.index(i["kind"]) if i["kind"] in store.KIND_ORDER else 99,
                                                -store.recent(i, 3650)))
    return {"enabled": mem["enabled"],
            "items": [{"id": i["id"], "kind": i["kind"], "kind_label": store.KIND_LABELS.get(i["kind"], ("", ""))[0],
                       "kind_label_hi": store.KIND_LABELS.get(i["kind"], ("", ""))[1], "text": i["text"], "text_hi": i.get("text_hi"),
                       "count": i.get("count", 1), "last_at": i["last_at"], "source": i.get("source", "chat")} for i in items],
            "about": "Only with your permission. You can see, delete or turn off everything here at any time.",
            "about_hi": "सिर्फ़ आपकी अनुमति से। आप यहाँ कभी भी सब देख, मिटा या बंद कर सकती हैं।"}


@router.get("/memory")
def get_memory(mother: CurrentMother):
    if not mother.user:
        raise NotFound("No account")
    return _view(mother)


class MemorySettings(BaseModel):
    enabled: bool


@router.put("/memory/settings")
def memory_settings(body: MemorySettings, db: DB, mother: CurrentMother):
    store.set_enabled(mother.user, body.enabled)
    audit(db, mother.user_id, "memory.enabled" if body.enabled else "memory.disabled", "user", mother.user_id)
    db.commit()
    return _view(mother)


class RememberIn(BaseModel):
    text: str = Field(min_length=3, max_length=200)


@router.post("/memory")
def remember(body: RememberIn, db: DB, mother: CurrentMother):
    """She adds something to remember in her own words ("My blood group is B+", "I work night shifts")."""
    if store.state(mother.user)["enabled"] is False:
        raise ValidationFailed("Memory is off. Turn it on to let me remember things.", code="memory_off")
    store.set_enabled(mother.user, True)
    for fact in extract.facts(body.text) or [extract.note(body.text)]:
        store.upsert(mother.user, {**fact, "source": "you_said"})
    db.commit()
    return _view(mother)


@router.delete("/memory/{item_id}")
def forget(item_id: str, db: DB, mother: CurrentMother):
    if not store.forget(mother.user, item_id):
        raise NotFound("Already forgotten")
    db.commit()
    return _view(mother)


@router.delete("/memory")
def forget_all(db: DB, mother: CurrentMother):
    store.clear(mother.user)
    audit(db, mother.user_id, "memory.cleared", "user", mother.user_id)
    db.commit()
    return _view(mother)


@router.get("/insights")
def my_insights(db: DB, mother: CurrentMother):
    """What is going well, what needs attention and what is coming up, from her own records (rules, on the server)."""
    items = insights.build(db, mother, date.today())
    return {"insights": items, "counts": {lvl: sum(1 for i in items if i["level"] == lvl) for lvl in insights.LEVEL_ORDER},
            "note": "From your own records, worked out on our server. Never a diagnosis; ask your ASHA or doctor.",
            "note_hi": "आपके अपने रिकॉर्ड से, हमारे सर्वर पर बनाई गई। यह निदान नहीं है; आशा दीदी या डॉक्टर से पूछें।"}
