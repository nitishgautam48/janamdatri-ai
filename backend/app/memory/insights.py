"""Personal insights from a mother's own records: what is going well, what needs attention, what is coming up.

Rules only, computed on the server from her data (reports, visits, health checks, daily plan, chats, Talk To Me
check-ins); nothing is sent anywhere and nothing is a diagnosis. Each insight says why it was shown and what to do.
Thresholds follow WHO / MoHFW guidance (Hb < 11 anaemia, < 7 severe; BP ≥ 140/90 high, ≥ 160/110 severe) and the
IOM weight-gain ranges by pre-pregnancy BMI.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.pregnancy import gestational_week
from app.database.models import CompanionPlan, ConversationMessage, EmotionalSession, Mother, ReportFinding, Visit
from app.memory.extract import SYMPTOMS

LEVEL_ORDER = {"urgent": 0, "attention": 1, "good": 2, "info": 3}
# IOM 2009: kg per week in the 2nd and 3rd trimester by pre-pregnancy BMI
WEEKLY_GAIN = [(18.5, (0.44, 0.58)), (25.0, (0.35, 0.50)), (30.0, (0.23, 0.33)), (99.0, (0.17, 0.27))]
ANC_BY_WEEK = [12, 26, 34, 36]  # MoHFW: four ANC check-ups by these weeks
_SYM = {k: re.compile(p, re.I) for k, (p, _, _) in SYMPTOMS.items()}


def _i(key, level, icon, title, title_hi, text, text_hi, why, why_hi, action=None) -> dict:
    return {"id": key, "level": level, "icon": icon, "title": title, "title_hi": title_hi, "text": text, "text_hi": text_hi,
            "why": why, "why_hi": why_hi, "action": action}


def _act(kind: str) -> dict:
    return {"assess": {"type": "assess", "label": "Health check", "label_hi": "हेल्थ चेक"},
            "asha": {"type": "asha", "label": "Tell my ASHA", "label_hi": "आशा दीदी को बताएँ"},
            "companion": {"type": "companion", "label": "Today's plan", "label_hi": "आज की योजना"},
            "talk": {"type": "talk", "label": "Talk To Me", "label_hi": "बात करें"},
            "reports": {"type": "reports", "label": "My reports", "label_hi": "मेरी रिपोर्ट"},
            "assistant": {"type": "assistant", "label": "Ask the assistant", "label_hi": "सहायक से पूछें"},
            "nearby": {"type": "nearby", "label": "Nearby care", "label_hi": "नज़दीकी अस्पताल"}}[kind]


def _d(dt) -> date:
    return dt.date() if isinstance(dt, datetime) else dt


def _fmt(d: date) -> str:
    return d.strftime("%d %b").lstrip("0")


def _series(db: Session, m: Mother, since: date) -> tuple[list, list, list]:
    """(Hb, BP, weight) readings from reports and visits since a date, oldest first: (date, value[, value2])."""
    hb, bp, wt = [], [], []
    for f in db.scalars(select(ReportFinding).where(ReportFinding.mother_id == m.id, ReportFinding.valid.is_(True),
                                                    ReportFinding.code.in_(["hemoglobin", "bp"]))):
        when = f.observed_on or _d(f.created_at)
        if when < since or f.value_num is None:
            continue
        if f.code == "hemoglobin":
            hb.append((when, f.value_num))
        else:
            bp.append((when, int(f.value_num), int(f.value_num2 or 0)))
    for v in db.scalars(select(Visit).where(Visit.mother_id == m.id)):
        when = _d(v.visit_date)
        if when < since:
            continue
        if v.hemoglobin is not None:
            hb.append((when, v.hemoglobin))
        if v.bp_systolic:
            bp.append((when, v.bp_systolic, v.bp_diastolic or 0))
        if v.weight_kg:
            wt.append((when, v.weight_kg))
    return sorted(hb), sorted(bp), sorted(wt)


def build(db: Session, m: Mother, today: date | None = None) -> list[dict]:
    today = today or date.today()
    out: list[dict] = []
    preg = m.pregnancy
    delivered = bool(preg and preg.delivery_date)
    week = gestational_week(preg.lmp, today) if preg and preg.lmp and not delivered else None
    hb, bp, wt = _series(db, m, today - timedelta(days=180))

    # Haemoglobin: level and direction
    if hb:
        (d1, v1) = hb[-1]
        prev = next(((d, v) for d, v in reversed(hb[:-1]) if (d1 - d).days >= 7), None)
        if v1 < 7:
            out.append(_i("hb", "urgent", "icon-droplet", f"Haemoglobin is very low ({v1:g})", f"हीमोग्लोबिन बहुत कम ({v1:g})",
                          "Please see a doctor at the PHC/CHC within a day or two; severe anaemia needs treatment, not only diet.",
                          "एक-दो दिन में PHC/CHC पर डॉक्टर को दिखाएँ; गंभीर खून की कमी में इलाज ज़रूरी है, सिर्फ़ खाना काफ़ी नहीं।",
                          f"Latest value {v1:g} g/dL on {_fmt(d1)}; below 7 is severe anaemia.",
                          f"{_fmt(d1)} को {v1:g} g/dL; 7 से कम गंभीर खून की कमी है।", _act("nearby")))
        elif prev and v1 - prev[1] >= 0.5:
            good = v1 >= 11
            out.append(_i("hb", "good" if good else "attention", "icon-trending-up",
                          f"Haemoglobin is rising: {prev[1]:g} → {v1:g}", f"हीमोग्लोबिन बढ़ रहा है: {prev[1]:g} → {v1:g}",
                          "Your iron tablets and food are working. Keep going every day."
                          + ("" if good else " It is still below 11, so don't stop now."),
                          "आयरन की गोली और खाना असर कर रहे हैं। रोज़ जारी रखें।" + ("" if good else " अभी भी 11 से कम है, इसलिए अभी न रोकें।"),
                          f"{_fmt(prev[0])}: {prev[1]:g} · {_fmt(d1)}: {v1:g} g/dL.", f"{_fmt(prev[0])}: {prev[1]:g} · {_fmt(d1)}: {v1:g} g/dL।",
                          None if good else _act("companion")))
        elif prev and prev[1] - v1 >= 0.5:
            out.append(_i("hb", "attention", "icon-trending-down", f"Haemoglobin has dropped: {prev[1]:g} → {v1:g}",
                          f"हीमोग्लोबिन घटा है: {prev[1]:g} → {v1:g}",
                          "Take the iron tablet every day (with lemon water, not tea) and tell your ASHA.",
                          "आयरन की गोली रोज़ लें (नींबू पानी से, चाय से नहीं) और आशा दीदी को बताएँ।",
                          f"{_fmt(prev[0])}: {prev[1]:g} · {_fmt(d1)}: {v1:g} g/dL.", f"{_fmt(prev[0])}: {prev[1]:g} · {_fmt(d1)}: {v1:g} g/dL।",
                          _act("asha")))
        elif v1 < 11:
            out.append(_i("hb", "attention", "icon-droplet", f"Haemoglobin is low ({v1:g})", f"हीमोग्लोबिन कम है ({v1:g})",
                          "Iron tablet daily after a meal, and iron-rich food: palak, chana, gud, til. Get it rechecked in a month.",
                          "रोज़ खाने के बाद आयरन की गोली, और आयरन वाला खाना: पालक, चना, गुड़, तिल। एक महीने में फिर जाँच कराएँ।",
                          f"{v1:g} g/dL on {_fmt(d1)}; 11 and above is normal in pregnancy.",
                          f"{_fmt(d1)} को {v1:g} g/dL; गर्भावस्था में 11 या ज़्यादा सामान्य है।",
                          _act("companion")))

    # Blood pressure
    if bp:
        d1, s1, di1 = bp[-1]
        if s1 >= 160 or di1 >= 110:
            out.append(_i("bp", "urgent", "icon-heart-pulse", f"BP is very high ({s1}/{di1})", f"BP बहुत ज़्यादा ({s1}/{di1})",
                          "Go to a hospital today, especially with headache, blurred vision or swelling.",
                          "आज ही अस्पताल जाएँ, ख़ासकर सिरदर्द, धुंधला दिखने या सूजन के साथ।",
                          f"{s1}/{di1} on {_fmt(d1)}; 160/110 or more is severe.",
                          f"{_fmt(d1)} को {s1}/{di1}; 160/110 या ज़्यादा गंभीर है।", _act("nearby")))
        elif s1 >= 140 or di1 >= 90:
            out.append(_i("bp", "attention", "icon-heart-pulse", f"BP is high ({s1}/{di1})", f"BP ज़्यादा है ({s1}/{di1})",
                          "Get your BP checked again this week and tell your ASHA; less salt, rest on your left side.",
                          "इस हफ़्ते फिर BP जाँच कराएँ और आशा दीदी को बताएँ; नमक कम, बाईं करवट आराम।",
                          f"{s1}/{di1} on {_fmt(d1)}; 140/90 or more is high in pregnancy.",
                          f"{_fmt(d1)} को {s1}/{di1}; गर्भावस्था में 140/90 या ज़्यादा, ज़्यादा माना जाता है।",
                          _act("asha")))
        elif len(bp) >= 2 and s1 - bp[-2][1] >= 15 and s1 >= 125:
            out.append(_i("bp", "attention", "icon-trending-up", f"BP is going up: {bp[-2][1]}/{bp[-2][2]} → {s1}/{di1}",
                          f"BP बढ़ रहा है: {bp[-2][1]}/{bp[-2][2]} → {s1}/{di1}", "Still normal, but get it checked again at your next visit.",
                          "अभी सामान्य है, पर अगली विज़िट में फिर जँचवाएँ।", f"Last two readings: {_fmt(bp[-2][0])} and {_fmt(d1)}.",
                          f"पिछली दो जाँच: {_fmt(bp[-2][0])} और {_fmt(d1)}।"))

    # Weight gain for her week (needs pre-pregnancy weight, height and a weight from a visit)
    pp = m.passport
    if week and week > 14 and wt and pp and pp.pre_pregnancy_weight_kg and pp.height_cm:
        bmi = pp.pre_pregnancy_weight_kg / (pp.height_cm / 100) ** 2
        lo_rate, hi_rate = next(r for top, r in WEEKLY_GAIN if bmi < top)
        lo, hi = 0.5 + lo_rate * (week - 13), 2.0 + hi_rate * (week - 13)
        gain = wt[-1][1] - pp.pre_pregnancy_weight_kg
        if gain < lo - 1:
            out.append(_i("weight", "attention", "icon-scale", "You are gaining weight slowly", "वज़न धीरे बढ़ रहा है",
                          "Add one more small meal a day: dal, roti with ghee, peanuts, banana, milk or curd.",
                          "रोज़ एक छोटा भोजन और जोड़ें: दाल, घी वाली रोटी, मूंगफली, केला, दूध या दही।",
                          f"Gained {gain:.1f} kg by week {week}; about {lo:.0f}–{hi:.0f} kg is expected for you.",
                          f"हफ़्ता {week} तक {gain:.1f} किलो बढ़ा; आपके लिए लगभग {lo:.0f}–{hi:.0f} किलो अपेक्षित है।", _act("companion")))
        elif gain > hi + 1:
            out.append(_i("weight", "attention", "icon-scale", "You are gaining weight quickly", "वज़न तेज़ी से बढ़ रहा है",
                          "Fewer fried and sweet foods, a daily walk, and ask your ASHA to check your BP and sugar.",
                          "तला-मीठा कम, रोज़ टहलना, और आशा दीदी से BP और शुगर जँचवाएँ।",
                          f"Gained {gain:.1f} kg by week {week}; about {lo:.0f}–{hi:.0f} kg is expected for you.",
                          f"हफ़्ता {week} तक {gain:.1f} किलो बढ़ा; आपके लिए लगभग {lo:.0f}–{hi:.0f} किलो अपेक्षित है।", _act("asha")))
        else:
            out.append(_i("weight", "good", "icon-scale", "Your weight gain is on track", "आपका वज़न सही बढ़ रहा है",
                          "Keep eating well and walking every day.", "अच्छा खाती रहें और रोज़ टहलें।",
                          f"Gained {gain:.1f} kg by week {week}; about {lo:.0f}–{hi:.0f} kg is expected.",
                          f"हफ़्ता {week} तक {gain:.1f} किलो; लगभग {lo:.0f}–{hi:.0f} किलो अपेक्षित।"))

    # Iron tablet and water habits over the last 7 days of her daily plan
    plans = db.scalars(select(CompanionPlan).where(CompanionPlan.mother_id == m.id,
                                                   CompanionPlan.plan_date >= today - timedelta(days=7),
                                                   CompanionPlan.plan_date < today)).all()
    if len(plans) >= 3:
        iron = [p for p in plans if any(t.get("id") == "goal-iron" for t in p.tasks or [])]
        taken = sum(1 for p in iron for t in p.tasks if t.get("id") == "goal-iron" and t.get("done"))
        if iron:
            if taken >= len(iron) - 1:
                out.append(_i("iron", "good", "icon-pill", f"Iron tablet on {taken} of {len(iron)} days", f"{len(iron)} में से {taken} दिन आयरन की गोली",
                              "Wonderful, this is what keeps your blood strong for you and your baby.",
                              "बहुत अच्छा, इसी से आपका और बच्चे का खून मज़बूत रहता है।", "Ticked in your daily plan in the last week.",
                              "पिछले हफ़्ते आपकी रोज़ की योजना में टिक किया।"))
            elif taken <= len(iron) // 2:
                out.append(_i("iron", "attention", "icon-pill", f"Iron tablet on only {taken} of {len(iron)} days",
                              f"{len(iron)} में से सिर्फ़ {taken} दिन आयरन की गोली",
                              "Try taking it at the same time every day after lunch, with lemon water. If it upsets your stomach, tell your ASHA.",
                              "रोज़ एक ही समय दोपहर के खाने के बाद नींबू पानी से लें। पेट ख़राब हो तो आशा दीदी को बताएँ।",
                              "Ticked in your daily plan in the last week.", "पिछले हफ़्ते आपकी रोज़ की योजना में टिक किया।", _act("companion")))
        avg = sum(p.hydration_count or 0 for p in plans) / len(plans)
        goal = max((p.hydration_goal or 8) for p in plans)
        if avg < goal * 0.6:
            out.append(_i("water", "attention", "icon-glass-water", f"About {avg:.0f} glasses of water a day", f"रोज़ लगभग {avg:.0f} गिलास पानी",
                          f"Aim for {goal}: keep a bottle near you and drink a glass after every task.",
                          f"{goal} गिलास का लक्ष्य रखें: पास में बोतल रखें और हर काम के बाद एक गिलास पिएँ।",
                          f"Average of the last {len(plans)} days in your plan.", f"आपकी योजना के पिछले {len(plans)} दिनों का औसत।", _act("companion")))

    # Symptoms she keeps mentioning (assistant chats, last 14 days)
    two_weeks = datetime.combine(today - timedelta(days=14), datetime.min.time()).astimezone()
    msgs = db.scalars(select(ConversationMessage).where(ConversationMessage.mother_id == m.id, ConversationMessage.role == "user",
                                                        ConversationMessage.channel == "assistant",
                                                        ConversationMessage.created_at >= two_weeks)).all()
    days: dict[str, set] = {}
    for c in msgs:
        for code, rx in _SYM.items():
            if rx.search(c.content or ""):
                days.setdefault(code, set()).add(_d(c.created_at))
    for code, ds in sorted(days.items(), key=lambda kv: -len(kv[1])):
        if len(ds) < 2 or code in ("bleeding", "less_movement", "blurred_vision"):
            continue  # danger signs are handled at once in the chat, not as a pattern
        _, en, hi = SYMPTOMS[code]
        bp_hint = code in ("headache", "swelling")
        out.append(_i(f"symptom:{code}", "attention", "icon-repeat", f"{en} keeps coming back", f"{hi} बार-बार हो रहा है",
                      ("Headache or swelling that keeps coming back can be a sign of high BP: get your BP checked this week."
                       if bp_hint else "Do a quick health check and tell your ASHA, so she can see what is causing it."),
                      ("बार-बार सिरदर्द या सूजन BP बढ़ने का संकेत हो सकता है: इस हफ़्ते BP जँचवाएँ।"
                       if bp_hint else "एक छोटा हेल्थ चेक करें और आशा दीदी को बताएँ, ताकि वे कारण देख सकें।"),
                      f"You mentioned it on {len(ds)} days in the last 2 weeks.", f"पिछले 2 हफ़्तों में {len(ds)} दिन बताया।", _act("assess")))
        if len([i for i in out if i["id"].startswith("symptom:")]) >= 2:
            break

    # Mood (Talk To Me): only gentle support, never a label
    sessions = db.scalars(select(EmotionalSession).where(EmotionalSession.mother_id == m.id,
                                                         EmotionalSession.created_at >= two_weeks)).all()
    low = [s for s in sessions if s.concern_level in ("elevated", "high") or s.mood_checkin in ("low", "sad", "worried")]
    if len(low) >= 2:
        out.append(_i("mood", "attention", "icon-heart-handshake", "You've had some hard days", "कुछ दिन मुश्किल रहे हैं",
                      "That is common in pregnancy and you don't have to carry it alone. Talk to someone you trust, or call Tele-MANAS 14416 (free).",
                      "गर्भावस्था में ऐसा होना आम है, और आपको अकेले नहीं सहना है। किसी भरोसेमंद से बात करें, या Tele-MANAS 14416 (मुफ़्त) पर कॉल करें।",
                      f"From your Talk To Me check-ins on {len(low)} days in the last 2 weeks (private to you).",
                      f"पिछले 2 हफ़्तों में {len(low)} दिन की 'बात करें' चेक-इन से (सिर्फ़ आपके लिए)।", _act("talk")))

    # ANC check-ups
    if preg and week:
        due_by_now = sum(1 for w in ANC_BY_WEEK if week >= w)
        done = preg.anc_visits_completed or 0
        nxt = preg.next_anc_date
        if nxt and nxt < today:
            out.append(_i("anc", "attention", "icon-calendar-x", "Your ANC check-up is overdue", "आपकी ANC जाँच की तारीख निकल गई",
                          "Please go to your PHC or ask your ASHA for the next check-up day.", "PHC जाएँ या आशा दीदी से अगली जाँच का दिन पूछें।",
                          f"It was due on {_fmt(nxt)}.", f"{_fmt(nxt)} को होनी थी।", _act("asha")))
        elif done < due_by_now:
            out.append(_i("anc", "attention", "icon-calendar-check", f"{done} of {due_by_now} ANC check-ups so far",
                          f"अब तक {due_by_now} में से {done} ANC जाँच", "Each check-up catches problems early. Ask your ASHA to book the next one.",
                          "हर जाँच से परेशानी जल्दी पकड़ में आती है। अगली जाँच के लिए आशा दीदी से कहें।",
                          f"By week {week}, {due_by_now} check-ups are recommended (MoHFW).",
                          f"हफ़्ता {week} तक {due_by_now} जाँच की सलाह है (MoHFW)।", _act("asha")))
        elif nxt and (nxt - today).days <= 7:
            out.append(_i("anc", "info", "icon-calendar-days", f"ANC check-up on {_fmt(nxt)}", f"{_fmt(nxt)} को ANC जाँच",
                          "Take your Health Passport, reports and the iron tablet strip with you.",
                          "हेल्थ पासपोर्ट, रिपोर्ट और आयरन की गोली का पत्ता साथ ले जाएँ।",
                          "From your pregnancy record.", "आपके गर्भावस्था रिकॉर्ड से।"))

    # What is coming up this week of pregnancy
    if week:
        if 24 <= week <= 28:
            out.append(_i("ogtt", "info", "icon-flask-conical", "Sugar test time (weeks 24–28)", "शुगर जाँच का समय (हफ़्ता 24–28)",
                          "Ask for the glucose (OGTT) test at your next check-up; it is free at government facilities.",
                          "अगली जाँच में ग्लूकोज़ (OGTT) जाँच के लिए कहें; सरकारी अस्पताल में मुफ़्त है।",
                          f"You are in week {week}.", f"आप हफ़्ता {week} में हैं।"))
        elif week >= 36:
            out.append(_i("birth_plan", "info", "icon-luggage", "Get ready for the birth", "जन्म की तैयारी करें",
                          "Keep a bag ready, save the 108/102 numbers, decide the hospital and arrange transport and money.",
                          "एक बैग तैयार रखें, 108/102 नंबर सेव करें, अस्पताल तय करें और गाड़ी व पैसे का इंतज़ाम रखें।",
                          f"You are in week {week}.", f"आप हफ़्ता {week} में हैं।", _act("nearby")))
    out.sort(key=lambda i: LEVEL_ORDER[i["level"]])
    return out
