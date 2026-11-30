import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app
from app.schemas.agent_demo import AgentDemoRequest
from app.schemas.auth import SessionUserSchema
from app.services.agent_demo import simulate_agent_evaluation
from app.services.crypto_service import sign_session_jwt


async def _active_user(user):
    return True, user, 200, None


class AgentDemoSimulationTests(unittest.TestCase):
    def test_scenario_routes_and_totals(self) -> None:
        expected_routes = {
            "agreement_clean": "ACCEPTED_PROVISIONAL",
            "equal_total_dispute": "REFER_TO_TEACHER",
            "threshold_exceeded": "REFER_TO_TEACHER",
            "post_revision_deadlock": "REFER_TO_TEACHER",
        }

        for scenario_id, expected_route in expected_routes.items():
            with self.subTest(scenario_id=scenario_id):
                result = simulate_agent_evaluation(
                    AgentDemoRequest(
                        scenario_id=scenario_id,
                        ablation_mode="evidence_exchange",
                    )
                )
                self.assertEqual(result.summary.final_routing, expected_route)
                self.assertEqual(result.summary.total_message_count, len(result.messages))
                for agent in result.agents:
                    self.assertEqual(
                        agent.revised_total,
                        sum(criterion.revised_mark for criterion in agent.criteria),
                    )

    def test_evidence_exchange_masks_scores_and_has_evidence(self) -> None:
        result = simulate_agent_evaluation(
            AgentDemoRequest(
                scenario_id="agreement_clean",
                ablation_mode="evidence_exchange",
            )
        )

        self.assertTrue(result.messages)
        for message in result.messages:
            self.assertIsNone(message.payload["peer_score"])
            self.assertTrue(message.payload["peer_scores_masked"])
            self.assertTrue(message.payload["evidence_spans"])
            self.assertNotIn("criterion_scores", message.payload)

    def test_no_exchange_has_no_messages(self) -> None:
        result = simulate_agent_evaluation(
            AgentDemoRequest(
                scenario_id="agreement_clean",
                ablation_mode="no_exchange",
            )
        )

        self.assertEqual(result.messages, [])
        self.assertEqual(result.summary.total_message_count, 0)

    def test_score_exchange_includes_peer_scores(self) -> None:
        result = simulate_agent_evaluation(
            AgentDemoRequest(
                scenario_id="agreement_clean",
                ablation_mode="score_exchange",
            )
        )

        self.assertTrue(result.messages)
        for message in result.messages:
            self.assertIsInstance(message.payload["peer_score"], (int, float))
            self.assertFalse(message.payload["peer_scores_masked"])
            self.assertIn("criterion_scores", message.payload)

    def test_deadlock_reports_mark_revision_even_if_totals_tie(self) -> None:
        result = simulate_agent_evaluation(
            AgentDemoRequest(
                scenario_id="post_revision_deadlock",
                ablation_mode="no_exchange",
            )
        )

        self.assertEqual(result.agents[0].revision_action, "REVISED")
        self.assertEqual(result.agents[1].revision_action, "RETAINED")
        self.assertEqual(result.agents[0].revised_total, result.agents[1].revised_total)

    def test_endpoint_returns_simulated_result(self) -> None:
        client = TestClient(app)
        with (
            patch.dict(os.environ, {"AUTH_JWT_SECRET": "test-only-agent-demo-secret-at-least-32-bytes"}),
            patch("app.services.supabase_auth.verify_active_session_user", side_effect=_active_user),
        ):
            admin_tok = sign_session_jwt(SessionUserSchema(username="admin", displayName="Admin", role="ADMIN"))
            response = client.post(
                "/api/v1/admin/agent-demo/simulations",
                headers={"Authorization": f"Bearer {admin_tok}"},
                json={"scenario_id": "agreement_clean", "ablation_mode": "score_exchange"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["summary"]["final_routing"], "ACCEPTED_PROVISIONAL")
        self.assertEqual(payload["summary"]["total_message_count"], 4)

    def test_endpoint_rejects_unknown_scenario(self) -> None:
        client = TestClient(app)
        with (
            patch.dict(os.environ, {"AUTH_JWT_SECRET": "test-only-agent-demo-secret-at-least-32-bytes"}),
            patch("app.services.supabase_auth.verify_active_session_user", side_effect=_active_user),
        ):
            admin_tok = sign_session_jwt(SessionUserSchema(username="admin", displayName="Admin", role="ADMIN"))
            response = client.post(
                "/api/v1/admin/agent-demo/simulations",
                headers={"Authorization": f"Bearer {admin_tok}"},
                json={"scenario_id": "not_a_scenario", "ablation_mode": "no_exchange"},
            )

        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
