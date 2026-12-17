from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, File, Form, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.ai.whisper import get_whisper
from app.api.deps import DB, CurrentPrincipal, get_current_asha, get_current_mother
from app.asha import consent
from app.core.enums import MessageType
from app.core.exceptions import Forbidden, NotFound, ValidationFailed
from app.core.pregnancy import gestational_week
from app.core.storage import AUDIO_TYPES, IMAGE_TYPES, absolute_path, save_upload
from app.database.models import AshaWorker, Message, Mother
from app.messaging import service
from app.passport.service import asha_brief

router = APIRouter(prefix="/messages", tags=["Mother ↔ ASHA Messaging"])


class SendIn(BaseModel):
    mother_id: uuid.UUID | None = Field(None, description="Required for ASHA workers")
    asha_id: uuid.UUID | None = Field(None, description="Mothers: which of her ASHA workers (default: her ASHA)")
    body: str | None = Field(None, max_length=4000)
    message_type: MessageType = MessageType.TEXT
    report_id: uuid.UUID | None = None
    referral_id: uuid.UUID | None = None
    quick_action: str | None = Field(None, description=f"One of {list(service.QUICK_ACTIONS)}")


class LocationIn(BaseModel):
    mother_id: uuid.UUID | None = None
    asha_id: uuid.UUID | None = None
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    label: str | None = Field(None, max_length=200)


class CallIn(BaseModel):
    mother_id: uuid.UUID | None = None
    asha_id: uuid.UUID | None = None


@router.get("/quick-actions")
def quick_actions():
    return [{"code": k, "label": en, "label_hi": hi} for k, (en, hi) in service.QUICK_ACTIONS.items()]


@router.post("/send", status_code=status.HTTP_201_CREATED)
def send(body: SendIn, db: DB, p: CurrentPrincipal):
    mother, asha = service.conversation(db, p, body.mother_id, body.asha_id)
    mtype = body.message_type
    if body.report_id and mtype == MessageType.TEXT:
        mtype = MessageType.REPORT
    if body.referral_id and mtype == MessageType.TEXT:
        mtype = MessageType.REFERRAL
    if mtype in (MessageType.VOICE, MessageType.IMAGE, MessageType.LOCATION, MessageType.SYSTEM):
        raise ValidationFailed("Use /messages/voice, /messages/image or /messages/location for this type")
    if not (body.body or body.report_id or body.referral_id or body.quick_action):
        raise ValidationFailed("Message is empty", code="empty_message")
    m = service.send(db, p, mother, asha, message_type=mtype, body=body.body, report_id=body.report_id,
                     referral_id=body.referral_id, quick_action=body.quick_action)
    db.commit()
    return service.message_dict(m, p.role)


@router.post("/voice", status_code=status.HTTP_201_CREATED)
async def voice(db: DB, p: CurrentPrincipal, file: UploadFile = File(...), mother_id: uuid.UUID | None = Form(None),
                duration_seconds: float | None = Form(None), transcribe: bool = Form(True),
                asha_id: uuid.UUID | None = Form(None)):
    mother, asha = service.conversation(db, p, mother_id, asha_id)
    rel, _, ctype = await save_upload(file, f"messages/{mother.id}", AUDIO_TYPES)
    transcript = None
    if transcribe:
        t = get_whisper().transcribe(absolute_path(rel), language=mother.language)
        transcript = t.text or None
        duration_seconds = duration_seconds or t.duration_seconds
    m = service.send(db, p, mother, asha, message_type=MessageType.VOICE, attachment_path=rel,
                     attachment_content_type=ctype, duration_seconds=duration_seconds, transcript=transcript)
    db.commit()
    return service.message_dict(m, p.role)


@router.post("/image", status_code=status.HTTP_201_CREATED)
async def image(db: DB, p: CurrentPrincipal, file: UploadFile = File(...), mother_id: uuid.UUID | None = Form(None),
                caption: str | None = Form(None), asha_id: uuid.UUID | None = Form(None)):
    mother, asha = service.conversation(db, p, mother_id, asha_id)
    rel, _, ctype = await save_upload(file, f"messages/{mother.id}", IMAGE_TYPES)
    m = service.send(db, p, mother, asha, message_type=MessageType.IMAGE, body=caption, attachment_path=rel,
                     attachment_content_type=ctype)
    db.commit()
    return service.message_dict(m, p.role)


