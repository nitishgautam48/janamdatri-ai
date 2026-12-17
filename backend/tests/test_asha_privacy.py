"""Who may see a mother's record: only her ASHA team, ASHAs she approves, and an SOS responder for 30 days."""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.cache import get_store
from tests.conftest import auth, create_passport, lmp_for_week, new_phone, signup_mother

API = "/api/v1"
# each test works in its own area (the test database is shared): (place, sub-centre, pincode)
AREAS = {"link": ((21.25, 81.63), "SC-6101", "492001"), "decline": ((19.08, 82.02), "SC-6201", "494001"),
         "sos": ((23.18, 79.95), "SC-6301", "482001"), "away": ((21.17, 72.83), "SC-6401", "395003"),
         "log": ((9.93, 76.27), "SC-6501", "682001"), "ai": ((11.0, 76.96), "SC-6601", "641001")}


@pytest.fixture(autouse=True)
def _offline_geocoder(monkeypatch):
    from app.gis import osm

    monkeypatch.setattr(osm, "reverse", lambda lat, lon: None)
    store = get_store()
    if hasattr(store, "flush"):
        store.flush()


def _asha(client, reg, name, place=None, sc="SC-6101"):
    if isinstance(place, str):  # an AREAS key: her own area, GPS set
        place, sc, _ = AREAS[place]
    r = client.post(f"{API}/auth/asha/verify", json={"asha_reg_no": reg, "sub_centre_code": sc, "sector_code": "SEC-61",
                                                     "name": name, "phone": new_phone(), "village": "Sitabuldi"})
    assert r.status_code == 200, r.text
    h = auth(client.post(f"{API}/auth/asha/login", json={"asha_reg_no": reg, "otp": r.json()["dev_otp"]}).json()["access_token"])
    if place:
        client.post(f"{API}/asha/me/location", json={"latitude": place[0], "longitude": place[1]}, headers=h)
    return h, client.get(f"{API}/asha/me", headers=h).json()["id"]


def _mother(client, name, area="link"):
    place, _, pincode = AREAS[area]
    token, phone = signup_mother(client, name=name)
    h = auth(token)
    r = client.post(f"{API}/passport/create", headers=h, json={
        "about": {"name": name, "age": 26, "village": "Sitabuldi", "pincode": pincode, "language": "en",
                  "latitude": place[0], "longitude": place[1]}, "pregnancy": {"lmp": lmp_for_week(24)}})
    assert r.status_code == 201, r.text
    return h, r.json()["mother_id"], phone


def _can_see(client, asha_h, mid) -> bool:
    return client.get(f"{API}/passport?mother_id={mid}", headers=asha_h).status_code == 200


