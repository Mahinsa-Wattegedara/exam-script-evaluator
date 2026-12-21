"""Run the real Assessments page against the local synthetic feedback fixture."""

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
from subprocess import Popen
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.schemas.auth import SessionUserSchema
from app.routes.feedback import router
from app.services.feedback import api_dependencies as api
from app.services.feedback.service import FeedbackService
from test_feedback_api import ControlledRouteOriginals, FeedbackAPITests


HOST = "127.0.0.1"
FRONTEND_PORT = 3001
BACKEND_PORT = 8002
STUDENT_ID = "synthetic-student"
COOKIE = "scriptx_feedback_demo_session"
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


class SessionRequest(BaseModel):
    token: str


def make_app(token):
    fixture = FeedbackAPITests()
    fixture.install_fixture()
    teacher = SessionUserSchema(
        username=fixture.rubric.approvedBy, displayName="Synthetic teacher", role="TEACHER",
    )
    app = FastAPI()
    app.include_router(router)

    async def get_teacher(authorization: Annotated[str | None, Header()] = None):
        if authorization != f"Bearer {token}":
            raise HTTPException(401, "A feedback demo session is required.")
        return teacher

    @app.post("/api/v1/auth/session")
    def session(request: SessionRequest):
        if request.token != token:
            raise HTTPException(401, "A feedback demo session is required.")
        return {"authenticated": True, "user": teacher}

    async def read_rubric(assessment_id, question_id, username, *, latest):
        rubric = fixture.rubric
        if latest and (assessment_id, question_id, username) == (rubric.assessmentId, rubric.questionId, teacher.username):
            return [rubric]
        return []

    @asynccontextmanager
    async def repository():
        yield SimpleNamespace(read=read_rubric)

    @asynccontextmanager
    async def template_service():
        yield FeedbackService()

    app.dependency_overrides.update({
        api.require_feedback_teacher: get_teacher,
        api.get_feedback_sources: lambda: fixture.sources,
        api.get_feedback_rubric_repository: lambda: repository,
        api.get_feedback_service: lambda: template_service,
    })
    ControlledRouteOriginals(
        app, lambda username: (fixture.sources.scope, fixture.sources.fixture) if username == teacher.username else None,
    )
    return app, browser_fixture(fixture, teacher.username)


def browser_fixture(case, username):
    approved = case.rubric.model_dump(mode="json")
    answer = case.sources.fixture
    question = approved["question"]
    rubric = {key: approved[key] for key in ("questionId", "rubricId", "version", "approvedAt", "approvedBy")}
    rubric.update({key: question[key] for key in ("modelAnswerText", "subquestions", "criteria")}, approved=True)
    script_id = "synthetic-script"
    region_id = "synthetic-region"
    scope = {
        "assessmentId": answer.assessment_id, "questionId": answer.question_id, "studentId": STUDENT_ID,
        "scriptId": script_id, "answerId": answer.answer_id, "transcriptVersion": answer.transcript_version,
        "markingEvidence": {row.criterion_id: list(row.evidence_span_ids) for row in answer.criteria},
    }
    return {
        "state": {
            "assessment": {"id": answer.assessment_id, "title": "Synthetic Q1 feedback test",
                           "course": "Object Oriented Programming", "retentionDays": 7,
                           "questions": [{"id": answer.question_id, **{key: question[key] for key in ("number", "prompt", "maxMarks")}}]},
            "rubrics": [rubric],
            "identityMap": [{"realStudentId": STUDENT_ID, "pseudonymousCode": answer.script_code}],
            "scripts": [{"id": script_id, "pseudonymousCode": answer.script_code, "images": [],
                         "pagesConfirmed": True, "mappingConfirmed": True, "uploadedAt": approved["approvedAt"],
                         "batchStatus": "COMPLETE"}],
            "regions": [{"id": region_id, "scriptId": script_id, "imageId": "synthetic-image",
                          "questionId": answer.question_id, "sequenceOrder": 0,
                          "bbox": {"x": 0, "y": 0, "width": 25, "height": 25}}],
            "answers": [{"id": answer.answer_id, "scriptId": script_id, "questionId": answer.question_id,
                         "regionIds": [region_id], "activeVersion": answer.transcript_version,
                         "blankDetected": False, "blankConfirmed": False, "routingStatus": "READY_FOR_AI",
                         "versions": [{"version": answer.transcript_version, "approvalStatus": "APPROVED",
                                       "extractionStatus": "EXTRACTED", "flags": [], "ocrEngine": "synthetic",
                                       "createdAt": approved["approvedAt"], "rawText": answer.approved_transcript,
                                       "spans": [{"id": span.span_id, "line": line, "text": span.text,
                                                  "regionId": region_id, "confidence": "HIGH"}
                                                 for line, span in enumerate(answer.evidence_spans, start=1)]}]}],
        },
        "sources": {
            "session": {"username": username, "epoch": "synthetic-feedback-session"},
            "answers": [scope],
            "exactRubric": {"assessmentId": answer.assessment_id, "questionId": answer.question_id,
                            "rubricId": answer.rubric_id, "version": answer.rubric_version,
                            "criteria": {row.criterion_id: {"maximum": str(row.max_marks),
                                "options": [{"decimal": str(mark), "projected": float(mark)}
                                            for mark in row.allowed_partial_marks]} for row in answer.criteria}},
        },
    }


