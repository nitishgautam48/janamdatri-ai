# Janamdatri-AI · Backend

Backend for **Janamdatri-AI (जन्मदात्री)**, a maternal health companion for rural and semi-urban Indian mothers. It provides the API behind every screen in the design (`App Screens`, `Prototype` and `Landing Page v2`):

- Health Passport
- AI Health Assistant
- Pregnancy Companion
- "Talk To Me" emotional companion
- Risk assessment
- OCR report understanding
- GIS navigation to care
- ASHA worker tools
- Secure mother–ASHA messaging
- Referral summaries
- Emergency escalation

> It supports, and never replaces, doctors, ANMs and ASHA workers. Assessment results are care levels, never percentages.

**Stack:** FastAPI · PostgreSQL · SQLAlchemy 2 · Alembic · Redis · JWT · Pydantic v2 · Celery · Docker
**AI:** Gemini / Groq / OpenRouter (cloud, with redaction and free-limit caps) · Azure AI Speech · Gemini vision OCR · optional local models (Ollama, faster-whisper, PaddleOCR, Coqui) · FAISS hybrid search · gradient boosting (scikit-learn) · clinical rules engine

---

## Quick start

From the project root run `./run_local.sh` (Windows: `run_local.bat`) and open http://localhost:8000. OTPs arrive in the Mailpit inbox at http://localhost:8025. See `../README.md` for sign-in details and optional AI models.

Manual setup:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt                # + -r requirements-ai.txt for Whisper + PaddleOCR
alembic upgrade head                               # SQLite file backend/janamdatri.db by default
uvicorn app.main:app --reload                      # also serves ../frontend
python -m scripts.smoke_test http://localhost:8000 # end-to-end journey over HTTP
```

### Tests

```bash
pytest                       # SQLite + in-memory store (131 tests)

