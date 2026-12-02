# MidGuard Evaluator — Backend Service (`Module 1`)

FastAPI `0.162.0` backend monolith for the **Exam Script Evaluator** (`ENG-UOM-2026-001`), aligned with SRS Section 4.3 & 4.4 (`ExternalInterfaces.docx`).

## Stack & Version Specifications
- **Language:** Python `3.12+`
- **API Framework:** FastAPI `0.162.0`
- **Validation & Contracts:** Pydantic `v2` (`extra="forbid"`)
- **Agent Orchestration:** LangGraph `1.2.24` with LangGraph SDK `0.4.14` (security patch update from the original SRS baseline)
- **ORM & Migrations:** SQLAlchemy `>=2.0.36` + Alembic `>=1.14.0`

## Quick Start
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

## Module 1 Endpoints
- `GET /health` — Service and version health check
- `POST /api/v1/admin/agent-demo/simulations` — Admin-only SPADE FIPA ACL simulation stream; persists each message and run to Supabase before emitting it to the dashboard
- `POST /api/v1/module1/ocr/structured` — Header-masked handwritten answer script OCR extraction and line-by-line transcription
- `POST /api/v1/auth/login` — Supabase teacher authentication
- `POST /api/v1/auth/register` — Teacher account registration
- `POST /api/v1/auth/session` — Session verification

## Admin agent demo prerequisites

1. Apply `supabase/migrations/005_module3_agent_demo_acl.sql` in the Supabase SQL editor. This creates the isolated demo-run and ACL-message tables; the answer-linked `agent_messages` table is unchanged.
2. Start the local XMPP service from the repository root:
   ```powershell
   docker compose -f backend/dev-xmpp/compose.yaml up -d
   ```
3. Provision the two XMPP accounts (use the same passwords in `backend/.env`):
   ```powershell
   docker compose -f backend/dev-xmpp/compose.yaml exec prosody prosodyctl register evaluator-a localhost <agent-a-password>
   docker compose -f backend/dev-xmpp/compose.yaml exec prosody prosodyctl register evaluator-b localhost <agent-b-password>
   ```
4. Configure `AGENT_XMPP_PORT`, `AGENT_A_JID`, `AGENT_A_PASSWORD`, `AGENT_B_JID`, and `AGENT_B_PASSWORD` in `backend/.env`. Keep credentials private. The bundled Prosody configuration is for local development and binds XMPP to loopback.
5. Start the backend and frontend and sign in as an Admin. Agent messages are persisted by the backend service-role key and streamed to the dashboard only after the Supabase write succeeds.
The evaluator decisions remain deterministic demo fixtures. SPADE supplies the agent runtime and FIPA ACL message construction; no LLM is called.
The evaluator decisions remain deterministic demo fixtures. SPADE supplies the agent runtime and FIPA ACL message construction; no LLM is called.
## Module 2 approved rubric storage
## Module 2 approved rubric storage
Authenticated approval and version retrieval endpoints, database migration setup,
request examples and verification instructions are documented in
[Approved rubric storage API](docs/module2-approved-rubrics.md).
[Approved rubric storage API](docs/module2-approved-rubrics.md).
