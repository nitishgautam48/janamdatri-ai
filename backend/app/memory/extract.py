"""Facts worth remembering in what a mother writes (English, Hindi, Hinglish). Rules only: predictable and explainable.

``command`` reads "remember …" / "forget …"; ``facts`` finds food habits, allergies, symptoms, worries and help at
home. Each fact has a stable ``key`` so telling the same thing again refreshes it instead of adding a duplicate.
"""
from __future__ import annotations

import re

SYMPTOMS = {  # code: (pattern, English, Hindi)
    "dizziness": (r"dizz|chakkar|चक्कर|faint|behosh", "Dizziness", "चक्कर आना"),
    "headache": (r"headache|head ache|sir ?dard|sar ?dard|सिर ?दर्द|सिरदर्द", "Headache", "सिरदर्द"),
    "swelling": (r"swell|sujan|soojan|सूजन", "Swelling", "सूजन"),
    "nausea": (r"nause|vomit|ulti|उल्टी|जी मिचल|ji michla", "Nausea or vomiting", "जी मिचलाना या उल्टी"),
    "back_pain": (r"back ?pain|kamar ?dard|कमर ?दर्द", "Back pain", "कमर दर्द"),
    "tiredness": (r"tired|weak|thakan|thak gayi|kamzor|थकान|कमज़ोर|कमजोर", "Tiredness or weakness", "थकान या कमज़ोरी"),
    "sleep": (r"can'?t sleep|cannot sleep|no sleep|insomnia|neend nahi|नींद नहीं", "Trouble sleeping", "नींद न आना"),
    "acidity": (r"acidity|heartburn|gas|jalan|सीने में जलन|एसिडिटी", "Acidity or heartburn", "एसिडिटी या सीने में जलन"),
    "constipation": (r"constipat|kabz|कब्ज", "Constipation", "कब्ज"),
    "cramps": (r"cramp|aenthan|ऐंठन", "Cramps", "ऐंठन"),
    "breathless": (r"breathless|short of breath|saans|सांस|साँस", "Breathlessness", "साँस फूलना"),
    "blurred_vision": (r"blur|dhundhla|धुंधला", "Blurred vision", "धुंधला दिखना"),
    "less_movement": (r"(baby|bachch?a|बच्चा).{0,25}(not moving|less|kam|कम)|movement.{0,10}(less|kam)|हलचल कम", "Baby moving less", "बच्चे की हलचल कम"),
    "bleeding": (r"bleed|khoon aa|खून आ|spotting", "Bleeding or spotting", "खून आना"),
}
_SYM = {k: re.compile(p, re.I) for k, (p, _, _) in SYMPTOMS.items()}
_NEG = re.compile(r"\b(no|not|nahi|nahin|bina)\b|नहीं|ना ", re.I)

_VEG = re.compile(r"\b(i am|i'm|im|main)\s+(a\s+)?(pure\s+)?(vegetarian|veg|shakahari)\b|\bveg only\b|\bdon'?t eat (meat|non[- ]?veg|chicken|fish)|"
                  r"शाकाहारी|मांस नहीं खाती|non[- ]?veg nahi", re.I)
_NO_EGG = re.compile(r"\b(don'?t|do not|never) eat eggs?\b|\bno eggs?\b|\banda nahi\b|अंडा नहीं|अंडे नहीं", re.I)
_LACTOSE = re.compile(r"\b(milk|doodh|dudh)\b.{0,30}\b(doesn'?t suit|nahi pachta|gas|allerg)|दूध नहीं पचता", re.I)
_ALLERGY = re.compile(r"\ballergic to ([a-z][a-z ]{1,25}?)(?:[.,!]|$| and )|\b([a-z]{3,20}) (?:se |ki )?allergy\b|"
                      r"([\u0900-\u097F]{2,20}) से एलर्जी", re.I)
_WORRY = re.compile(r"\b(?:worried|worry|scared|afraid|tension|tensed|nervous)\s+(?:about|of|for|that)\s+(.{4,60}?)(?:[.!?]|$)|"
                    r"\b(.{4,40}?)\s+(?:ki|ke bare mein|ko lekar)\s+(?:chinta|tension|darr?)\b|(.{4,40}?)\s+(?:की|के बारे में) (?:चिंता|डर)", re.I)
_ALONE = re.compile(r"\b(alone at home|live alone|stay alone|no one (to help|at home)|nobody (to help|at home))\b|akeli rehti|"
                    r"\bghar par akeli\b|अकेली रहती|घर पर अकेली", re.I)
