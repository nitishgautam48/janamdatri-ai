"""Memory (only with her consent, visible, deletable) and personal insights from her own records."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

from app.ai import llm as llm_mod
from tests.conftest import auth, create_passport, signup_mother

API = "/api/v1"


def _mother(client, name, week=24, **extra):
    token, _ = signup_mother(client, name=name)
    mid = create_passport(client, token, week=week, name=name, **extra)["mother_id"]
    return auth(token), mid


def _ask(client, h, text):
    return client.post(f"{API}/assistant/chat", headers=h, json={"message": text}).json()


def test_memory_needs_her_consent_and_she_controls_it(client):
    h, _ = _mother(client, "Memory Mother")
    assert client.get(f"{API}/memory", headers=h).json()["enabled"] is None  # not asked yet
    _ask(client, h, "I am vegetarian and I feel dizzy today")
    assert client.get(f"{API}/memory", headers=h).json()["items"] == []  # nothing kept without a yes

    client.put(f"{API}/memory/settings", headers=h, json={"enabled": True})
    _ask(client, h, "I am vegetarian and I feel dizzy today. I am worried about the delivery.")
    mem = client.get(f"{API}/memory", headers=h).json()
    keys = {i["text"] for i in mem["items"]}
    assert {"Vegetarian (no meat or fish)", "Dizziness", "Worried about the delivery"} <= keys

    r = _ask(client, h, "Remember that my blood group is B positive")
    assert r["generated_by"] == "memory" and "B positive" in r["reply"]
    r = _ask(client, h, "Forget that I am vegetarian")
    assert "forgotten" in r["reply"]
    mem = client.get(f"{API}/memory", headers=h).json()
    texts = [i["text"] for i in mem["items"]]
    assert "my blood group is B positive" in texts and not any("Vegetarian" in t for t in texts)

    dizzy = next(i for i in mem["items"] if i["text"] == "Dizziness")
    assert [i["id"] for i in client.delete(f"{API}/memory/{dizzy['id']}", headers=h).json()["items"]].count(dizzy["id"]) == 0
    client.put(f"{API}/memory/settings", headers=h, json={"enabled": False})
    _ask(client, h, "I don't eat eggs")
    assert not any(i["text"] == "Does not eat eggs" for i in client.get(f"{API}/memory", headers=h).json()["items"])
    r = _ask(client, h, "Remember that I work night shifts")
    assert "off" in r["reply"].lower()  # memory off: asks her to turn it on instead of saving
    assert client.delete(f"{API}/memory", headers=h).json()["items"] == []


def test_saying_remember_turns_memory_on_and_hindi_works(client):
    h, _ = _mother(client, "Hindi Memory")
    r = _ask(client, h, "मुझे मूंगफली से एलर्जी है, याद रखना")
    assert r["generated_by"] == "memory"
    mem = client.get(f"{API}/memory", headers=h).json()
    assert mem["enabled"] is True and mem["items"][0]["kind"] == "allergy"


def test_memory_shapes_answers(client):
    h, _ = _mother(client, "Veg Mother")
    client.post(f"{API}/memory", headers=h, json={"text": "I am vegetarian"})
    r = _ask(client, h, "What should I eat for iron?")
    assert "vegetarian" in r["reply"] and "chana" in r["reply"]  # knowledge-base answer, personalised

    seen = []

    class Fake(llm_mod.LLMClient):
        available = True

        def generate(self, messages, **kw):
            seen.append(messages[0].content)
            return "Eat palak and chana."
    llm_mod.set_llm(Fake())
    try:
        _ask(client, h, "What should I eat for iron?")
    finally:
        llm_mod.set_llm(None)
    assert "What she told you before" in seen[0] and "Vegetarian" in seen[0]


def test_insights_from_her_own_records(client):
    from app.database.models import CompanionPlan, ConversationMessage, Mother, Visit
    from app.database.session import SessionLocal

    h, mid = _mother(client, "Insight Mother", week=30)
    today = date.today()
    with SessionLocal() as db:
        m = db.get(Mother, uuid.UUID(mid))
        asha_id = m.assigned_asha_id
        for days, hb, bp in ((40, 8.4, (124, 80)), (5, 9.6, (150, 96))):
            db.add(Visit(mother_id=m.id, asha_id=asha_id, visit_date=datetime.now().astimezone() - timedelta(days=days),
                         hemoglobin=hb, bp_systolic=bp[0], bp_diastolic=bp[1]))
        for i in range(6):  # iron tablet ticked on 2 of 6 days
            db.add(CompanionPlan(mother_id=m.id, plan_date=today - timedelta(days=i + 1), hydration_count=3, hydration_goal=8,
                                 tasks=[{"id": "goal-iron", "done": i < 2}]))
        for days in (1, 4, 9):
            db.add(ConversationMessage(user_id=m.user_id, mother_id=m.id, channel="assistant", thread_id=uuid.uuid4(), role="user",
                                       content="I have a headache again", created_at=datetime.now().astimezone() - timedelta(days=days)))
        db.commit()
    r = client.get(f"{API}/insights", headers=h).json()
    by = {i["id"]: i for i in r["insights"]}
    assert by["bp"]["level"] == "attention" and "150/96" in by["bp"]["title"]
    assert by["hb"]["title"].startswith("Haemoglobin is rising: 8.4 → 9.6") and by["hb"]["level"] == "attention"
    assert by["iron"]["level"] == "attention" and "2 of 6" in by["iron"]["title"]
    assert by["water"]["level"] == "attention"
    assert "BP" in by["symptom:headache"]["text"] and "3 days" in by["symptom:headache"]["why"]
    assert by["anc"]["level"] == "attention"  # 0 of 2 check-ups by week 30
    levels = [i["level"] for i in r["insights"]]
    assert levels == sorted(levels, key=["urgent", "attention", "good", "info"].index)
    assert all(i["title_hi"] and i["why"] for i in r["insights"])


def test_insights_celebrate_what_goes_well(client):
    from app.database.models import CompanionPlan, Mother, Visit
    from app.database.session import SessionLocal

    h, mid = _mother(client, "Good Mother", week=20)
    with SessionLocal() as db:
        m = db.get(Mother, uuid.UUID(mid))
        db.add(Visit(mother_id=m.id, asha_id=m.assigned_asha_id, visit_date=datetime.now().astimezone() - timedelta(days=30), hemoglobin=10.6))
        db.add(Visit(mother_id=m.id, asha_id=m.assigned_asha_id, visit_date=datetime.now().astimezone() - timedelta(days=2), hemoglobin=11.4))
        for i in range(5):
            db.add(CompanionPlan(mother_id=m.id, plan_date=date.today() - timedelta(days=i + 1), hydration_count=8, hydration_goal=8,
                                 tasks=[{"id": "goal-iron", "done": True}]))
        db.commit()
    by = {i["id"]: i for i in client.get(f"{API}/insights", headers=h).json()["insights"]}
    assert by["hb"]["level"] == "good" and by["iron"]["level"] == "good" and "water" not in by