# Same suite on PostgreSQL + Redis:
TEST_DATABASE_URL=postgresql+psycopg://…/janamdatri_test TEST_REDIS_URL=redis://localhost:6379/0 pytest
```

The starter reference data (`SEED_REFERENCE_DATA=true`) loads facilities around Bareilly (PHC Rampur, CHC Bhojipura, District Hospital Bareilly…), a pincode/village gazetteer and an ASHA registry (e.g. Sunita Devi `UP-BRL-04417 / SC-2208 / SEC-07`).

---

## AI providers: cloud first, local backup, knowledge base last

| Capability | Order (first one set up wins) | Without any key |
|---|---|---|
| Language model (assistant, Talk To Me, reports, tips) | Gemini `gemini-2.5-flash` → Groq `openai/gpt-oss-120b` → OpenRouter → local Ollama | Grounded answers from the 230-topic knowledge base |
| Speech-to-text | Groq `whisper-large-v3` (turbo if busy) → Azure Speech (hi-IN / en-IN) → local faster-whisper. Short word hints per use (chat, visit notes; none for names), a repeated hint is re-heard without it, unsure text is tried in the app's language | Voice input off; typing works |
| Text-to-speech | Azure neural voices (`hi-IN-SwaraNeural`, `en-IN-NeerjaNeural`) → local Coqui | Phone / browser voice |
| Report photos | Gemini vision → OCR.space → PaddleOCR → Tesseract | Text layer of PDFs; on-device text via `client_text` |
| Retrieval | Hybrid: keyword hashing + Gemini embeddings (or nomic-embed in Ollama) | Keyword hashing (English, Hindi, Hinglish) |
| Road routes | Azure Maps → openrouteservice → OSRM | Straight-line estimate |
| Risk model | `HistGradientBoostingClassifier` on a synthetic clinical cohort (local, never cloud) | same |

Cloud requests are redacted (`app/ai/redact.py`), counted against daily / monthly caps (`app/ai/usage.py`), and a
failing or rate-limited model is skipped for a while. Settings and defaults: `app/core/config.py` and `.env.example`.

## Architecture

```
app/
├── auth/          OTP (mother, ASHA), guest tokens, family-phone PIN, admin, refresh rotation, revocation
├── users/         profile, preferences, DPDP right to erasure, admin user management
├── passport/      5-step Maternal Health Passport, LMP→EDD, completion, emergency contacts
├── asha/          auto-assignment (village, sub-centre, pincode, sector, GIS), dashboard, register mother
├── visits/        home visit engine (BP, weight, Hb, symptoms, checklist, voice note, next visit)
├── assistant/     Health Assistant: LLM chain + FAISS retrieval + safety layer, history, "Tell my ASHA"
├── voice/         Whisper transcription
├── companion/     daily planner, Plan My Day conversation (understand.py reads her answers, dayplan.py builds and edits the plan),
│                  meals, medication reminders from reports, hydration, ANC prep, streaks
├── emotional/     friend-like "Talk To Me": sentiment, pattern memory, mood trend in words, private
├── assessment/    danger ladder, clinical rules, anaemia rules, EPDS, history engine, GBM, worst signal wins
├── reports/       upload → OCR → extraction → validation → explanation, Hb trend, medication schedule
├── ocr/           PaddleOCR / PDF engine, structured extractor, validation rules
├── knowledge/     week-by-week guide (4–40), schemes, nutrition, exercise, wellbeing, danger signs, ANC
├── gis/           geocoding, haversine, nearby facilities, severity routing PHC → CHC → DH
├── referral/      referral summary, PDF, printable HTML, expiring share link, facility SMS
├── emergency/     SOS without login, live location, escalation chain, acknowledgement
├── messaging/     mother ↔ ASHA text, voice, image, report, location, referral; number-masked relay calls
├── notifications/ in-app + SMS, ANC / medication / hydration reminders (idempotent)
├── analytics/     mothers, anaemia trends, ANC compliance, care levels, referrals, emergencies, ASHA activity
├── ai/            LLM client, Whisper, embeddings, FAISS store, safety, sentiment, risk model, prompts
├── database/      models (all tables), session, seed
├── api/           router aggregation, auth/role dependencies, record-level access checks
├── core/          settings, enums, security, cache (Redis), storage, pregnancy maths, rate limits, audit
└── workers/       Celery: report analysis, escalation every minute, reminders, nightly analytics snapshot
```

**Tables:** every table in the spec, plus `emergency_events` and `audit_logs`:

- users, mothers, asha_workers, health_passports, medical_history, pregnancy_profiles
- reports, report_findings, assessments, assessment_results
- conversation_history, emotional_sessions, companion_plans, messages
- emergency_contacts, facilities, gis_mappings, referrals, visits, notifications, analytics

---

## Safety and privacy guarantees (enforced in code and tests)

- **No probabilities.** Assessments return one of *Routine Monitoring / Needs Attention / Medical Review Recommended / Immediate Care Recommended*. The safety layer drops any model sentence that states a percentage, probability or confidence. Tests assert that no `%` appears in any output.
- **The model never decides an emergency.** The gradient-boosting signal can raise the level by at most one step and never above Medical Review. "Immediate care" only comes from explicit clinical danger rules, so the worst rule signal always wins.
- **Danger signs are detected in English, Hindi and Hinglish** in every assistant message. The reply then starts with 108/SOS guidance, and the assigned ASHA is alerted.
- **Self-harm language** triggers a warm crisis response with Tele-MANAS 14416 and 108.
- **"Talk To Me" stays private.** Only the mother can read it. If concern is high, her ASHA gets a check-in nudge without any of the conversation, and the mother is told this happened.
- **Phone numbers are never shown between mother and ASHA.** Calls go through a relay number with a one-time code.
- **Record-level access.** ASHA workers can only reach mothers assigned to them (primary, backup or registered by them). ASHA access to records is audited.
- **The mother decides who else sees her record** (`app/asha/consent.py`). Another ASHA's link becomes a request: it must come from her area (same pincode or sub-centre, or within 25 km) and she approves or declines it. An ASHA who answers her SOS gets 30 days of access, then it ends unless the mother keeps her. Every mother sees a notice of who can see her record and can ask her ANM for a different ASHA (SMS to the ANM, at most once a week).
- **Backup ASHA sees a summary by default.** Her full record opens only when the mother's ASHA is away, after an SOS, danger sign or Immediate Care result (7 days), or if the mother allows it (`backup_full_access`).
- **Online AI is her choice** (`app/core/privacy.py`). With `ai_cloud` off, no request made for her reaches a cloud model, cloud speech-to-text, Azure voices or cloud OCR; answers come from a local model or the knowledge base.
- **Transparency and portability:** `GET /users/me/access-log` lists who opened her record; `GET /users/me/export` downloads everything stored about her (DPDP right to access); `DELETE /users/me` erases it, memory included.
- **Memory only with consent** (`app/memory`): nothing is kept until she says yes; every item is visible and deletable.
- **Hardening:**
  - OTPs are stored hashed, with expiry, attempt limits and per-number rate limits; they are delivered to the Mailpit inbox.
  - Refresh tokens rotate, and logout revokes tokens.
  - Uploads are type- and magic-byte checked.
  - With `ENVIRONMENT=production` the app refuses to start with a default JWT secret or admin password.

---

## API (125 endpoints, all under `/api/v1`; full schema at `/docs`)

| Area | Endpoints |
|---|---|
| Auth | `POST /auth/otp/request`, `/auth/mother/signup`, `/auth/mother/login`, `/auth/guest`, `/auth/pin/set`, `/auth/pin/login`, `/auth/asha/verify`, `/auth/asha/login`, `/auth/admin/login`, `/auth/refresh`, `/auth/logout` |
| Users | `GET/PATCH/DELETE /users/me`, `GET /users`, `PATCH /users/{id}` |
| Passport | `POST /passport/create`, `GET /passport`, `PUT /passport/update`, `GET /passport/completion`, `POST/DELETE /passport/emergency-contacts` |
| ASHA | `GET /asha/assigned`, `POST /asha/link`, `GET/PATCH /asha/me`, `GET /asha/dashboard`, `GET /asha/mothers[?filter=anc_due\|follow_up\|high_risk\|visit_today]`, `GET /asha/mothers/{id}`, `POST /asha/mothers/register`, `POST /asha/requests/{asha_id}/approve\|decline` (mother), `POST /asha/change-request` (mother) |
| Visits | `POST /visit/create`, `POST /visit/{id}/voice-note`, `GET /visit/history` |
| Assistant | `POST /assistant/chat`, `POST /assistant/voice`, `GET /assistant/history`, `POST /assistant/tell-asha` |
| Voice | `POST /voice/transcribe` |
| Companion | `GET/POST /companion/chat` (Plan My Day conversation), `POST /companion/plan`, `GET /companion/today`, `POST /companion/today/tasks`, `PUT/PATCH/DELETE /companion/today/tasks/{id}`, `POST /companion/hydration`, `GET /companion/week` |
| Emotional | `POST /emotional/chat`, `GET /emotional/history` |
| Assessment | `GET /assessment/symptoms`, `POST /assessment`, `GET /assessment/history`, `GET /assessment/latest`, `GET /assessment/{id}` |
| Reports | `POST /reports/upload`, `POST /reports/analyze`, `GET /reports/history`, `GET /reports/trends`, `GET /reports/medications`, `GET/DELETE /reports/{id}`, `GET /reports/{id}/file` |
| ASHA work | `POST /asha/me/location` (area from GPS), `GET /asha/map`, `GET /asha/worklist`, `POST /asha/worklist/{id}/remind`, `POST /asha/worklist/{id}/done`, `GET /asha/report` (json / csv / html), `POST /asha/report/share`, `POST /visit/understand` (visit notes → form) |
| Memory & insights | `GET /memory`, `PUT /memory/settings`, `POST /memory`, `DELETE /memory/{id}`, `DELETE /memory`, `GET /insights`; privacy: `GET /users/me/access-log`, `GET /users/me/export`, `PATCH /users/me` (`ai_cloud`, `backup_full_access`) |
| Knowledge | `GET /guide/week`, `POST /guide/ask` (pregnancy-only Q&A with a topic guard), `GET /guide/topics`, `POST /knowledge/query` |
| GIS | `GET /gis/nearby`, `GET /gis/facilities`, `GET /gis/facilities/{id}`, `GET /gis/recommendation`, `GET /gis/geocode`; admin: `POST/PUT /gis/facilities`, `POST /gis/mappings` |
| Referral | `POST /referral/generate`, `GET /referral/history`, `GET /referral/{id}`, `GET /referral/{id}/pdf`, `GET /referral/{id}/print`, `GET /referral/shared/{token}`, `PATCH /referral/{id}/status` |
| Emergency | `POST /emergency/alert` (no login), `POST /emergency/location`, `GET /emergency/facilities`, `GET /emergency/numbers`, `GET /emergency/active`, `GET /emergency/{id}`, `POST /emergency/{id}/acknowledge`, `POST /emergency/{id}/resolve`, `POST /emergency/escalate-due` |
| Messaging | `POST /messages/send`, `POST /messages/voice`, `POST /messages/image`, `POST /messages/location`, `GET /messages/history`, `GET /messages/conversations`, `POST /messages/call`, `GET /messages/quick-actions`, `GET /messages/{id}/attachment` |
| Notifications | `GET /notifications`, `POST /notifications/{id}/read`, `POST /notifications/read-all` |
| Analytics | `GET /analytics/overview`, `/anemia-trends`, `/anc-compliance`, `/assessments`, `/referrals`, `/emergencies`, `/asha-activity`, `POST /analytics/snapshot`, `GET /analytics/snapshots` |

Errors use a single shape: `{"error": {"code": "...", "message": "...", "details": {}}}`.

### Design screen → API

| Screen | Endpoint |
|---|---|
| A1–A2 Role selection, mother OTP, guest, ASHA login | `/auth/*` |
| A3–A5 Passport steps 1–5, profile strength | `/passport/*`, `/reports/upload` |
| B1 Home: week, baby size, next ANC, wellness plan, this week's focus | `/companion/today`, `/guide/week` |
| B2 Companion and B2b celebration | `/companion/*` (`celebration` appears when all 5 goals are done) |
| B3 Health Assistant and history | `/assistant/*` |
| B4 Talk To Me | `/emotional/*` |
| B5 Pregnancy Guide | `/guide/week`, `/guide/topics` |
| C1–C2 My ASHA, chat, secure call | `/asha/assigned`, `/messages/*` |
| C3–C4 Health check and result | `/assessment` |
| C5 Report Center, Hb trend, medication schedule | `/reports/*` |
| D1 Nearby Care | `/gis/nearby` |
| D2 Referral Summary | `/referral/*` |
| D3 Emergency Hub (no login) | `/emergency/*` |
| D4 ASHA dashboard | `/asha/dashboard` |
| F1 Register mother | `/asha/mothers/register` |
| F2 Visit notes | `/visit/*` |
| F3 Referral generator | `/referral/generate` |

---

## Assessment engine

Each component emits signals, and the worst signal wins.

| Component | Examples |
|---|---|
| Danger ladder | bleeding, fits, fainting, breathing difficulty, severe belly pain, water leaking → **Immediate**. Reduced fetal movement: Immediate from week 28, Medical Review from week 20. Severe headache plus blurred vision → **Immediate**. |
| Clinical rules | BP ≥160/110 → Immediate. BP ≥140/90 → Medical Review (Immediate with headache or vision symptoms). Fasting sugar ≥92 or OGTT ≥140 → Medical Review. Fever, pulse, urine protein, fetal heart rate, sudden weight gain. |
| Anaemia (WHO) | Hb <7 → Immediate. 7–9.9 → Medical Review. 10–10.9 → Needs Attention. |
| EPDS | Item 10 above 0 → Immediate (with crisis support). Total ≥13 → Medical Review. 10–12 → Needs Attention. |
| History engine | Chronic conditions, past complications, previous C-section, twins, age under 18 or over 35, no IFA, falling Hb trend, missed ANC |
| Pattern model | Gradient boosting: at most one step up, capped at Medical Review |

The four design scenarios (Routine, Hb 10.4, Hb 9.8 with dizziness, BP 160/110 with headache) produce exactly the results shown in the mockups. Facility routing follows severity: Routine → PHC, Medical Review → CHC, Immediate → district hospital.

---

## Prototype notes and what to plug in for production

- **ASHA registry checks are mocked.** `ASHA_MOCK_REGISTRY=true` accepts well-formed new IDs. Connect to the state RCH/ASHA database instead.
- **SMS:** delivered to Mailpit (local inbox, http://localhost:8025) over SMTP; no SMS gateway. `app/notifications/sms.py` is the one place to add a gateway later.
- **Masked calls.** The relay returns a virtual number and a code. Bridge them with a telephony provider such as Exotel or Knowlarity.
- **Uploads are stored locally** under `MEDIA_ROOT` (a Docker volume). Swap `app/core/storage.py` for S3/GCS with encryption at rest.
- **Clinical review.** Clinical thresholds, knowledge content and prompts should be reviewed by your medical team before going live.
- **Referral PDFs** are English-only. Bundle a Devanagari font for Hindi PDFs.
