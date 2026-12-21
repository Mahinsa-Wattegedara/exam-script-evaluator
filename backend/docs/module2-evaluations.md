# Module 2 independent evaluation

Evaluator A checks criterion coverage. Evaluator B checks claims and omissions.
Each receives its own direct Gemini request with the same approved rubric and
transcript. Both apply the approved scores and accept valid paraphrases.

## Run a sample

1. Apply `007_module2_evaluation_runs.sql`, `008_module2_evaluation_queue.sql`,
   and `009_module2_moderation.sql` after the approved rubric migration in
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

## Moderator workflow

The backend worker owns moderation. It compares committed initial judgments,
recomputes totals, applies the configured 20% threshold, and routes direct
referrals without averaging scores. Eligible criterion disputes receive one
recipient-specific evidence packet per evaluator and one bounded revision round.
The worker commits packet and revision state with claim ownership checks and
records append-only protocol messages through service-role database RPCs.

The run stores the exact moderation policy version and resolved values. The
policy supports automatic acceptance, audit sampling, release control, and the
configured dispute threshold. A provisionally accepted run is still subject to
the configured audit/release controls. Processing failures, invalid citations,
uncertainty, and persistent disagreement route to review.

The API response exposes moderation state, reason codes, evidence references,
and packet/revision progress. It does not expose moderator-generated numeric
marks. A client cannot trigger a second revision.

Run the evaluator and moderator tests from `backend/` with
`python -m unittest discover -s tests -p 'test_*evaluators*.py'` and
`python -m unittest discover -s tests -p 'test_*moderator*.py'`. The tests use
typed samples and mock HTTP calls.
