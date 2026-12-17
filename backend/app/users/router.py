from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.api.deps import DB, AdminUser, CurrentUser
from app.core import privacy
from app.core.audit import audit
from app.core.enums import Role
from app.core.exceptions import NotFound
from app.core.security import mask_phone
from app.core.storage import delete_file
from app.database.base import utcnow
from app.database.models import AshaWorker, AuditLog, ConversationMessage, Facility, Mother, Notification, Report, User
from app.passport.service import completion

router = APIRouter(prefix="/users", tags=["Users & Profile"])


class ProfileUpdate(BaseModel):
    full_name: str | None = Field(None, max_length=120)
    language: str | None = Field(None, max_length=8)
    voice_read_aloud: bool | None = None
    shared_phone_mode: bool | None = None
    notifications: dict | None = Field(None, examples=[{"medication": True, "hydration": True, "anc": True}])
    ai_cloud: bool | None = Field(None, description="Mother: allow online AI services (Gemini, Groq, Azure Speech, OCR.space)")
    backup_full_access: bool | None = Field(None, description="Mother: let her backup ASHA open her full record any time")


class AdminUserUpdate(BaseModel):
    is_active: bool


def profile(db, user: User) -> dict:
    out = {"id": str(user.id), "role": user.role, "name": user.full_name, "phone": mask_phone(user.phone),
           "email": user.email, "language": user.language,
           "voice_read_aloud": user.preferences.get("voice_read_aloud", True),
           "notifications": user.preferences.get("notifications", {"medication": True, "hydration": True, "anc": True}),
           "privacy": {"ai_cloud": user.preferences.get("ai_cloud", True) is not False,
                       "backup_full_access": bool(user.preferences.get("backup_full_access"))},
           "created_at": user.created_at}
    if user.role == Role.MOTHER:
        m = db.scalar(select(Mother).where(Mother.user_id == user.id))
        if m:
            fac = db.get(Facility, m.preferred_facility_id) if m.preferred_facility_id else None
            comp = completion(db, m)
            out.update(mother_id=str(m.id), village=m.village, district=m.district,
                       location_line=", ".join(x for x in [m.village, m.district] if x) or None,
                       profile_strength=comp.profile_strength, passport_complete=comp.completed_steps == comp.total_steps,
                       emergency_contacts=len(m.emergency_contacts), preferred_facility=fac.name if fac else None,
                       shared_phone_mode=m.shared_phone_mode, pin_set=bool(user.pin_hash))
    return out


@router.get("/me")
def me(db: DB, user: CurrentUser):
    return profile(db, user)


@router.patch("/me")
def update_me(body: ProfileUpdate, db: DB, user: CurrentUser):
    prefs = dict(user.preferences or {})
    if body.full_name is not None:
        user.full_name = body.full_name
    if body.language is not None:
        user.language = body.language
        if user.mother:
            user.mother.language = body.language
    if body.voice_read_aloud is not None:
        prefs["voice_read_aloud"] = body.voice_read_aloud
    if body.notifications is not None:
        prefs["notifications"] = {**prefs.get("notifications", {}), **body.notifications}
    if body.shared_phone_mode is not None and user.mother:
        user.mother.shared_phone_mode = body.shared_phone_mode
    if body.ai_cloud is not None:
        prefs["ai_cloud"] = body.ai_cloud
        privacy.remember_choice(user.id, not body.ai_cloud)
        audit(db, user.id, "privacy.ai_cloud", "user", user.id, allowed=body.ai_cloud)
    if body.backup_full_access is not None:
        prefs["backup_full_access"] = body.backup_full_access
        audit(db, user.id, "privacy.backup_full_access", "user", user.id, allowed=body.backup_full_access)
    user.preferences = prefs
    db.commit()
    return profile(db, user)


VIEWS = {"passport.view": ("Opened your health passport", "आपका हेल्थ पासपोर्ट खोला"),
         "mother.view": ("Opened your record", "आपका रिकॉर्ड खोला"),
         "mother.view_summary": ("Saw your summary", "आपका सारांश देखा"),
         "visit.create": ("Recorded a home visit", "घर की विज़िट दर्ज की"),
         "referral.generate": ("Made a referral slip", "रेफ़रल पर्ची बनाई"),
         "report.upload": ("Added a report", "रिपोर्ट जोड़ी"),
         "asha.link": ("Linked herself as your ASHA", "आपकी आशा के रूप में जुड़ीं"),
         "asha.link_request": ("Asked to join your care", "आपकी देखभाल से जुड़ने को कहा")}


