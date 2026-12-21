"""Persistence for Admin agent demo runs and FIPA ACL messages."""
import os
from pathlib import Path
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx
from dotenv import load_dotenv

from app.schemas.agent_demo import (
    AgentResult,
    AblationMode,
    FipaAclMessage,
    ScenarioId,
    SimulationSummary,
)

BACKEND_ENV = Path(__file__).resolve().parents[2] / ".env"


class SupabaseStorageError(RuntimeError):
    pass


class AgentDemoStore:
    def __init__(self) -> None:
        if BACKEND_ENV.exists():
            load_dotenv(BACKEND_ENV, override=True)
        self.base_url = (
            os.getenv("SUPABASE_URL") or os.getenv("NEXT_PUBLIC_SUPABASE_URL") or ""
        ).strip().rstrip("/")
        self.service_key = (
            os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY") or ""
        ).strip()
        if not self.base_url or not self.service_key:
            raise SupabaseStorageError(
                "Supabase persistence is not configured. Set SUPABASE_URL and "
                "SUPABASE_SERVICE_ROLE_KEY on the backend."
            )

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any],
    ) -> None:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.request(
                    method,
                    f"{self.base_url}/rest/v1/{path}",
                    headers={
                        "apikey": self.service_key,
                        "Authorization": f"Bearer {self.service_key}",
                        "Content-Type": "application/json",
                        "Prefer": "return=minimal",
                    },
                    json=body,
                )
        except httpx.HTTPError as error:
            raise SupabaseStorageError(
                f"Could not reach Supabase while writing {path.split('?')[0]}."
            ) from error
        if not response.is_success:
            raise SupabaseStorageError(
                f"Supabase rejected the {method} request to {path.split('?')[0]} "
                f"(HTTP {response.status_code})."
            )

    async def create_run(
        self,
        run_id: str,
        scenario_id: ScenarioId,
        ablation_mode: AblationMode,
        requested_by: str,
    ) -> None:
        await self._request(
            "POST",
            "agent_demo_runs",
            {
                "run_id": run_id,
                "scenario_id": scenario_id,
                "ablation_mode": ablation_mode,
                "requested_by": requested_by,
                "status": "RUNNING",
            },
        )

    async def insert_message(
        self,
        run_id: str,
        sequence: int,
        message: FipaAclMessage,
    ) -> None:
        await self._request(
            "POST",
            "agent_demo_messages",
            {
                "message_id": message.message_id,
                "run_id": run_id,
                "sequence": sequence,
                "workflow_stage": message.workflow_stage,
                "performative": message.performative,
                "sender": message.sender,
                "receiver": message.receiver,
                "sender_role": message.sender_role,
                "receiver_role": message.receiver_role,
                "content": message.content,
                "language": message.language,
                "ontology": message.ontology,
                "protocol": message.protocol,
                "conversation_id": message.conversation_id,
                "reply_with": message.reply_with,
                "in_reply_to": message.in_reply_to,
                "reply_by": message.reply_by.isoformat() if message.reply_by else None,
                "timestamp_utc": message.timestamp_utc.isoformat(),
                "idempotency_key": message.idempotency_key,
                "acl_envelope": message.model_dump(mode="json"),
            },
        )

    async def complete_run(
        self,
        run_id: str,
        agents: list[AgentResult],
        summary: SimulationSummary,
    ) -> None:
        path = f"agent_demo_runs?run_id=eq.{quote(run_id, safe='')}"
        await self._request(
            "PATCH",
            path,
            {
                "status": "COMPLETED",
                "final_routing": summary.final_routing,
                "reason_codes": summary.reason_codes,
                "agent_results": [agent.model_dump(mode="json") for agent in agents],
                "token_totals": summary.token_totals.model_dump(mode="json"),
                "cost_usd": summary.cost_usd,
                "completed_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def fail_run(self, run_id: str, error: str) -> None:
        path = f"agent_demo_runs?run_id=eq.{quote(run_id, safe='')}"
        await self._request(
            "PATCH",
            path,
            {"status": "FAILED", "error": error[:1000]},
        )
