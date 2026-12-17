"""An ASHA's working area from her phone's location, and the map of her mothers.

Setting the area (``POST /asha/me/location``) stores her position, fills village / pincode / district from the
gazetteer or OpenStreetMap, and connects the mothers near her who have no ASHA yet (the usual matching rules:
village, sub-centre, pincode, then distance within ``MAX_DISTANCE_KM``). With several ASHAs in one place it also
shares the mothers fairly: she takes over new mothers from an ASHA with clearly more (never a mother who already
chatted with or was visited by her ASHA), and becomes the backup of nearby mothers who have none.
"""
from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.asha.assignment import MAX_DISTANCE_KM, assign_asha, caseload, pick_backup, rank_candidates, reason_text
from app.asha.service import mother_row, mothers_for_asha_query
from app.core.enums import NotificationType
from app.database.models import AshaWorker, Message, Mother, Visit
from app.gis.service import degree_box, haversine_km, mother_location, nearby_facilities, resolve_location
from app.notifications.service import notify

UNASSIGNED_SCAN = 300  # mothers without an ASHA looked at per update (nearest first by box, then by pincode)


def area_of(asha: AshaWorker) -> dict:
    place = ", ".join(x for i, x in enumerate([asha.village, asha.district, asha.state])
                      if x and x not in [asha.village, asha.district, asha.state][:i])
    return {"has_location": asha.latitude is not None and asha.longitude is not None, "place": place or None,
            "village": asha.village, "pincode": asha.pincode, "district": asha.district,
            "latitude": asha.latitude, "longitude": asha.longitude, "villages_served": asha.villages_served or []}


def _has_history(db: Session, mother_id, asha_id) -> bool:
    """She already chatted with or was visited by this ASHA: keep that relationship."""
    return bool(db.scalar(select(Message.id).where(Message.mother_id == mother_id, Message.asha_id == asha_id).limit(1))
                or db.scalar(select(Visit.id).where(Visit.mother_id == mother_id, Visit.asha_id == asha_id).limit(1)))


def set_area(db: Session, asha: AshaWorker, lat: float, lon: float) -> dict:
    loc = resolve_location(db, lat=lat, lon=lon)
    moved = asha.latitude is None or haversine_km(asha.latitude, asha.longitude, lat, lon) > MAX_DISTANCE_KM
    asha.latitude, asha.longitude = lat, lon
    if loc:
        # A new place replaces the old names; nearby, a missing name keeps the old one.
        for field in ("village", "pincode", "district", "state"):
            value = getattr(loc, field)
            if value or moved:
                setattr(asha, field, value)
        if moved:
            asha.villages_served = []
        if loc.village and loc.village.lower() not in {v.lower() for v in asha.villages_served or []}:
            asha.villages_served = [*(asha.villages_served or []), loc.village]
    db.flush()

    dlat, dlon = degree_box(lat, MAX_DISTANCE_KM)
    near = or_(Mother.latitude.between(lat - dlat, lat + dlat) & Mother.longitude.between(lon - dlon, lon + dlon),
               Mother.latitude.is_(None))
    def close(m: Mother) -> bool:
        ml = mother_location(db, m)
        return bool(ml) and haversine_km(lat, lon, ml.latitude, ml.longitude) <= MAX_DISTANCE_KM

    connected, backup_for = [], []
    for m in db.scalars(select(Mother).where(Mother.assigned_asha_id.is_(None), near).limit(UNASSIGNED_SCAN)).all():
        if not close(m):
            continue
        assign_asha(db, m)
        if m.assigned_asha_id == asha.id:
            connected.append(m.name or "Mother")
        elif m.backup_asha_id == asha.id:
            backup_for.append(m.name or "Mother")

    # Fair share: an ASHA who joins later takes over new mothers (no chat or visit with their ASHA yet) from an
    # ASHA nearby who has clearly more mothers, when the ranking now puts her first. Their old ASHA stays as backup.
    for m in db.scalars(select(Mother).where(Mother.assigned_asha_id.isnot(None), Mother.assigned_asha_id != asha.id,
                                             near).order_by(Mother.created_at.desc()).limit(UNASSIGNED_SCAN)).all():
        cur = m.assigned_asha_id
        if (m.registered_by_asha_id == cur or caseload(db, cur) - caseload(db, asha.id) < 2 or not close(m)
                or _has_history(db, m.id, cur)):
            continue
        ranked = rank_candidates(db, m)
        if not ranked or ranked[0].asha.id != asha.id:
            continue
        m.assigned_asha_id, m.backup_asha_id = asha.id, cur
        m.assignment_reason = reason_text(ranked[0].reasons) + " (mothers shared fairly among nearby ASHAs)"
        db.flush()
        connected.append(m.name or "Mother")
        if m.user_id:
            old = db.get(AshaWorker, cur)
            notify(db, m.user_id, NotificationType.ASHA_MESSAGE, "Your ASHA worker",
                   f"{asha.name} is now your ASHA worker. {old.name if old else 'Your earlier ASHA'} stays as your backup ASHA.",
                   data={"kind": "asha_changed"})

    # Backups: nearby mothers whose ASHA has no backup get the best-ranked other ASHA (shared the same fair way).
    for m in db.scalars(select(Mother).where(Mother.assigned_asha_id.isnot(None), Mother.backup_asha_id.is_(None),
                                             near).limit(UNASSIGNED_SCAN)).all():
        if not close(m):
            continue
        m.backup_asha_id = pick_backup(rank_candidates(db, m), m.assigned_asha_id)
        db.flush()
        if m.backup_asha_id == asha.id:
            backup_for.append(m.name or "Mother")
    db.commit()
    return {"area": area_of(asha), "newly_connected": len(connected), "names": connected[:10],
            "backup_for": len(backup_for), "backup_names": backup_for[:10]}


def map_data(db: Session, asha: AshaWorker) -> dict:
    """Her mothers with a map position (exact from the passport, or approximate from village / pincode)."""
    mothers = []
    for m in db.scalars(mothers_for_asha_query(asha)).all():
        loc = mother_location(db, m)
        if not loc:
            continue
        row = mother_row(db, m, asha)
        row.update(latitude=loc.latitude, longitude=loc.longitude, approximate=loc.source != "passport",
                   distance_km=round(haversine_km(asha.latitude, asha.longitude, loc.latitude, loc.longitude), 1)
                   if asha.latitude is not None else None)
        mothers.append(row)
    facilities = []
    if asha.latitude is not None:
        loc = resolve_location(db, lat=asha.latitude, lon=asha.longitude)
        if loc:
            facilities = [{"name": f["name"], "type": f["type"], "latitude": f["latitude"], "longitude": f["longitude"]}
                          for f in nearby_facilities(db, loc, types=["PHC", "CHC", "DH"], radius_km=30, limit=6)
                          if f.get("latitude") is not None]
    return {"area": area_of(asha), "mothers": mothers, "facilities": facilities}