_HUSBAND_AWAY = re.compile(r"\bhusband\b.{0,30}\b(away|outside|another city|abroad|works in|out of town)\b|"
                           r"\bpati\b.{0,20}\b(bahar|shahar|pardes)\b|पति.{0,20}(बाहर|परदेस|दूसरे शहर)", re.I)
_FAMILY_HELP = re.compile(r"\b(mother[- ]in[- ]law|saas|my mother|maa|family)\b.{0,25}\b(helps?|looks after|takes care|saath)\b|"
                          r"सास.{0,15}(मदद|साथ)|माँ.{0,15}(मदद|साथ)", re.I)

_REMEMBER = re.compile(r"^\s*(?:please\s+|pls\s+)?(?:remember|note|keep in mind)\s+(?:that\s+)?(.{3,200})$", re.I)
_REMEMBER_HI = re.compile(r"^\s*(.{3,200}?)[\s,]+(?:yaad rakhna|yaad rakhiye|yaad rakho|याद रखना|याद रखिए|याद रखें|याद रखो)\W*$", re.I)
_FORGET = re.compile(r"^\s*(?:please\s+|pls\s+)?forget\s+(?:that\s+|about\s+)?(.{2,200})$", re.I)
_FORGET_HI = re.compile(r"^\s*(.{2,200}?)[\s,]+(?:bhool jao|bhool jaiye|भूल जाओ|भूल जाइए|भूल जाएँ)\W*$", re.I)


def command(text: str) -> tuple[str, str] | None:
    """("remember", fact) or ("forget", what), when she asks for it in so many words."""
    t = (text or "").strip()
    for kind, rxs in (("remember", (_REMEMBER, _REMEMBER_HI)), ("forget", (_FORGET, _FORGET_HI))):
        for rx in rxs:
            m = rx.match(t)
            if m:
                return kind, m.group(1).strip(" .!")
    return None


def _clip(s: str, n: int = 80) -> str:
    s = " ".join((s or "").split()).strip(" .,!?")
    return s if len(s) <= n else s[:n - 1].rsplit(" ", 1)[0] + "…"


def facts(text: str) -> list[dict]:
    t = text or ""
    out: list[dict] = []
    if _VEG.search(t):
        out.append({"kind": "food", "key": "food:vegetarian", "text": "Vegetarian (no meat or fish)", "text_hi": "शाकाहारी (मांस-मछली नहीं)"})
    if _NO_EGG.search(t):
        out.append({"kind": "food", "key": "food:no_eggs", "text": "Does not eat eggs", "text_hi": "अंडा नहीं खातीं"})
    if _LACTOSE.search(t):
        out.append({"kind": "food", "key": "food:milk", "text": "Milk does not suit her", "text_hi": "दूध नहीं पचता"})
    for m in _ALLERGY.finditer(t):
        what = _clip(next(g for g in m.groups() if g), 30).lower()
        if what and what not in ("any", "some", "kuch", "koi"):
            out.append({"kind": "allergy", "key": f"allergy:{what}", "text": f"Allergic to {what}", "text_hi": f"{what} से एलर्जी"})
    for code, rx in _SYM.items():
        m = rx.search(t)
        if m and not _NEG.search(t[max(0, m.start() - 12):m.start()]):  # "no swelling" is not a symptom
            _, en, hi = SYMPTOMS[code]
            out.append({"kind": "symptom", "key": f"symptom:{code}", "text": en, "text_hi": hi})
    m = _WORRY.search(t)
    if m:
        about = _clip(next(g for g in m.groups() if g), 60)
        if len(about) > 3:
            out.append({"kind": "concern", "key": "concern:" + re.sub(r"\W+", "_", about.lower())[:40],
                        "text": f"Worried about {about}", "text_hi": f"चिंता: {about}"})
    if _ALONE.search(t):
        out.append({"kind": "support", "key": "support:alone", "text": "Often alone at home", "text_hi": "अक्सर घर पर अकेली"})
    if _HUSBAND_AWAY.search(t):
        out.append({"kind": "support", "key": "support:husband_away", "text": "Husband works away from home", "text_hi": "पति बाहर काम करते हैं"})
    if _FAMILY_HELP.search(t):
        out.append({"kind": "support", "key": "support:family_help", "text": "Family helps her at home", "text_hi": "परिवार घर पर मदद करता है"})
    return out


def note(fact: str) -> dict:
    """Something she asked the app to remember, in her own words."""
    fact = _clip(fact, 160)
    return {"kind": "note", "key": "note:" + re.sub(r"\W+", "_", fact.lower())[:50], "text": fact, "text_hi": fact,
            "source": "you_said"}
