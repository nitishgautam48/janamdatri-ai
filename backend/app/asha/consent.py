"""Who may see a mother's record, and her say in it.

A mother's record is open to her ASHA and her backup ASHA (both from her area, matched automatically and shown to
her with a notice), to the ASHA who registered her, and for ``SOS_ACCESS_DAYS`` to an ASHA who responded to her SOS.
Anyone else needs her approval:

* An ASHA who links a mother who already has an ASHA (``POST /asha/link``) only sends a request; it must come from
  her area, and the mother approves or declines it in her app.
* An ASHA who responds to her SOS gets temporary access for the emergency; the mother is asked whether to keep her
  as her backup (or as her ASHA, if she had none).
* A mother can ask her ANM for a different ASHA at any time (``POST /asha/change-request``).

Pending requests live in the mother's account preferences, so no new table is needed.
"""
from __future__ import annotations

import copy
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app.database.base import utcnow
from app.database.models import AshaWorker, EmergencyEvent, Mother

SOS_ACCESS_DAYS = 30
REQUEST_DAYS = 14  # an unanswered request expires
CHANGE_REQUEST_DAYS = 7  # at most one "different ASHA" request a week

NOTICE = ("Your ASHA and one backup ASHA from your area can see your health record (passport, reports, health checks "
          "and visits) so they can care for you. Nobody else can, unless you approve them here; an ASHA who answers "
          "your SOS can see it for 30 days. Your phone number is never shown.")
NOTICE_HI = ("आपकी आशा दीदी और आपके इलाके की एक दूसरी (बैकअप) आशा दीदी आपका स्वास्थ्य रिकॉर्ड (पासपोर्ट, रिपोर्ट, "
             "जाँच और विज़िट) देख सकती हैं, ताकि आपकी देखभाल कर सकें। आपकी मंज़ूरी के बिना कोई और नहीं देख सकता; "
             "आपके SOS पर आने वाली आशा 30 दिन तक देख सकती है। आपका फ़ोन नंबर कभी नहीं दिखता।")


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=utcnow().tzinfo)


def responder_access(db: Session, asha: AshaWorker, mother: Mother) -> datetime | None:
    """Until when an ASHA who acknowledged this mother's SOS may see her record (None: no such access)."""
    if not asha.user_id:
        return None
    since = utcnow() - timedelta(days=SOS_ACCESS_DAYS)
    at = db.scalar(select(EmergencyEvent.acknowledged_at).where(
        EmergencyEvent.mother_id == mother.id, EmergencyEvent.acknowledged_by_user_id == asha.user_id,
        EmergencyEvent.acknowledged_at >= since).order_by(EmergencyEvent.acknowledged_at.desc()).limit(1))
    return _aware(at) + timedelta(days=SOS_ACCESS_DAYS) if at else None


def sos_access(asha: AshaWorker, mother: Mother) -> bool:
    db = object_session(mother)
    return bool(db and responder_access(db, asha, mother))


def responders(db: Session, mother: Mother) -> list[tuple[AshaWorker, datetime]]:
    """ASHAs outside her team who answered her SOS in the last 30 days, with the date their access ends."""
    since = utcnow() - timedelta(days=SOS_ACCESS_DAYS)
    out: dict[uuid.UUID, tuple[AshaWorker, datetime]] = {}
    for ev in db.scalars(select(EmergencyEvent).where(EmergencyEvent.mother_id == mother.id,
                                                      EmergencyEvent.acknowledged_by_user_id.isnot(None),
                                                      EmergencyEvent.acknowledged_at >= since)):
        a = db.scalar(select(AshaWorker).where(AshaWorker.user_id == ev.acknowledged_by_user_id))
        if not a or a.id in (mother.assigned_asha_id, mother.backup_asha_id):
            continue
        until = _aware(ev.acknowledged_at) + timedelta(days=SOS_ACCESS_DAYS)
        if a.id not in out or until > out[a.id][1]:
            out[a.id] = (a, until)
    return list(out.values())


# ---------------------------------------------------------------- requests the mother answers
def _prefs(mother: Mother) -> dict:
    return copy.deepcopy(mother.user.preferences or {}) if mother.user else {}


def _save(mother: Mother, prefs: dict) -> None:
    mother.user.preferences = prefs  # a new dict, so the JSON column is saved


