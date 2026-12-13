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
- `POST /api/v1/admin/agent-demo/simulations` — Deterministic, non-persistent Admin demo of two-agent evaluation and FIPA ACL exchanges
- `POST /api/v1/module1/ocr/structured` — Header-masked handwritten answer script OCR extraction and line-by-line transcription
- `POST /api/v1/auth/login` — Supabase teacher authentication
- `POST /api/v1/auth/register` — Teacher account registration
- `POST /api/v1/auth/session` — Session verification

## Module 2 approved rubric storage

Authenticated approval and version retrieval endpoints, database migration setup,
request examples and verification instructions are documented in
[Approved rubric storage API](docs/module2-approved-rubrics.md).

The [independent evaluation API](docs/module2-evaluations.md) describes how to
run Evaluators A and B and pass a controlled revision from Module 3.

