"""Automatic mother → ASHA assignment.

Scores every available, verified ASHA by village, sub-centre, pincode, sector and GIS
distance (in whole kilometres), minus a small share for every mother she already looks after,
and a large penalty for a full caseload. The best match becomes the assigned ASHA and the next
best (preferring the same sub-centre) the backup.

Many ASHAs in one place (10–15 is common in a town): equally good matches differ only by their
load, so new mothers go round the ASHAs in turn instead of all going to the first or nearest one,
and backups are shared the same way. A mother always has one ASHA and at most one backup.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.models import AshaWorker, Mother
from app.gis.service import degree_box, haversine_km, mother_location

MAX_DISTANCE_KM = 25
LOAD_PER_MOTHER = 0.5   # match score given up per mother she already looks after (as primary, or as backup when
                        # choosing a backup), so equally good ASHAs take turns


@dataclass
class Candidate:
    asha: AshaWorker
    score: float
    reasons: list[str]
    distance_km: float | None
    caseload: int = 0   # mothers she is the ASHA of
    backups: int = 0    # mothers she is the backup of
    base: float = 0.0   # match quality before load sharing


def _norm(v: str | None) -> str:
    return (v or "").split(",")[0].strip().lower()


def caseload(db: Session, asha_id) -> int:
    return db.scalar(select(func.count()).select_from(Mother).where(Mother.assigned_asha_id == asha_id)) or 0


def _backups(db: Session, asha_id) -> int:
    return db.scalar(select(func.count()).select_from(Mother).where(Mother.backup_asha_id == asha_id)) or 0


def rank_candidates(db: Session, mother: Mother) -> list[Candidate]:
    loc = mother_location(db, mother)
    sub_centre = mother.sub_centre_code or (loc.sub_centre_code if loc else None)
    sector = mother.sector_code or (loc.sector_code if loc else None)
    pincode = mother.pincode or (loc.pincode if loc else None)
    village = _norm(mother.village or (loc.village if loc else None))
    filters = [AshaWorker.pincode == pincode] if pincode else []
    if sub_centre:
        filters.append(AshaWorker.sub_centre_code == sub_centre)
    if sector:
        filters.append(AshaWorker.sector_code == sector)
    # Prototype registry (ASHA_MOCK_REGISTRY): newly self-registered ASHAs are accepted before official verification.
    eligible = AshaWorker.verified.is_(True)
    if settings.asha_mock_registry:
        eligible = eligible | AshaWorker.user_id.isnot(None)  # has logged in at least once
    q = select(AshaWorker).where(eligible, AshaWorker.available.is_(True))
    if loc:  # nearby by box, plus code matches anywhere
        dlat, dlon = degree_box(loc.latitude, MAX_DISTANCE_KM)
        filters.append(AshaWorker.latitude.between(loc.latitude - dlat, loc.latitude + dlat)
                       & AshaWorker.longitude.between(loc.longitude - dlon, loc.longitude + dlon))
    if not filters:
        return []
    q = q.where(or_(*filters))
    out: list[Candidate] = []
    for a in db.scalars(q).all():
        score, reasons = 0.0, []
        served = {_norm(v) for v in (a.villages_served or [])} | {_norm(a.village)}
        if village and village in served:
            score += 50
            reasons.append("village")
        if sub_centre and a.sub_centre_code == sub_centre:
            score += 25
            reasons.append("sub-centre")
        if pincode and a.pincode == pincode:
            score += 20
            reasons.append(f"pincode {pincode}")
        if sector and a.sector_code == sector:
            score += 10
            reasons.append("sector")
        dist = None
        if loc and a.latitude is not None and a.longitude is not None:
            dist = haversine_km(loc.latitude, loc.longitude, a.latitude, a.longitude)
            # Village names and sub-centre codes repeat across India: far away, only the same pincode still counts.
            if dist > MAX_DISTANCE_KM and not (pincode and a.pincode == pincode):
                continue
            score += max(0, 20 - round(dist))  # closer is better, in whole km so neighbours tie and share
            if dist <= 5:
                reasons.append("GIS distance")
        if score <= 0:
            continue
        load, base = caseload(db, a.id), score
        if load >= a.max_caseload:
            base -= 40
        out.append(Candidate(a, base - LOAD_PER_MOTHER * load, reasons, dist, load, _backups(db, a.id), base))
    out.sort(key=lambda c: (-round(c.score, 2), c.caseload, c.asha.name or ""))
    return out


def reason_text(reasons: list[str]) -> str:
    if not reasons:
        return "Matched by nearest available ASHA"
    if len(reasons) == 1:
        return f"Matched by {reasons[0]}"
    return "Matched by " + ", ".join(reasons[:-1]) + " and " + reasons[-1]


def assign_asha(db: Session, mother: Mother, *, force: bool = False) -> Candidate | None:
    if mother.assigned_asha_id and not force:
        return None
    ranked = rank_candidates(db, mother)
    if not ranked:
        return None
    primary = ranked[0]
    mother.assigned_asha_id = primary.asha.id
    mother.assignment_reason = reason_text(primary.reasons)
    mother.backup_asha_id = pick_backup(ranked, primary.asha.id)
    if not mother.sub_centre_code:
        mother.sub_centre_code = primary.asha.sub_centre_code
    if not mother.sector_code:
        mother.sector_code = primary.asha.sector_code
    return primary


def pick_backup(ranked: list[Candidate], primary_id):
    """Best other ASHA, preferring the primary's sub-centre; equally good ones take turns by backup count."""
    others = [c for c in ranked if c.asha.id != primary_id]
    primary = next((c for c in ranked if c.asha.id == primary_id), None)
    pool = [c for c in others if primary and c.asha.sub_centre_code == primary.asha.sub_centre_code] or others
    pool.sort(key=lambda c: (-round(c.base - LOAD_PER_MOTHER * c.backups, 2), c.backups, c.asha.name or ""))
    return pool[0].asha.id if pool else None
