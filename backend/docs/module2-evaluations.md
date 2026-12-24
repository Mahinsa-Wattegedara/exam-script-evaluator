# Module 2 independent evaluation

Evaluator A checks criterion coverage. Evaluator B checks claims and omissions.
Each receives its own direct Gemini request with the same approved rubric and
transcript. Both apply the approved scores and accept valid paraphrases.

## Initial grading orchestration

The worker claims one Supabase job and invokes the LangGraph workflow in
`app/services/evaluation_graph.py`. Two parallel nodes receive only the approved
input snapshots. Each calls the Python evaluator for its own role. The collection
node waits for both outcomes and returns them in A, B order to the worker for
one database write. Supabase owns queue recovery. The graph has no persistent
checkpointer and does not retry model calls outside the evaluator's retry policy.
The same graph also runs controlled revisions through the Module 3 handoff below.

## Run a sample

1. Apply `007_module2_evaluation_runs.sql` and then
   `008_module2_evaluation_queue.sql` after the approved rubric migration in
   your Supabase project.
2. Set `GEMINI_API_KEY` in `backend/.env`. Evaluator A defaults to
   `gemini-3.5-flash-lite` and B to `gemini-3.8-flash`. To change
   both, set `EVALUATOR_MODEL`. A role-specific `EVALUATOR_A_MODEL` or
   `EVALUATOR_B_MODEL` takes precedence for that role.
3. Run one worker alongside the API with
   `python -m app.services.evaluation_worker` from `backend/`. The local
   launchers also start it. Sign in as the teacher who owns the assessment and
   open **Evaluations**, or use Swagger at `http://127.0.0.1:8000/docs` with
   the teacher bearer token.
4. Use `POST /api/v1/module2/evaluations` with a new UUID for `run_id`, an
   `AnswerReady` object exported from the teacher workspace for `answer`, and
   the integer `rubric_version`. Set `mark_increment` to `"0.5"` (default) or
   `"1"`. The server retrieves the full approved rubric for the assessment,
   question and version in the request. The teacher workspace supplies
   transcript approval through its existing export.
5. The POST returns HTTP 202 as soon as the job is durably queued. Read its
   status and judgments with `GET /api/v1/module2/evaluations/{run_id}`. The
   teacher page polls this endpoint. An identical POST with the same UUID
   returns the existing run. A deliberate regrade uses a new UUID.

Each completed round has two outcomes with marks, evidence IDs, uncertainty
flags, model and prompt versions, generation settings, and provider token
usage when available. Marks are decimal strings in the response. A failed
evaluator has a reason code and null judgment. An initial job moves through
`QUEUED`, `RUNNING`, and `COMPLETED` or `FAILED`. The worker uses the
transcript and exact rubric snapshots captured when the teacher queued it.
The same snapshots are used for a later revision.

The database permits one active worker claim across processes. When a worker
stops without finishing a job, the next running worker marks it failed after
its three-minute claim expires and proceeds with the queue. This avoids
automatically repeating Gemini calls whose outcomes could have been lost.
The teacher can submit a new run to try again.

## Provider selection

The grading service calls the `EvaluationProvider` strategy. The factory reads
`EVALUATOR_PROVIDER` and currently supplies the Gemini adapter. An additional
grading provider can be registered in the factory without changing either
evaluator. OCR has its own `OCR_PROVIDER` selector and defaults to Gemini.

## Development dispute simulator

Use the local launchers or set `APP_ENV=development` before starting FastAPI
and use `npm run dev` for Next.js. Leave APP_ENV unset or set it to production
on deployed servers. Open a completed run without a revision in Evaluations
and expand **Simulate dispute** below the initial judgments.

Select criteria, check the peer citations and enter qualitative notes for
each recipient plus a shared verification question per criterion. Submit to
call Gemini directly through the revision graph. This uses real API tokens.
Each preview starts from the saved initial pair, even for matching criteria.
It never writes packets or marks, consumes a real revision or chains previews.
The moderator path still requires an actual disagreement.

## Module 3 handoff

Use the initial pair after it has been committed. When Module 3 decides a
dispute is eligible, call the server-side `revise_evaluation` function in
`app.services.evaluation_runs` with one `DisputePacket` per evaluator.
Packets identify the run, assessment, question, transcript and rubric versions
and the receiving role. Each item contains a disputed criterion ID, peer
citations, a short qualitative justification and a verification question.
Phrase the prose qualitatively and use dedicated ID fields for references.
The boundary checks citations against the peer's committed judgment and
rejects known score and model disclosures in prose. Each evaluator sees only
its own judgment and its packet. The revision pair is committed separately and
each outcome records a retained or revised decision and its reason.

Module 3 owns the threshold, acceptance, teacher routing and batch model-call
budget. The queue covers the initial evaluator pair. The server-side caller
awaits the revision directly. After validation and a single database claim,
LangGraph gives each parallel node the pinned snapshots, its own initial
judgment and its own masked packet. The join returns both outcomes for one
write. Identical deliveries return the stored state without new calls. A
different second request is rejected. An interruption after the claim requires
manual review because the graph does not resume an incomplete revision.

Run the evaluator tests from `backend/` with
`python -m unittest discover -s tests -p test_evaluators.py`. The tests use
typed sample answers and mock HTTP calls.
