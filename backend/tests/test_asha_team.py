"""Several ASHAs in one place: mothers are shared fairly, each mother sees her ASHA and backup and can message both."""
from __future__ import annotations

from collections import Counter

import pytest

from app.core.cache import get_store
from tests.conftest import auth, lmp_for_week, new_phone, signup_mother

API = "/api/v1"


@pytest.fixture(autouse=True)
def _offline_geocoder(monkeypatch):
    from app.gis import osm

    monkeypatch.setattr(osm, "reverse", lambda lat, lon: None)


def _fresh_limits():
    """Bulk sign-ups in one test would trip the per-client OTP rate limit; reset it like a new test does."""
    store = get_store()
    if hasattr(store, "flush"):
        store.flush()


def _asha(client, reg, place, name):
    _fresh_limits()
    r = client.post(f"{API}/auth/asha/verify", json={"asha_reg_no": reg, "sub_centre_code": "SC-4520", "sector_code": "SEC-45",
                                                     "name": name, "phone": new_phone(), "village": "Vijay Nagar"})
    assert r.status_code == 200, r.text
    t = client.post(f"{API}/auth/asha/login", json={"asha_reg_no": reg, "otp": r.json()["dev_otp"]}).json()
    h = auth(t["access_token"])
    area = client.post(f"{API}/asha/me/location", json={"latitude": place[0], "longitude": place[1]}, headers=h).json()
    return h, client.get(f"{API}/asha/me", headers=h).json()["id"], area


def _mother(client, name, place, dlat=0.0, pincode="452010"):
    _fresh_limits()
    token, _ = signup_mother(client, name=name)
    h = auth(token)
    r = client.post(f"{API}/passport/create", headers=h, json={
        "about": {"name": name, "age": 25, "village": "Vijay Nagar", "pincode": pincode, "language": "en",
                  "latitude": place[0] + dlat, "longitude": place[1]}, "pregnancy": {"lmp": lmp_for_week(22)}})
    assert r.status_code == 201, r.text
    return h, r.json()["mother_id"]


def test_two_ashas_same_place_five_mothers_shared_and_both_can_chat(client):
    place = (22.75, 75.89)  # Indore: a fresh area for this test
    a_h, a_id, _ = _asha(client, "MP-IND-08001", place, "Asha Sharma")
    b_h, b_id, _ = _asha(client, "MP-IND-08002", place, "Bharti Patel")
    mothers = [_mother(client, f"Mother {i}", place, dlat=0.001 * i) for i in range(5)]

    teams = [client.get(f"{API}/asha/assigned", headers=h).json() for h, _ in mothers]
    primaries = Counter(t["assigned"]["id"] for t in teams)
    assert set(primaries) == {a_id, b_id} and sorted(primaries.values()) == [2, 3]  # shared, not all to one
    for t in teams:  # every mother sees both: her ASHA and the other one as backup
        assert t["backup"] and {t["assigned"]["id"], t["backup"]["id"]} == {a_id, b_id}

    # The backup ASHA writes to a mother: the mother sees that thread and replies in it
    h, mid = next((h, mid) for (h, mid), t in zip(mothers, teams) if t["backup"]["id"] == b_id)
    r = client.post(f"{API}/messages/send", headers=b_h, json={"mother_id": mid, "body": "I am Bharti, your backup ASHA"})
    assert r.status_code == 201, r.text
    inbox = client.get(f"{API}/messages/conversations", headers=h).json()
    assert [c["role"] for c in inbox["conversations"]] == ["primary", "backup"]
    backup_thread = next(c for c in inbox["conversations"] if c["asha_id"] == b_id)
    assert backup_thread["unread"] == 1 and backup_thread["last_message"]["body"] == "I am Bharti, your backup ASHA"
    hist = client.get(f"{API}/messages/history?asha_id={b_id}", headers=h).json()
    assert hist["counterpart"]["name"] == "Bharti Patel" and hist["messages"][-1]["body"].startswith("I am Bharti")
    client.post(f"{API}/messages/send", headers=h, json={"asha_id": b_id, "body": "Thank you didi"})
    seen = client.get(f"{API}/messages/history?mother_id={mid}", headers=b_h).json()["messages"]
    assert [m["body"] for m in seen] == ["I am Bharti, your backup ASHA", "Thank you didi"]
    # her own ASHA's thread is separate and still the default
    assert client.get(f"{API}/messages/history", headers=h).json()["counterpart"]["id"] == a_id
    # an ASHA outside her team cannot be messaged
    c_h, c_id, _ = _asha(client, "MP-IND-08003", (23.5, 77.0), "Chanda Verma")
    assert client.post(f"{API}/messages/send", headers=h, json={"asha_id": c_id, "body": "hi"}).status_code == 403