@router.get("/me/access-log")
def access_log(db: DB, user: CurrentUser, limit: int = Query(50, le=200)):
    """Who looked at or changed the mother's record (ASHA workers, ANMs, admins), newest first."""
    if not user.mother:
        return {"entries": []}
    rows = db.scalars(select(AuditLog).where(AuditLog.entity == "mother", AuditLog.entity_id == str(user.mother.id),
                                             AuditLog.action.in_(list(VIEWS)), AuditLog.actor_user_id != user.id)
                      .order_by(AuditLog.created_at.desc()).limit(limit)).all()
    out = []
    for r in rows:
        actor = db.get(User, r.actor_user_id) if r.actor_user_id else None
        asha = db.scalar(select(AshaWorker).where(AshaWorker.user_id == actor.id)) if actor else None
        m = user.mother
        role = ("Your ASHA" if asha and asha.id == m.assigned_asha_id else "Your backup ASHA" if asha and asha.id == m.backup_asha_id
                else "ASHA worker" if asha else "Health staff")
        out.append({"who": asha.name if asha else (actor.full_name if actor else "Health staff"), "role": role,
                    "action": VIEWS[r.action][0], "action_hi": VIEWS[r.action][1], "at": r.created_at})
    return {"entries": out}


def _rows(objs) -> list[dict]:
    out = []
    for o in objs:
        d = {c.key: getattr(o, c.key) for c in o.__table__.columns}
        for k in ("user_id", "pin_hash", "password_hash", "attachment_path", "file_path", "voice_note_path"):
            d.pop(k, None)
        out.append(d)
    return out


@router.get("/me/export")
def export_me(db: DB, user: CurrentUser):
    """Right to access (DPDP Act): everything the app stores about her, as one JSON file."""
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse

    from app.database import models as M

    m = user.mother
    data = {"exported_at": utcnow(), "profile": profile(db, user),
            "preferences": {k: v for k, v in (user.preferences or {}).items() if k not in ("asha_requests",)}}
    if m:
        mid = m.id
        q = lambda model: db.scalars(select(model).where(model.mother_id == mid)).all()  # noqa: E731
        data.update(
            mother=_rows([m]), passport=_rows([m.passport] if m.passport else []),
            pregnancy=_rows([m.pregnancy] if m.pregnancy else []), medical_history=_rows([m.medical_history] if m.medical_history else []),
            emergency_contacts=_rows(m.emergency_contacts), reports=_rows(q(M.Report)), report_findings=_rows(q(M.ReportFinding)),
            health_checks=_rows(q(M.AssessmentResult)), visits=_rows(q(M.Visit)), referrals=_rows(q(M.Referral)),
            messages_with_asha=_rows(q(M.Message)), daily_plans=_rows(q(M.CompanionPlan)),
            emergencies=_rows(q(M.EmergencyEvent)),
            conversations=_rows(db.scalars(select(ConversationMessage).where(ConversationMessage.user_id == user.id)).all()),
            access_log=access_log(db, user, limit=200)["entries"])
    audit(db, user.id, "user.export", "user", user.id)
    db.commit()
    return JSONResponse(jsonable_encoder(data), headers={"Content-Disposition": 'attachment; filename="janamdatri-my-data.json"'})


@router.delete("/me", status_code=204)
def delete_me(db: DB, user: CurrentUser):
    """Right to erasure (DPDP Act): deletes the mother's records and anonymises the account."""
    audit(db, user.id, "user.delete", "user", user.id)
    if user.mother:
        for r in db.scalars(select(Report).where(Report.mother_id == user.mother.id)).all():
            delete_file(r.file_path)
        db.delete(user.mother)  # cascades to passport, reports, assessments, messages, plans…
    db.execute(delete(Notification).where(Notification.user_id == user.id))
    db.execute(delete(ConversationMessage).where(ConversationMessage.user_id == user.id))
    user.phone = None
    user.email = None
    user.full_name = None
    user.pin_hash = None
    user.password_hash = None
    user.is_active = False
    user.preferences = {}
    db.commit()


@router.get("")
def list_users(db: DB, _: AdminUser, role: Role | None = None, limit: int = Query(100, le=500), offset: int = 0):
    q = select(User)
    if role:
        q = q.where(User.role == role.value)
    rows = db.scalars(q.order_by(User.created_at.desc()).offset(offset).limit(limit)).all()
    return {"users": [{"id": str(u.id), "role": u.role, "name": u.full_name, "phone": mask_phone(u.phone),
                       "email": u.email, "is_active": u.is_active, "last_login_at": u.last_login_at,
                       "created_at": u.created_at} for u in rows]}


@router.patch("/{user_id}")
def admin_update(user_id: uuid.UUID, body: AdminUserUpdate, db: DB, admin: AdminUser):
    u = db.get(User, user_id)
    if not u:
        raise NotFound("User not found")
    u.is_active = body.is_active
    audit(db, admin.id, "user.set_active", "user", u.id, is_active=body.is_active)
    db.commit()
    return {"id": str(u.id), "is_active": u.is_active}
