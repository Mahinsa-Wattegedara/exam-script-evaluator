# Module 2 independent evaluation

Evaluator A checks criterion coverage. Evaluator B checks claims and omissions.
Each receives its own direct Gemini request with the same approved rubric and
transcript. Both apply the approved scores and accept valid paraphrases.

## Run a sample

1. Apply `007_module2_evaluation_runs.sql` after the approved rubric migration
   in your Supabase project.
2. Set `GEMINI_API_KEY` in `backend/.env`. Evaluator A defaults to
   `gemini-3.5-flash-lite` and B to `gemini-3.8-flash`. To change
   both, set `EVALUATOR_MODEL`. A role-specific `EVALUATOR_A_MODEL` or
   `EVALUATOR_B_MODEL` takes precedence for that role.
3. Sign in as the teacher who owns the assessment. Open the backend Swagger
   UI at `http://127.0.0.1:8000/docs` and authorize with the teacher bearer token.
4. Use `POST /api/v1/module2/evaluations` with a new UUID for `run_id`, an
   `AnswerReady` object exported from the teacher workspace for `answer`, and
   the integer `rubric_version`. Set `mark_increment` to `"0.5"` (default) or
   `"1"`. The server retrieves the full approved rubric for the assessment,
   question and version in the request. The teacher workspace supplies
   transcript approval through its existing export.
5. Read the pair with `GET /api/v1/module2/evaluations/{run_id}`. An identical
   POST with the same UUID returns the existing run. A deliberate regrade uses
   a new UUID. The teacher API uses the assessment owner to scope access.

Each completed round has two outcomes with marks, evidence IDs, uncertainty
flags, model and prompt versions, generation settings, and provider token
usage when available. Marks are decimal strings in the response. A failed
evaluator has a reason code and null judgment. A null `initial` means the run
was reserved and the pair has yet to be committed. The run uses the input and
rubric snapshots it reserved, including when a revision runs later.

## Provider selection

The grading service calls the `EvaluationProvider` strategy. The factory reads
`EVALUATOR_PROVIDER` and currently supplies the Gemini adapter. An additional
grading provider can be registered in the factory without changing either
evaluator. OCR has its own `OCR_PROVIDER` selector and defaults to Gemini.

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

Module 3 owns the threshold, acceptance, teacher routing, model-call budget
and recovery of interrupted work. The standalone API reserves the run ID
before any provider call and leaves that reservation readable if interrupted.
Use a new run ID for a deliberate retry of an abandoned standalone run.

Run the evaluator tests from `backend/` with
`python -m unittest discover -s tests -p test_evaluators.py`. The tests use
typed sample answers and mock HTTP calls.