def test_fifteen_ashas_share_forty_five_mothers_evenly(client):
    place = (26.86, 80.95)  # Lucknow
    ids = [_asha(client, f"UP-LKO-{9000 + i}", place, f"ASHA {i:02d}")[1] for i in range(15)]
    teams = [client.get(f"{API}/asha/assigned", headers=h).json()
             for h, _ in (_mother(client, f"M{i}", place, dlat=0.0005 * (i % 7), pincode="226010") for i in range(45))]
    primary = Counter(t["assigned"]["id"] for t in teams)
    backup = Counter(t["backup"]["id"] for t in teams)
    assert set(primary) == set(ids) and max(primary.values()) - min(primary.values()) <= 1  # 3 each
    assert max(backup.values()) - min(backup.values()) <= 2 and all(t["assigned"]["id"] != t["backup"]["id"] for t in teams)


def test_late_ashas_take_a_fair_share_of_new_mothers_only(client):
    place = (25.6, 85.14)  # Patna
    a_h, a_id, _ = _asha(client, "BR-PAT-07001", place, "Anita Kumari")
    mothers = [_mother(client, f"Patna {i}", place, dlat=0.001 * i, pincode="800001") for i in range(6)]
    talked_h, talked_id = mothers[0]
    client.post(f"{API}/messages/send", headers=talked_h, json={"body": "Namaste didi"})  # an existing relationship
    _, b_id, area = _asha(client, "BR-PAT-07002", place, "Babita Devi")
    assert area["newly_connected"] >= 2
    teams = {mid: client.get(f"{API}/asha/assigned", headers=h).json() for h, mid in mothers}
    counts = Counter(t["assigned"]["id"] for t in teams.values())
    assert abs(counts[a_id] - counts[b_id]) <= 1
    assert teams[talked_id]["assigned"]["id"] == a_id  # never moved away from the ASHA she already talks to
    moved = [mid for mid, t in teams.items() if t["assigned"]["id"] == b_id]
    assert all(teams[mid]["backup"]["id"] == a_id for mid in moved)  # her first ASHA stays as backup


def test_backup_joins_by_area_and_sees_only_urgent_work(client):
    place = (21.15, 79.09)  # Nagpur
    a_h, a_id, _ = _asha(client, "MH-NGP-06001", place, "Asha One")
    m_h, mid = _mother(client, "Nagpur Mother", place, pincode="440001")
    b_h, b_id, area = _asha(client, "MH-NGP-06002", place, "Asha Two")
    team = client.get(f"{API}/asha/assigned", headers=m_h).json()
    assert team["assigned"]["id"] == a_id and team["backup"]["id"] == b_id  # joined later: became her backup

    names = lambda h: [i["name"] for i in client.get(f"{API}/asha/worklist", headers=h).json()["items"]]  # noqa: E731
    assert "Nagpur Mother" in names(a_h) and "Nagpur Mother" not in names(b_h)  # routine: only her own ASHA goes
    client.post(f"{API}/emergency/alert", headers=m_h, json={"latitude": place[0], "longitude": place[1], "emergency_type": "bleeding"})
    assert "Nagpur Mother" in names(b_h)  # critical: the backup sees her too