def test_linking_needs_her_area_and_her_approval(client):
    a_h, a_id = _asha(client, "MH-NGP-61001", "Asha Primary", "link")
    m_h, mid, phone = _mother(client, "Privacy Mother")
    assert client.get(f"{API}/asha/assigned", headers=m_h).json()["assigned"]["id"] == a_id

    # An ASHA from another district cannot attach herself, even with the mother's phone number
    far_h, _ = _asha(client, "UP-AGR-61002", "Far Asha", (27.18, 78.01), sc="SC-9901")
    r = client.post(f"{API}/asha/link", headers=far_h, json={"mother_phone": phone})
    assert r.status_code == 403 and r.json()["error"]["code"] == "not_in_your_area"
    assert not _can_see(client, far_h, mid)

    # An ASHA from her sub-centre only sends a request; nothing is shared until the mother says yes
    c_h, c_id = _asha(client, "MH-NGP-61003", "Chhaya Near")  # same sub-centre, no GPS area set
    r = client.post(f"{API}/asha/link", headers=c_h, json={"mother_phone": phone}).json()
    assert r["pending"] and not r["linked"] and r["role"] == "backup"
    assert not _can_see(client, c_h, mid)
    team = client.get(f"{API}/asha/assigned", headers=m_h).json()
    assert [q["name"] for q in team["requests"]] == ["Chhaya Near"] and team["backup"] is None
    assert "backup ASHA" in team["privacy_notice"] and team["privacy_notice_hi"]
    team = client.post(f"{API}/asha/requests/{c_id}/approve", headers=m_h).json()
    assert team["backup"]["id"] == c_id and team["requests"] == []
    # As backup she sees the summary; the full record needs a reason (or the mother's say-so)
    detail = client.get(f"{API}/asha/mothers/{mid}", headers=c_h).json()
    assert detail["access"] == "summary" and detail["passport"] is None and detail["summary"]["name"] == "Privacy Mother"
    r = client.get(f"{API}/passport?mother_id={mid}", headers=c_h)
    assert r.status_code == 403 and r.json()["error"]["code"] == "summary_only"
    client.patch(f"{API}/users/me", headers=m_h, json={"backup_full_access": True})
    assert _can_see(client, c_h, mid)
    client.patch(f"{API}/users/me", headers=m_h, json={"backup_full_access": False})
    assert not _can_see(client, c_h, mid)

    # Her team is full now: a further ASHA is refused outright
    d_h, _ = _asha(client, "MH-NGP-61004", "Deepa Third")
    r = client.post(f"{API}/asha/link", headers=d_h, json={"mother_id": mid})
    assert r.status_code == 409 and r.json()["error"]["code"] == "asha_team_full"


def test_declined_request_shares_nothing(client):
    _asha(client, "CG-JDP-62001", "Asha Two Primary", "decline")
    m_h, mid, phone = _mother(client, "Declining Mother", "decline")
    e_h, e_id = _asha(client, "CG-JDP-62002", "Esha Asks", sc="SC-6201")
    assert client.post(f"{API}/asha/link", headers=e_h, json={"mother_phone": phone}).json()["pending"]
    team = client.post(f"{API}/asha/requests/{e_id}/decline", headers=m_h).json()
    assert team["backup"] is None and team["requests"] == []
    assert not _can_see(client, e_h, mid)
    assert client.post(f"{API}/asha/requests/{e_id}/approve", headers=m_h).status_code == 404  # already answered


def test_sos_responder_gets_30_days_then_access_ends(client):
    from app.database.models import AshaWorker, EmergencyEvent, Mother
    from app.database.session import SessionLocal
    from app.emergency import service as emergency

    _asha(client, "MP-JBP-63001", "Asha Three Primary", "sos")
    m_h, mid, _ = _mother(client, "SOS Mother", "sos")
    r_h, r_id = _asha(client, "MP-JBP-63002", "Rani Responder", sc="SC-9999")  # not in her area or team
    place = AREAS["sos"][0]
    ev_id = uuid.UUID(client.post(f"{API}/emergency/alert", headers=m_h, json={
        "latitude": place[0], "longitude": place[1], "emergency_type": "bleeding"}).json()["id"])
    with SessionLocal() as db:  # an ASHA outside her team answers the alert (e.g. the nearest one on duty)
        ev = db.get(EmergencyEvent, ev_id)
        responder = db.get(AshaWorker, uuid.UUID(r_id))
        emergency.acknowledge(db, ev, responder.user_id, responder)
        db.commit()

    assert _can_see(client, r_h, mid)  # temporary access for the emergency
    team = client.get(f"{API}/asha/assigned", headers=m_h).json()
    assert team["backup"] is None  # she did not join the team by herself
    assert [q["kind"] for q in team["requests"]] == ["sos"] and team["responders"][0]["name"] == "Rani Responder"
    threads = client.get(f"{API}/messages/conversations", headers=m_h).json()["conversations"]
    assert [t["role"] for t in threads] == ["primary", "sos"]
    assert client.post(f"{API}/messages/send", headers=m_h, json={"asha_id": r_id, "body": "Thank you"}).status_code == 201

    with SessionLocal() as db:  # 31 days later
        ev = db.get(EmergencyEvent, ev_id)
        ev.acknowledged_at = ev.acknowledged_at - timedelta(days=31)
        db.commit()
        assert db.scalar(select(Mother.backup_asha_id).where(Mother.id == uuid.UUID(mid))) is None
    assert not _can_see(client, r_h, mid)
    assert client.get(f"{API}/asha/assigned", headers=m_h).json()["responders"] == []
    assert client.post(f"{API}/messages/send", headers=m_h, json={"asha_id": r_id, "body": "hi"}).status_code == 403