def pending(mother: Mother) -> list[dict]:
    if not mother.user:
        return []
    cutoff = utcnow() - timedelta(days=REQUEST_DAYS)
    return [r for r in (mother.user.preferences or {}).get("asha_requests", [])
            if datetime.fromisoformat(r["at"]) >= cutoff]


def add_request(mother: Mother, asha: AshaWorker, kind: str) -> dict | None:
    """Ask the mother whether this ASHA may join her team (as her ASHA if she has none, else as backup)."""
    if not mother.user or asha.id in (mother.assigned_asha_id, mother.backup_asha_id):
        return None
    role = "primary" if not mother.assigned_asha_id else "backup" if not mother.backup_asha_id else "replace_backup"
    prefs = _prefs(mother)
    reqs = [r for r in pending(mother) if r["asha_id"] != str(asha.id)]
    req = {"asha_id": str(asha.id), "name": asha.name, "sub_centre": asha.sub_centre_name or asha.sub_centre_code,
           "kind": kind, "role": role, "at": utcnow().isoformat()}
    prefs["asha_requests"] = [*reqs, req]
    _save(mother, prefs)
    return req


def answer(db: Session, mother: Mother, asha_id: uuid.UUID, approve: bool) -> dict:
    """Approve or decline a request. Approving makes her the mother's ASHA (if she has none) or backup."""
    req = next((r for r in pending(mother) if r["asha_id"] == str(asha_id)), None)
    if not req:
        return {}
    prefs = _prefs(mother)
    prefs["asha_requests"] = [r for r in pending(mother) if r["asha_id"] != str(asha_id)]
    _save(mother, prefs)
    if approve:
        if not mother.assigned_asha_id:
            mother.assigned_asha_id = asha_id
            mother.assignment_reason = "Chosen by you"
        else:
            mother.backup_asha_id = asha_id
    return {**req, "approved": approve}


def change_request_allowed(mother: Mother) -> bool:
    last = (mother.user.preferences or {}).get("asha_change_requested_at") if mother.user else None
    return not last or datetime.fromisoformat(last) < utcnow() - timedelta(days=CHANGE_REQUEST_DAYS)


def mark_change_request(mother: Mother) -> None:
    prefs = _prefs(mother)
    prefs["asha_change_requested_at"] = utcnow().isoformat()
    _save(mother, prefs)


# ---------------------------------------------------------------- full record or summary
EMERGENCY_DAYS = 7  # after an SOS, danger sign or Immediate Care result her backup ASHA can open her full record


def backup_full_reason(db: Session, mother: Mother) -> str | None:
    """Why her backup ASHA may open the full record right now (None: summary only)."""
    from app.core.enums import CareLevel
    from app.database.models import AssessmentResult, ConversationMessage

    if mother.user and (mother.user.preferences or {}).get("backup_full_access"):
        return "allowed by her"
    primary = db.get(AshaWorker, mother.assigned_asha_id) if mother.assigned_asha_id else None
    if not primary or not primary.available:
        return "her ASHA is away"
    since = utcnow() - timedelta(days=EMERGENCY_DAYS)
    if db.scalar(select(EmergencyEvent.id).where(EmergencyEvent.mother_id == mother.id,
                                                 EmergencyEvent.created_at >= since).limit(1)):
        return "recent SOS"
    if db.scalar(select(AssessmentResult.id).where(AssessmentResult.mother_id == mother.id,
                                                   AssessmentResult.level == int(CareLevel.IMMEDIATE_CARE),
                                                   AssessmentResult.created_at >= since).limit(1)):
        return "urgent health check"
    flags = db.scalars(select(ConversationMessage.safety_flags).where(
        ConversationMessage.mother_id == mother.id, ConversationMessage.role == "user",
        ConversationMessage.created_at >= since)).all()
    if any(f for fl in flags for f in (fl or []) if f != "self_harm"):
        return "danger sign told to the app"
    return None


def record_access(asha: AshaWorker, mother: Mother) -> str | None:
    """"full", "summary" (her backup ASHA in ordinary times) or None (no access)."""
    if asha.id in (mother.assigned_asha_id, mother.registered_by_asha_id):
        return "full"
    db = object_session(mother)
    if db is not None and responder_access(db, asha, mother):
        return "full"
    if asha.id == mother.backup_asha_id:
        return "full" if db is not None and backup_full_reason(db, mother) else "summary"
    return None


SUMMARY_ONLY = ("You are her backup ASHA, so you see her summary (name, week, care level, alerts). Her full record "
                "opens when her ASHA is away, after an SOS or urgent result, or if she allows it.")
