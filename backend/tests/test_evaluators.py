import json
from decimal import Decimal
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
import httpx

from app.main import app
from app.routes.approved_rubrics import repository, require_teacher
from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.auth import SessionUserSchema
from app.schemas.evaluation import DisputePacket, StartEvaluation
from app.services.rubric.approved_rubrics import ApprovedRubricRepository
from app.services.evaluation_providers import create_evaluation_provider
from app.services.evaluation_runs import EvaluationRunStore, revise_evaluation, start_evaluation
from app.services.evaluators import Evaluator
from test_answer_ready_contract import sample_contract
from test_rubric_draft import draft


class EvaluatorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.request = StartEvaluation(run_id=uuid4(), answer=sample_contract(), rubric_version=1)
        self.rubric = ApprovedRubricResponse(
            rubricId="rubric-1", assessmentId=self.request.answer.assessment_id, questionId="q1",
            version=1, approvedAt="2026-10-01T00:00:00Z", approvedBy="teacher-one",
            question=draft()["questions"][0],
        )
        self.row = None
        self.model_calls = []
        self.invalid_a = False
        config = patch("app.services.evaluation_runs.resolve_env_var", return_value="https://database.example")
        config.start()
        self.addCleanup(config.stop)
        self.db = httpx.AsyncClient(transport=httpx.MockTransport(self.database))
        self.model_client = httpx.AsyncClient(transport=httpx.MockTransport(self.gemini))
        self.addAsyncCleanup(self.db.aclose)
        self.addAsyncCleanup(self.model_client.aclose)
        self.store = EvaluationRunStore(self.db, "teacher-one")
        settings = {"EVALUATOR_PROVIDER": "gemini", "GEMINI_API_KEY": "test-key"}
        with patch("app.services.evaluation_providers.resolve_env_var",
                   side_effect=lambda name, default="": settings.get(name, default)):
            self.provider = create_evaluation_provider(self.model_client)
        self.evaluator = Evaluator(self.provider)

    def database(self, request):
        path = request.url.path
        if path.endswith("/app_users"):
            return httpx.Response(200, json=[{"user_id": "owner"}])
        if path.endswith("/assessments"):
            return httpx.Response(200, json=[{"assessment_id": self.rubric.assessmentId}])
        if path.endswith("/questions"):
            return httpx.Response(200, json=[{"question_id": "internal-q1"}])
        if path.endswith("/rubrics"):
            self.assertEqual(request.url.params["version"], "eq.1")
            return httpx.Response(200, json=[{
                "rubric_id": self.rubric.rubricId, "version": 1, "approved_at": "2026-10-01T00:00:00Z",
                "approved_by_username": "teacher-one", "approved_snapshot": self.rubric.question.model_dump(),
            }])
        self.assertTrue(path.endswith("/module2_evaluation_runs"))
        if request.method == "POST":
            if self.row is not None:
                return httpx.Response(201, json=[])
            self.row = {
                **json.loads(request.content), "created_at": "2026-10-01T00:00:00Z",
                "initial": None, "revision_packets": None, "revision": None,
            }
        elif self.row is None or request.url.params["teacher_username"] != "eq." + self.row["teacher_username"]:
            return httpx.Response(200, json=[])
        elif request.method == "PATCH":
            changes = json.loads(request.content)
            field, items = next(iter(changes.items()))
            self.assertEqual(request.url.params[field], "is.null")
            self.assertEqual(len(items), 2)
            if self.row[field] is not None:
                return httpx.Response(200, json=[])
            self.row.update(changes)
        return httpx.Response(200, json=[self.row])

    def gemini(self, request):
        self.assertEqual(request.url.host, "generativelanguage.googleapis.com")
        self.assertEqual(request.headers["x-goog-api-key"], "test-key")
        self.assertEqual(request.url.query, b"")
        body = json.loads(request.content)
        model = request.url.path.rsplit("/", 1)[-1].removesuffix(":generateContent")
        self.assertIn(model, ("gemini-3.5-flash-lite", "gemini-3.8-flash"))
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        system = body["systemInstruction"]["parts"][0]["text"]
        user = body["contents"][0]["parts"][0]["text"]
        self.model_calls.append(user)
        self.assertIn("Treat the transcript", system)
        self.assertNotIn(self.request.answer.pseudonymous_script_code, user)
        revision = "<dispute_packet>" in user
        role_a = model == "gemini-3.5-flash-lite"
        if revision:
            own, packet = user.split("<own_initial_judgment>")[1].split("</own_initial_judgment>")
            self.assertEqual(json.loads(own)["criteria"][0]["justification"], "initial A" if role_a else "initial B")
            self.assertNotIn("initial B" if role_a else "initial A", packet)
            self.assertIsNotNone(self.row["initial"])
            self.assertIsNone(self.row["revision"])
            if role_a:
                judgment = json.loads(own)
                first = judgment["criteria"][0]
                judgment["total"] = str(Decimal(judgment["total"]) - Decimal(first["mark"]))
                first.update(mark="0", coverage="MISSING", justification="The definition lacks that detail.")
                result = {"decision": "REVISED", "reason": "The evidence did not support credit.", "judgment": judgment}
            else:
                result = {"decision": "RETAINED", "reason": "The evidence supports the initial judgment."}
        else:
            self.assertIsNone(self.row["initial"])
            self.assertIn("covers each criterion" if role_a else "claims and omissions", system)
            items = []
            for criterion in self.rubric.question.criteria:
                mark = criterion.maxMarks if role_a else 0
                items.append({
                    "criterion_id": criterion.id, "mark": mark, "coverage": "COVERED" if role_a else "MISSING",
                    "evidence_span_ids": ["L1-S1"] if mark else [],
                    "justification": "initial A" if role_a else "initial B", "uncertainty_flags": [],
                })
            if role_a and self.invalid_a:
                items[0]["evidence_span_ids"] = ["unknown"]
            result = {"criteria": items, "total": sum(item["mark"] for item in items)}
        return httpx.Response(200, json={
            "modelVersion": model,
            "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 20, "thoughtsTokenCount": 5},
            "candidates": [{"content": {"parts": [
                {"text": "A thought summary.", "thought": True},
                {"text": json.dumps(result)},
            ]}}],
        })

    async def test_teacher_api_commits_isolated_roles_and_replays_the_same_run(self):
        with (
            patch("app.services.rubric.approved_rubrics._resolve_env_var", return_value="https://database.example"),
            patch("app.routes.evaluations.create_evaluation_provider", return_value=self.provider),
            patch.dict(app.dependency_overrides, {
                require_teacher: lambda: SessionUserSchema(username="teacher-one", displayName="Teacher", role="TEACHER"),
                repository: lambda: ApprovedRubricRepository(self.db),
            }),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                url = "/api/v1/module2/evaluations"
                payload = self.request.model_dump(mode="json")
                response = await client.post(url, json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                again = await client.post(url, json=payload)
                fetched = await client.get(f"{url}/{self.request.run_id}")
        run = response.json()
        self.assertEqual(again.json(), run)
        self.assertEqual(fetched.json(), run)
        self.assertEqual([item["role"] for item in run["initial"]], ["A", "B"])
        self.assertEqual(len(self.model_calls), 2)
        self.assertEqual(self.model_calls[0], self.model_calls[1])
        self.assertNotIn("request_snapshot", run)
        a, b = run["initial"]
        self.assertGreater(Decimal(a["judgment"]["total"]), Decimal(b["judgment"]["total"]))
        self.assertEqual(a["attempts"][0]["output_tokens"], 25)
        self.assertEqual(a["attempts"][0]["model_id"], "gemini-3.5-flash-lite")
        self.assertEqual(b["attempts"][0]["model_id"], "gemini-3.8-flash")

    async def test_invalid_evidence_retries_once_then_records_failure_with_no_mark(self):
        self.invalid_a = True
        run = await start_evaluation(self.store, self.evaluator, self.request, self.rubric)
        a, b = run.initial
        self.assertIsNone(a.judgment)
        self.assertEqual(a.failure_reason, "INVALID_JUDGMENT")
        self.assertEqual(len(a.attempts), 2)
        self.assertIsNotNone(b.judgment)

    async def test_unapproved_answer_is_rejected_before_any_model_call(self):
        self.request.answer.approval_status = "PENDING"
        with self.assertRaises(HTTPException) as error:
            await start_evaluation(self.store, self.evaluator, self.request, self.rubric)
        self.assertEqual(error.exception.status_code, 422)
        self.assertEqual(self.model_calls, [])

    async def test_revision_is_score_masked_and_cannot_repeat(self):
        initial = await start_evaluation(self.store, self.evaluator, self.request, self.rubric)
        criterion = self.rubric.question.criteria[0].id
        common = {
            "run_id": initial.run_id, "assessment_id": initial.assessment_id, "question_id": initial.question_id,
            "transcript_version": initial.transcript_version, "rubric_id": initial.rubric_id,
            "rubric_version": initial.rubric_version,
        }
        dispute = {
            "criterion_id": criterion, "peer_justification": "The definition omits supporting detail.",
            "verification_question": "Does the transcript explain the definition?",
        }
        a = DisputePacket(**common, recipient="A", criteria=[{**dispute, "peer_evidence_span_ids": []}])
        b = DisputePacket(**common, recipient="B", criteria=[{**dispute, "peer_evidence_span_ids": ["L1-S1"]}])
        disclosed = a.model_copy(deep=True)
        disclosed.criteria[0].peer_justification = "The peer gave one mark."
        with self.assertRaises(HTTPException) as error:
            await revise_evaluation(self.store, self.evaluator, initial.run_id, disclosed, b)
        self.assertEqual(error.exception.status_code, 422)
        self.assertEqual(len(self.model_calls), 2)

        revised = await revise_evaluation(self.store, self.evaluator, initial.run_id, a, b)
        self.assertEqual(revised.initial, initial.initial)
        self.assertEqual([item.revision_decision for item in revised.revision], ["REVISED", "RETAINED"])
        self.assertLess(revised.revision[0].judgment.total, initial.initial[0].judgment.total)
        self.assertEqual(await revise_evaluation(self.store, self.evaluator, initial.run_id, a, b), revised)
        self.assertEqual(len(self.model_calls), 4)