def test_mother_can_ask_her_anm_for_a_different_asha(client):
    token, _ = signup_mother(client, name="Change Mother")
    create_passport(client, token, week=20, name="Change Mother")  # Rampur: starter ASHA with an ANM
    m = auth(token)
    assert client.get(f"{API}/asha/assigned", headers=m).json()["change_request_allowed"] is True
    r = client.post(f"{API}/asha/change-request", headers=m, json={"reason": "She lives far from my house"})
    assert r.status_code == 200 and r.json()["anm_told"] is True
    assert client.get(f"{API}/asha/assigned", headers=m).json()["change_request_allowed"] is False
    again = client.post(f"{API}/asha/change-request", headers=m, json={})
    assert again.status_code == 422 and again.json()["error"]["code"] == "change_request_recent"


def test_backup_opens_full_record_when_her_asha_is_away(client):
    a_h, _ = _asha(client, "GJ-SRT-64001", "Away Primary", "away")
    m_h, mid, _ = _mother(client, "Away Mother", "away")
    b_h, b_id = _asha(client, "GJ-SRT-64002", "Ready Backup", "away")  # joins the area: becomes her backup
    assert client.get(f"{API}/asha/assigned", headers=m_h).json()["backup"]["id"] == b_id
    assert not _can_see(client, b_h, mid)
    client.patch(f"{API}/asha/me", headers=a_h, json={"available": False})  # her ASHA goes on leave
    assert _can_see(client, b_h, mid)


def test_mother_sees_who_opened_her_record_and_can_download_everything(client):
    a_h, a_id = _asha(client, "KL-EKM-65001", "Viewer Asha", "log")
    m_h, mid, _ = _mother(client, "Log Mother", "log")
    assert _can_see(client, a_h, mid)
    log = client.get(f"{API}/users/me/access-log", headers=m_h).json()["entries"]
    assert log[0]["who"] == "Viewer Asha" and log[0]["role"] == "Your ASHA" and "passport" in log[0]["action"]
    r = client.get(f"{API}/users/me/export", headers=m_h)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["mother"][0]["name"] == "Log Mother" and data["access_log"] and "pin_hash" not in str(data)


def test_online_ai_switch_keeps_her_questions_off_cloud_models(client, monkeypatch):
    from app.ai import llm as llm_mod
    from app.core.config import settings

    calls = []
    monkeypatch.setattr(settings, "llm_provider", "auto")
    monkeypatch.setattr(settings, "gemini_api_key", "g-test")
    monkeypatch.setattr(llm_mod.CloudClient, "generate", lambda self, msgs, **kw: calls.append(self.provider) or "Cloud answer")
    monkeypatch.setattr(llm_mod.RoutedLLM, "_local_up", lambda self: False)
    m_h, _, _ = _mother(client, "Offline Mother", "ai")
    r = client.post(f"{API}/assistant/chat", headers=m_h, json={"message": "What should I eat for iron?"}).json()
    assert r["generated_by"] == "ai" and calls == ["gemini"]
    assert client.patch(f"{API}/users/me", headers=m_h, json={"ai_cloud": False}).json()["privacy"]["ai_cloud"] is False
    r = client.post(f"{API}/assistant/chat", headers=m_h, json={"message": "What should I eat for iron?"}).json()
    assert r["generated_by"] == "knowledge_base" and calls == ["gemini"]  # no second cloud call