@router.post("/location", status_code=status.HTTP_201_CREATED)
def location(body: LocationIn, db: DB, p: CurrentPrincipal):
    mother, asha = service.conversation(db, p, body.mother_id, body.asha_id)
    m = service.send(db, p, mother, asha, message_type=MessageType.LOCATION, body=body.label or "Shared location",
                     latitude=body.latitude, longitude=body.longitude)
    db.commit()
    return service.message_dict(m, p.role)


@router.get("/history")
def history(db: DB, p: CurrentPrincipal, mother_id: uuid.UUID | None = Query(None),
            before: datetime | None = None, limit: int = Query(50, le=200), asha_id: uuid.UUID | None = Query(None)):
    mother, asha = service.conversation(db, p, mother_id, asha_id)
    rows = service.history(db, p, mother, asha, limit, before)
    counterpart = ({**asha_brief(asha), "presence": service.presence(asha), "phone": "hidden"} if p.role == "mother"
                   else {"mother_id": str(mother.id), "name": mother.name, "phone": "hidden"})
    return {"counterpart": counterpart, "messages": [service.message_dict(m, p.role) for m in rows]}


@router.get("/conversations")
def conversations(db: DB, p: CurrentPrincipal):
    """Inbox. ASHA: every mother she looks after, with the last message and unread count (unread first, then
    latest, then mothers she has not chatted with yet, so she can start a conversation). Mother: her ASHA and her
    backup ASHA, each a separate thread."""
    if p.role == "mother":
        mother = get_current_mother(db, p)
        rows = []
        core = service.team(mother)
        for i, aid in enumerate(service.team(mother, db)):
            a = db.get(AshaWorker, aid)
            last = db.scalar(select(Message).where(Message.mother_id == mother.id, Message.asha_id == aid)
                             .order_by(Message.created_at.desc()))
            rows.append({"asha_id": str(aid), "name": a.name,
                         "role": ("primary" if i == 0 else "backup") if aid in core else "sos",
                         "access_until": None if aid in core else consent.responder_access(db, a, mother),
                         "presence": service.presence(a), "sub_centre": a.sub_centre_name or a.sub_centre_code,
                         "last_message": service.message_dict(last, "mother") if last else None,
                         "unread": service.unread_count(db, mother.id, aid, "mother") if last else 0})
        return {"conversations": rows, "unread_total": sum(r["unread"] for r in rows)}
    asha = get_current_asha(db, p)
    mothers = db.scalars(select(Mother).where((Mother.assigned_asha_id == asha.id) | (Mother.backup_asha_id == asha.id))).all()
    out = []
    for mo in mothers:
        last = db.scalar(select(Message).where(Message.mother_id == mo.id, Message.asha_id == asha.id)
                         .order_by(Message.created_at.desc()))
        week = gestational_week(mo.pregnancy.lmp) if mo.pregnancy and mo.pregnancy.lmp else None
        out.append({"mother_id": str(mo.id), "name": mo.name, "village": mo.village, "week": week,
                    "has_app": mo.user_id is not None, "is_backup": mo.assigned_asha_id != asha.id,
                    "last_message": service.message_dict(last, "asha") if last else None,
                    "unread": service.unread_count(db, mo.id, asha.id, "asha") if last else 0})
    out.sort(key=lambda c: (-c["unread"], c["last_message"] is None,
                            -(c["last_message"]["created_at"].timestamp() if c["last_message"] else 0), (c["name"] or "").lower()))
    return {"conversations": out, "unread_total": sum(c["unread"] for c in out)}


@router.post("/call")
def call(body: CallIn, db: DB, p: CurrentPrincipal):
    """Secure, number-masked call through the relay."""
    mother, asha = service.conversation(db, p, body.mother_id, body.asha_id)
    return service.start_relay_call(db, p, mother, asha)


@router.get("/{message_id}/attachment")
def attachment(message_id: uuid.UUID, db: DB, p: CurrentPrincipal):
    m = db.get(Message, message_id)
    if not m or not m.attachment_path:
        raise NotFound("Attachment not found")
    mother, asha = service.conversation(db, p, m.mother_id, m.asha_id if p.role == "mother" else None)
    if m.mother_id != mother.id or m.asha_id != asha.id:
        raise Forbidden("Not your conversation")
    return FileResponse(absolute_path(m.attachment_path), media_type=m.attachment_content_type)