def copy_frontend(destination, fixture):
    for directory in ("src", "public"):
        shutil.copytree(FRONTEND / directory, destination / directory)
    for filename in ("package.json", "tsconfig.json", "postcss.config.mjs", "next.config.ts", "AGENTS.md"):
        shutil.copy2(FRONTEND / filename, destination / filename)
    src = destination / "src"
    for file in src.rglob("*.ts"):
        content = file.read_text(encoding="utf-8")
        if "ese_session_jwt" in content:
            file.write_text(content.replace("ese_session_jwt", COOKIE), encoding="utf-8")
    (src / "lib" / "feedback-demo.json").write_text(json.dumps(fixture), encoding="utf-8")
    seed = src / "lib" / "seed.ts"
    seed.write_text('import demo from "./feedback-demo.json";\n' + seed.read_text(encoding="utf-8").replace(
        "export function buildSeed()", "function buildDefaultSeed()",
    ) + "\nexport function buildSeed(): State { return { ...buildDefaultSeed(), ...structuredClone(demo.state) } as State; }\n", encoding="utf-8")
    page = src / "app" / "assessments" / "page.tsx"
    page.write_text('import demo from "@/lib/feedback-demo.json";\n' + page.read_text(encoding="utf-8").replace(
        "<TeacherAssessmentOverview />", "<TeacherAssessmentOverview feedbackSources={demo.sources} />",
    ), encoding="utf-8")
    layout = src / "app" / "layout.tsx"
    content = layout.read_text(encoding="utf-8")
    font_declarations = content.index("const inter =")
    metadata = content.index("export const metadata")
    layout.write_text((content[:font_declarations] + content[metadata:]).replace(
        'import { Inter, Plus_Jakarta_Sans } from "next/font/google";\n', "",
    ).replace(' className={`${inter.variable} ${plusJakartaSans.variable}`}', "").replace(
        'className={`${inter.className} antialiased`}', 'className="antialiased"',
    ), encoding="utf-8")
    route = src / "app" / "feedback-demo"
    route.mkdir()
    (route / "route.ts").write_text(f'''import {{ NextResponse }} from "next/server";

export function GET(request: Request) {{
  const response = NextResponse.redirect(new URL("/assessments", request.url));
  response.cookies.set("{COOKIE}", process.env.SCRIPTX_FEEDBACK_DEMO_TOKEN!, {{
    httpOnly: true, sameSite: "strict", path: "/",
  }});
  return response;
}}
''', encoding="utf-8")


def main():
    node = shutil.which("node")
    next_cli = FRONTEND / "node_modules" / "next" / "dist" / "bin" / "next"
    if not node or not next_cli.is_file():
        raise SystemExit("Install Node and run npm ci in frontend before starting the demo.")
    token = secrets.token_urlsafe(32)
    app, fixture = make_app(token)
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=BACKEND_PORT))
    build_cache = FRONTEND / ".next"
    build_cache.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="assessment-feedback-", dir=build_cache) as directory:
        project = Path(directory)
        copy_frontend(project, fixture)
        env = os.environ | {"BACKEND_URL": f"http://{HOST}:{BACKEND_PORT}", "NEXT_TELEMETRY_DISABLED": "1",
                            "SCRIPTX_FEEDBACK_DEMO_TOKEN": token}
        thread = Thread(target=server.run, daemon=True)
        thread.start()
        command = [node, str(next_cli), "dev", "--webpack", "--hostname", HOST, "--port", str(FRONTEND_PORT)]
        print(f"Open http://localhost:{FRONTEND_PORT}/feedback-demo once Next.js is ready.", flush=True)
        try:
            with Popen(command, cwd=project, env=env) as frontend:
                try:
                    status = frontend.wait()
                except KeyboardInterrupt:
                    frontend.terminate()
                else:
                    if status:
                        raise SystemExit(status)
        finally:
            server.should_exit = True
            thread.join(timeout=5)


if __name__ == "__main__":
    main()
