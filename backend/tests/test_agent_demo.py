import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient
from spade.fipa_message import FIPAMessageBuilder
from spade.message import Message

from app.main import app
from app.schemas.agent_demo import AgentDemoRequest, FipaAclMessage
from app.schemas.auth import SessionUserSchema
from app.services.agents.agent_demo import (
    AgentDemoConfigurationError,
    _install_builder_metadata,
    _message_payload,
    _to_acl_envelope,
    build_simulation_result,
    run_acl_exchange,
)


class AgentDemoSimulationTests(unittest.TestCase):
    def test_scenario_routes_and_agent_totals(self) -> None:
        expected_routes = {
            "agreement_clean": "ACCEPTED_PROVISIONAL",
            "equal_total_dispute": "REFER_TO_TEACHER",
            "threshold_exceeded": "REFER_TO_TEACHER",
            "post_revision_deadlock": "REFER_TO_TEACHER",
        }

        for scenario_id, expected_route in expected_routes.items():
            with self.subTest(scenario_id=scenario_id):
                agents, summary = build_simulation_result(
                    AgentDemoRequest(
                        scenario_id=scenario_id,
                        ablation_mode="evidence_exchange",
                    )
                )
                self.assertEqual(summary.final_routing, expected_route)
                self.assertEqual(summary.total_message_count, 4)
                for agent in agents:
                    self.assertEqual(
                        agent.revised_total,
                        sum(criterion.revised_mark for criterion in agent.criteria),
                    )

    def test_evidence_exchange_masks_scores_and_includes_evidence(self) -> None:
        agents, _ = build_simulation_result(
            AgentDemoRequest(
                scenario_id="agreement_clean",
                ablation_mode="evidence_exchange",
            )
        )

        payload = _message_payload(agents[0], "evidence_exchange", revision_round=False)
        self.assertIsNone(payload["peer_score"])
        self.assertTrue(payload["peer_scores_masked"])
        self.assertTrue(payload["evidence_spans"])
        self.assertNotIn("criterion_scores", payload)

    def test_score_exchange_includes_peer_scores(self) -> None:
        agents, _ = build_simulation_result(
            AgentDemoRequest(
                scenario_id="agreement_clean",
                ablation_mode="score_exchange",
            )
        )

        payload = _message_payload(agents[0], "score_exchange", revision_round=False)
        self.assertIsInstance(payload["peer_score"], (int, float))
        self.assertFalse(payload["peer_scores_masked"])
        self.assertIn("criterion_scores", payload)

    def test_no_exchange_has_no_messages(self) -> None:
        _, summary = build_simulation_result(
            AgentDemoRequest(scenario_id="agreement_clean", ablation_mode="no_exchange")
        )

        self.assertEqual(summary.total_message_count, 0)

    def test_deadlock_reports_mark_revision_even_when_totals_tie(self) -> None:
        agents, _ = build_simulation_result(
            AgentDemoRequest(
                scenario_id="post_revision_deadlock",
                ablation_mode="no_exchange",
            )
        )

        self.assertEqual(agents[0].revision_action, "REVISED")
        self.assertEqual(agents[1].revision_action, "RETAINED")
        self.assertEqual(agents[0].revised_total, agents[1].revised_total)

    def test_spade_acl_builder_round_trips_into_envelope(self) -> None:
        builder = (
            FIPAMessageBuilder(
                sender="evaluator-a@localhost",
                receiver="evaluator-b@localhost",
            )
            .set_performative("inform")
            .set_body({"peer_score": None, "peer_scores_masked": True}, as_json=True)
            .set_language("json")
            .set_ontology("exam-script-evaluation-v1")
            .set_protocol("fipa-propose")
            .set_conversation_id("run-test")
            .set_reply_by(minutes=1)
            .set_custom_metadata("workflow-stage", "PEER_EXCHANGE")
            .set_custom_metadata("idempotency-key", "run-test:0001")
            .set_custom_metadata("creation-timestamp", "2026-07-18T12:00:00+00:00")
        )
        message = builder.build()
        _install_builder_metadata(message, builder.metadata)
        received_message = Message(
            to=message.to,
            sender=message.sender,
            body=message.body,
            metadata=builder.metadata.copy(),
        )

        envelope = asyncio.run(
            _to_acl_envelope(
                received_message,
                agent_id="A",
                stage="PEER_EXCHANGE",
                sequence=1,
                run_id="run-test",
            )
        )

        self.assertEqual(envelope.performative, "inform")
        self.assertEqual(envelope.sender_role, "EVALUATOR_A")
        self.assertEqual(envelope.receiver_role, "EVALUATOR_B")
        self.assertTrue(envelope.content["peer_scores_masked"])
        self.assertEqual(envelope.idempotency_key, "run-test:0001")
        self.assertIsNotNone(envelope.reply_by)
        self.assertEqual(message.get_metadata("workflow-stage"), "PEER_EXCHANGE")

    def test_xmpp_port_must_be_a_numeric_port_not_a_docker_mapping(self) -> None:
        request = AgentDemoRequest(
            scenario_id="agreement_clean",
            ablation_mode="evidence_exchange",
        )
        agents, _ = build_simulation_result(request)
        with patch.dict(
            "os.environ",
            {
                "AGENT_A_JID": "evaluator-a@localhost",
                "AGENT_A_PASSWORD": "test-a",
                "AGENT_B_JID": "evaluator-b@localhost",
                "AGENT_B_PASSWORD": "test-b",
                "AGENT_XMPP_PORT": "127.0.0.1:5222:5222",
            },
        ):
            with self.assertRaisesRegex(AgentDemoConfigurationError, "numeric TCP port"):
                asyncio.run(
                    run_acl_exchange(
                        request,
                        "run-test",
                        agents,
                        Mock(),
                        AsyncMock(),
                    )
                )

    def test_admin_endpoint_streams_events_after_persisting_run(self) -> None:
        admin = SessionUserSchema(username="admin", displayName="Admin", role="ADMIN")
        store = Mock()
        store.create_run = AsyncMock()
        store.insert_message = AsyncMock()
        store.complete_run = AsyncMock()
        store.fail_run = AsyncMock()
        message = FipaAclMessage(
            message_id="message-1",
            workflow_stage="PEER_EXCHANGE",
            performative="inform",
            sender="evaluator-a@localhost",
            receiver="evaluator-b@localhost",
            sender_role="EVALUATOR_A",
            receiver_role="EVALUATOR_B",
            content={"peer_score": None, "peer_scores_masked": True},
            language="json",
            ontology="exam-script-evaluation-v1",
            protocol="fipa-propose",
            conversation_id="run-placeholder",
            reply_with="reply-1",
            in_reply_to=None,
            reply_by=None,
            timestamp_utc="2026-07-18T12:00:00+00:00",
            idempotency_key="run-placeholder:0001",
        )

        async def fake_exchange(request, run_id, agents, active_store, publish_message):
            message.conversation_id = run_id
            message.idempotency_key = f"{run_id}:0001"
            await active_store.insert_message(run_id, 1, message)
            await publish_message(message, 1)

        with (
            patch("app.main.verify_session_jwt", return_value=admin),
            patch("app.main.verify_active_session_user", return_value=(True, admin, 200, None)),
            patch("app.main.AgentDemoStore", return_value=store),
            patch("app.main.run_acl_exchange", side_effect=fake_exchange),
        ):
            response = TestClient(app).post(
                "/api/v1/admin/agent-demo/simulations",
                headers={"Authorization": "Bearer " + "test-token"},
                json={"scenario_id": "agreement_clean", "ablation_mode": "evidence_exchange"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        events = [
            json.loads(block.split("data: ", 1)[1])
            for block in response.text.strip().split("\n\n")
        ]
        self.assertEqual([event["event"] for event in events], ["started", "message", "completed"])
        self.assertEqual(
            store.insert_message.await_args.args[1:],
            (1, message),
        )
        store.create_run.assert_awaited_once()
        store.complete_run.assert_awaited_once()

    def test_admin_endpoint_requires_admin_role(self) -> None:
        teacher = SessionUserSchema(username="teacher", displayName="Teacher", role="TEACHER")

        with (
            patch("app.main.verify_session_jwt", return_value=teacher),
            patch("app.main.verify_active_session_user", return_value=(True, teacher, 200, None)),
        ):
            response = TestClient(app).post(
                "/api/v1/admin/agent-demo/simulations",
                headers={"Authorization": "Bearer " + "test-token"},
                json={"scenario_id": "agreement_clean", "ablation_mode": "no_exchange"},
            )

        self.assertEqual(response.status_code, 403)

    def test_admin_endpoint_rejects_missing_session(self) -> None:
        response = TestClient(app).post(
            "/api/v1/admin/agent-demo/simulations",
            json={"scenario_id": "agreement_clean", "ablation_mode": "no_exchange"},
        )

        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
