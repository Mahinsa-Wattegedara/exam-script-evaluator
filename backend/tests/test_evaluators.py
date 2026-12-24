import asyncio
import json
import os
from copy import deepcopy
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
from app.services.evaluation_runs import EvaluationRunStore, enqueue_evaluation, revise_evaluation
from app.services.evaluation_worker import process_next_evaluation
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
        self.worker_store = EvaluationRunStore(self.db)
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
            self.assertEqual(request.url.params["external_question_id"], "eq.q1")
            return httpx.Response(200, json=[{"question_id": "internal-q1"}])
        if path.endswith("/rubrics"):
            if "version" in request.url.params:
                self.assertEqual(request.url.params["version"], "eq.1")
            else:
                self.assertEqual(request.url.params["limit"], "1")
            return httpx.Response(200, json=[{
                "rubric_id": self.rubric.rubricId, "version": 1, "approved_at": "2026-10-01T00:00:00Z",
                "approved_by_username": "teacher-one", "approved_snapshot": self.rubric.question.model_dump(),
            }])
        if path.endswith("/rpc/claim_module2_evaluation"):
            if not self.row or self.row["queue_status"] != "QUEUED":
                return httpx.Response(200, json=[])
            self.row.update(queue_status="RUNNING", claim_id=json.loads(request.content)["p_claim_id"])
            return httpx.Response(200, json=[self.row])
        self.assertTrue(path.endswith("/module2_evaluation_runs"))
        if request.method == "POST":
            if self.row is not None:
                return httpx.Response(201, json=[])
            self.row = {
                **json.loads(request.content), "created_at": "2026-10-01T00:00:00Z",
                "initial": None, "revision_packets": None, "revision": None, "queue_failure": None,
            }
        elif request.method == "PATCH" and "claim_id" in request.url.params:
            self.assertEqual(request.url.params["claim_id"], "eq." + self.row["claim_id"])
            self.assertEqual(request.url.params["queue_status"], "eq.RUNNING")
            self.assertEqual(request.url.params["initial"], "is.null")
            changes = json.loads(request.content)
            if "initial" in changes:
                self.assertEqual(len(changes["initial"]), 2)
            self.row.update(changes)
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
            self.assertEqual(self.row["queue_status"], "RUNNING")
            self.assertIsNone(self.row["initial"])
            self.assertIn("covers each criterion" if role_a else "claims and omissions", system)
            items = []
            prompt_rubric = json.loads(user.split("<approved_rubric>")[1].split("</approved_rubric>")[0])
            for criterion in prompt_rubric["criteria"]:
                mark = criterion["maxMarks"] if role_a else 0
                items.append({
                    "criterion_id": criterion["id"], "mark": mark, "coverage": "COVERED" if role_a else "MISSING",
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

    async def test_teacher_api_queues_job_and_worker_commits_isolated_roles(self):
        with (
            patch("app.services.rubric.approved_rubrics._resolve_env_var", return_value="https://database.example"),
            patch.dict(app.dependency_overrides, {
                require_teacher: lambda: SessionUserSchema(username="teacher-one", displayName="Teacher", role="TEACHER"),
                repository: lambda: ApprovedRubricRepository(self.db),
            }),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                url = "/api/v1/module2/evaluations"
                payload = self.request.model_dump(mode="json")
                response = await client.post(url, json=payload)
                self.assertEqual(response.status_code, 202, response.text)
                self.assertEqual(response.json()["status"], "QUEUED")
                self.assertIsNone(response.json()["initial"])
                again = await client.post(url, json=payload)
                self.assertEqual(again.json(), response.json())
                self.assertEqual(self.model_calls, [])
                self.assertTrue(await process_next_evaluation(self.worker_store, self.evaluator))
                self.assertFalse(await process_next_evaluation(self.worker_store, self.evaluator))
                fetched = await client.get(f"{url}/{self.request.run_id}")
        run = fetched.json()
        self.assertEqual(run["status"], "COMPLETED")
        self.assertEqual([item["role"] for item in run["initial"]], ["A", "B"])
        self.assertEqual(len(self.model_calls), 2)
        self.assertEqual(self.model_calls[0], self.model_calls[1])
        self.assertNotIn("request_snapshot", run)
        a, b = run["initial"]
        self.assertGreater(Decimal(a["judgment"]["total"]), Decimal(b["judgment"]["total"]))
        self.assertEqual(a["attempts"][0]["output_tokens"], 25)
        self.assertEqual(a["attempts"][0]["model_id"], "gemini-3.5-flash-lite")
        self.assertEqual(b["attempts"][0]["model_id"], "gemini-3.8-flash")

    async def test_part_uses_parent_approval_but_grades_only_its_own_criteria(self):
        question = self.rubric.question
        question.subquestions.append(question.subquestions[0].model_copy(update={
            "id": "q1b", "label": "Q1(b)", "prompt": "Sibling prompt", "originalAnswer": "Sibling answer",
            "maxMarks": 3,
        }))
        question.criteria.append(question.criteria[0].model_copy(update={
            "subquestionId": "q1b", "id": "C2", "maxMarks": 3, "allowedPartialCredits": [0, 3],
        }))
        question.maxMarks = 5
        question.modelAnswerText = "Combined reference including sibling material"
        self.request.answer.question_id = "q1a"
        self.request.mark_increment = "1"
        url = "/api/v1/module2/evaluations"
        lookup = f"{url}/rubric/{self.request.answer.assessment_id}"
        with (
            patch("app.services.rubric.approved_rubrics._resolve_env_var", return_value="https://database.example"),
            patch.dict(app.dependency_overrides, {
                require_teacher: lambda: SessionUserSchema(username="teacher-one", displayName="Teacher", role="TEACHER"),
                repository: lambda: ApprovedRubricRepository(self.db),
            }),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                preview = await client.get(f"{lookup}/q1a")
                self.assertEqual(preview.json()["question"]["maxMarks"], 2)
                self.assertEqual((await client.get(f"{lookup}/q1b?version=1")).json()["question"]["maxMarks"], 3)
                self.assertEqual((await client.get(f"{lookup}/q1")).json()["question"]["maxMarks"], 5)
                self.assertEqual((await client.get(f"{lookup}/q1z")).status_code, 422)
                payload = self.request.model_dump(mode="json")
                payload["answer"]["question_id"] = "q1z"
                self.assertEqual((await client.post(url, json=payload)).status_code, 422)
                self.assertIsNone(self.row)
                response = await client.post(url, json=self.request.model_dump(mode="json"))
                self.assertEqual(response.status_code, 202, response.text)
                self.assertEqual(self.row["rubric_snapshot"]["question"]["maxMarks"], 5)
                await process_next_evaluation(self.worker_store, self.evaluator)
                result = (await client.get(f"{url}/{self.request.run_id}")).json()
        self.assertEqual(result["question_id"], "q1a")
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(Decimal(result["initial"][0]["judgment"]["total"]), 2)
        self.assertEqual(len(self.model_calls), 2)
        for prompt in self.model_calls:
            self.assertNotIn("sibling", prompt.lower())
            self.assertNotIn("q1b", prompt)

    async def test_worker_starts_both_roles_and_waits_for_the_slower_role(self):
        await enqueue_evaluation(self.store, self.request, self.rubric)
        a_started = asyncio.Event()
        b_finished = asyncio.Event()
        release_a = asyncio.Event()
        mark = self.evaluator.mark

        async def staggered_mark(role, request, rubric):
            if role == "A":
                a_started.set()
                await release_a.wait()
                return await mark(role, request, rubric)
            await a_started.wait()
            outcome = await mark(role, request, rubric)
            b_finished.set()
            return outcome

        with patch.object(self.evaluator, "mark", side_effect=staggered_mark):
            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                tasks.create_task(process_next_evaluation(self.worker_store, self.evaluator))
                await b_finished.wait()
                pending = (await self.store.get(self.request.run_id)).summary()
                self.assertEqual(pending.status, "RUNNING")
                self.assertIsNone(pending.initial)
                release_a.set()

        completed = (await self.store.get(self.request.run_id)).summary()
        self.assertEqual([item.role for item in completed.initial], ["A", "B"])
        self.assertEqual(len(self.model_calls), 2)

    async def test_invalid_evidence_retries_once_then_records_failure_with_no_mark(self):
        self.invalid_a = True
        await enqueue_evaluation(self.store, self.request, self.rubric)
        await process_next_evaluation(self.worker_store, self.evaluator)
        run = (await self.store.get(self.request.run_id)).summary()
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.failure_reason, "EVALUATOR_FAILED")
        a, b = run.initial
        self.assertIsNone(a.judgment)
        self.assertEqual(a.failure_reason, "INVALID_JUDGMENT")
        self.assertEqual(len(a.attempts), 2)
        self.assertIsNotNone(b.judgment)

    async def test_unapproved_answer_is_rejected_before_any_model_call(self):
        self.request.answer.approval_status = "PENDING"
        with self.assertRaises(HTTPException) as error:
            await enqueue_evaluation(self.store, self.request, self.rubric)
        self.assertEqual(error.exception.status_code, 422)
        self.assertEqual(self.model_calls, [])

    async def prepare_dispute(self):
        await enqueue_evaluation(self.store, self.request, self.rubric)
        await process_next_evaluation(self.worker_store, self.evaluator)
        initial = (await self.store.get(self.request.run_id)).summary()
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
        return initial, a, b

    async def test_revision_branches_are_parallel_and_only_receive_their_own_inputs(self):
        initial, a, b = await self.prepare_dispute()
        started = {"A": asyncio.Event(), "B": asyncio.Event()}
        mark = self.evaluator.mark

        async def check_branch(role, request, rubric, *, own_initial, packet):
            index = 0 if role == "A" else 1
            self.assertEqual(own_initial, initial.initial[index].judgment)
            self.assertEqual(packet, (a, b)[index])
            self.assertEqual(request, self.request)
            self.assertEqual(rubric, self.rubric)
            started[role].set()
            await started["B" if role == "A" else "A"].wait()
            return await mark(role, request, rubric, own_initial=own_initial, packet=packet)

        with patch.object(self.evaluator, "mark", side_effect=check_branch):
            async with asyncio.timeout(5):
                revised = await revise_evaluation(self.store, self.evaluator, initial.run_id, a, b)
        self.assertEqual([item.role for item in revised.revision], ["A", "B"])
        self.assertEqual(revised.revision[1].judgment, initial.initial[1].judgment)

    async def test_simulator_is_dev_only_teacher_scoped_and_does_not_consume_revision(self):
        initial, a, b = await self.prepare_dispute()
        # Simulate a fully matching pair, which a real moderator cannot dispute.
        matching = deepcopy(self.row["initial"][0]["judgment"])
        for item in matching["criteria"]:
            item["justification"] = "initial B"
        self.row["initial"][1]["judgment"] = matching
        with self.assertRaises(HTTPException) as error:
            await revise_evaluation(self.store, self.evaluator, initial.run_id, a, b)
        self.assertEqual(error.exception.status_code, 422)
        original = deepcopy(self.row)
        url = f"/api/v1/module2/evaluations/{initial.run_id}/simulate"
        payload = {"for_a": a.model_dump()["criteria"], "for_b": b.model_dump()["criteria"]}
        teacher = SessionUserSchema(username="teacher-one", displayName="Teacher", role="TEACHER")
        with (
            patch.dict(os.environ, APP_ENV="production"),
            patch("app.services.rubric.approved_rubrics._resolve_env_var", return_value="https://database.example"),
            patch("app.routes.evaluations.create_evaluation_provider", return_value=self.provider),
            patch.dict(app.dependency_overrides, {
                require_teacher: lambda: teacher,
                repository: lambda: ApprovedRubricRepository(self.db),
            }),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                self.assertEqual((await client.post(url, json=payload)).status_code, 404)
                os.environ["APP_ENV"] = "development"
                teacher = teacher.model_copy(update={"username": "other-teacher"})
                self.assertEqual((await client.post(url, json=payload)).status_code, 404)
                teacher = teacher.model_copy(update={"username": "teacher-one"})
                leaked = deepcopy(payload)
                leaked["for_a"][0]["peer_justification"] = "The peer gave two marks."
                self.assertEqual((await client.post(url, json=leaked)).status_code, 422)
                self.assertEqual(len(self.model_calls), 2)
                response = await client.post(url, json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual([o["revision_decision"] for o in response.json()["revision"]], ["REVISED", "RETAINED"])
                self.assertEqual(self.row, original)
                self.assertEqual(len(self.model_calls), 4)

    async def test_revision_is_score_masked_and_cannot_repeat(self):
        initial, a, b = await self.prepare_dispute()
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
        changed = a.model_copy(deep=True)
        changed.criteria[0].verification_question = "Is the definition complete?"
        with self.assertRaises(HTTPException) as error:
            await revise_evaluation(self.store, self.evaluator, initial.run_id, changed, b)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(len(self.model_calls), 4)
