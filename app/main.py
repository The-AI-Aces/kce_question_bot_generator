import os
import sys
import json
import secrets
import requests
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import FastAPI, Request, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from supabase import create_client
from dotenv import load_dotenv

from test_logic import create_test, get_dashboard_data
from code_harness import build_java_harness, build_cpp_harness, infer_category
from routers.syllabus import router as syllabus_router
import chat_history
from config import call_ollama_chat

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY"))

DASHBOARD_USERNAME = os.getenv("DASHBOARD_USERNAME", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "changeme")

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(syllabus_router)

templates_dir = Path(__file__).resolve().parent / "templates"
static_dir = Path(__file__).resolve().parent / "static"

templates = Jinja2Templates(directory=templates_dir)
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

PISTON_URL = "https://emkc.org/api/v2/piston/execute"
AUTO_GRADABLE = {"python", "javascript", "java", "cpp"}
PISTON_LANG_MAP = {
    "python": {"language": "python", "version": "3.10.0"},
    "javascript": {"language": "javascript", "version": "18.15.0"},
    "java": {"language": "java", "version": "15.0.2"},
    "cpp": {"language": "cpp", "version": "10.2.0"},
}

SESSION_COOKIE_NAME = "kce_session"
ACTIVE_SESSIONS = {}


def get_current_user(request: Request) -> str:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    username = ACTIVE_SESSIONS.get(token) if token else None
    if not username:
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": f"/login?next={request.url.path}"},
        )
    return username


def get_current_user_api(request: Request) -> str:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    username = ACTIVE_SESSIONS.get(token) if token else None
    return username or "anonymous"


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/chat"):
    return templates.TemplateResponse(request=request, name="login.html", context={"next_url": next, "error": None})


@app.post("/login")
async def login_submit(request: Request):
    form = await request.form()
    username = form.get("username", "")
    password = form.get("password", "")
    next_url = form.get("next") or "/chat"

    if secrets.compare_digest(username, DASHBOARD_USERNAME) and secrets.compare_digest(password, DASHBOARD_PASSWORD):
        token = secrets.token_urlsafe(32)
        ACTIVE_SESSIONS[token] = username
        response = RedirectResponse(url=next_url, status_code=303)
        response.set_cookie(SESSION_COOKIE_NAME, token, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 7)
        return response

    return templates.TemplateResponse(
        request=request, name="login.html", context={"next_url": next_url, "error": "Incorrect username or password."}, status_code=401
    )


@app.get("/logout")
def logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token in ACTIVE_SESSIONS:
        del ACTIVE_SESSIONS[token]
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response


def get_test(test_id: str):
    try:
        result = supabase.table("tests").select("*").eq("id", test_id).single().execute()
        if result.data:
            return result.data
    except Exception as e:
        print(f"Supabase get_test notice: {e}")

    from test_logic import LOCAL_TESTS as t_tests
    from generate_test import LOCAL_TESTS as g_tests
    return t_tests.get(test_id) or g_tests.get(test_id)


def grade_mcq(questions, answers):
    score = 0
    for i, q in enumerate(questions):
        submitted = answers.get(f"answer_{i}", "")
        if submitted.strip().upper() == str(q.get("correct_answer", "")).strip().upper():
            score += 1
    return score, len(questions)


def grade_open_ended(questions, answers):
    graded_prompt_items = []
    for i, q in enumerate(questions):
        submitted = answers.get(f"answer_{i}", "")
        graded_prompt_items.append({
            "question": q["question"],
            "expected_points": q.get("expected_answer_points", ""),
            "submitted_answer": submitted,
        })

    prompt = (
        "Grade each answer as correct (1) or incorrect (0) based on whether it covers "
        "the expected points, even loosely. Be lenient — partial understanding counts as correct.\n"
        f"Items: {json.dumps(graded_prompt_items)}\n\n"
        'Return ONLY JSON: {"scores": [1, 0, 1, ...]} matching the order given.'
    )
    result = call_ollama_chat(prompt, response_json=True)
    scores = result.get("scores", [])
    return sum(scores), len(questions)


def build_harness(language, code, function_name, test_input, expected_output=None):
    input_json = json.dumps(test_input)

    if language == "python":
        return f"""
{code}

import json
args = json.loads('''{input_json}''')
result = {function_name}(**args) if isinstance(args, dict) else {function_name}(*args)
print(json.dumps(result))
"""
    elif language == "javascript":
        return f"""
{code}

const args = {input_json};
const result = {function_name}(...Object.values(args));
console.log(JSON.stringify(result));
"""
    elif language == "java":
        return build_java_harness(code, function_name, test_input, expected_output)
    elif language == "cpp":
        return build_cpp_harness(code, function_name, test_input, expected_output)
    return None


def run_on_piston(language, source_code):
    try:
        lang_info = PISTON_LANG_MAP.get(language, {"language": language, "version": "*"})
        payload = {
            "language": lang_info["language"],
            "version": lang_info["version"],
            "files": [{"content": source_code}],
        }
        resp = requests.post(PISTON_URL, json=payload, timeout=3)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"Piston API notice: {e}")
        return {}


def grade_coding_question(question, language, code):
    test_cases = question.get("test_cases", [])
    total = len(test_cases)

    if language not in AUTO_GRADABLE:
        return None, total, "not_auto_graded"

    passed = 0
    for tc in test_cases:
        try:
            harness = build_harness(language, code, question["function_name"], tc["input"], tc["expected_output"])
            result = run_on_piston(language, harness)

            compile_stage = result.get("compile", {})
            if compile_stage.get("code") not in (None, 0):
                continue

            stdout = result.get("run", {}).get("output", "").strip()
            actual = json.loads(stdout) if stdout else None
        except Exception:
            actual = None

        if actual == tc["expected_output"]:
            passed += 1

    return passed, total, None


@app.post("/api/run-sample-tests")
async def api_run_sample_tests(request: Request):
    body = await request.json()
    language = body.get("language", "python")
    code = body.get("code", "")
    function_name = body.get("function_name", "")
    test_cases = body.get("test_cases", [])

    results = []
    for tc in test_cases:
        try:
            harness = build_harness(language, code, function_name, tc.get("input"), tc.get("expected_output"))
            res = run_on_piston(language, harness)
            stdout = res.get("run", {}).get("output", "").strip()
            stderr = res.get("run", {}).get("stderr", "").strip() or res.get("compile", {}).get("stderr", "").strip()
            actual = json.loads(stdout) if stdout else None
            passed = (actual == tc.get("expected_output"))
            results.append({
                "input": tc.get("input"),
                "expected_output": tc.get("expected_output"),
                "actual_output": actual if stdout else (stderr or "No output"),
                "passed": passed,
                "error": stderr if not stdout else None
            })
        except Exception as e:
            results.append({
                "input": tc.get("input"),
                "expected_output": tc.get("expected_output"),
                "actual_output": str(e),
                "passed": False,
                "error": str(e)
            })

    return {"results": results}


@app.get("/test/{test_id}", response_class=HTMLResponse)
def show_test(request: Request, test_id: str):
    test = get_test(test_id)
    if not test:
        return HTMLResponse("Test not found", status_code=404)
    return templates.TemplateResponse(request=request, name="test.html", context={"test": test, "questions": test["questions"]})


@app.post("/test/{test_id}/submit", response_class=HTMLResponse)
async def submit_test(request: Request, test_id: str):
    form = await request.form()
    respondent_name = form.get("respondent_name", "Anonymous")
    violation_reason = form.get("violation_reason", "").strip() or None

    test = get_test(test_id)
    questions = test["questions"]
    is_coding_test = bool(questions) and "starter_code" in questions[0]

    answers = {}
    total_score = 0
    total_possible = 0
    pending_manual_review = False

    if is_coding_test:
        for i, q in enumerate(questions):
            language = form.get(f"language_{i}", "python")
            code = form.get(f"code_{i}", "")
            answers[f"answer_{i}"] = {"language": language, "code": code}

            passed, total, _ = grade_coding_question(q, language, code)
            total_possible += total
            if passed is None:
                pending_manual_review = True
            else:
                total_score += passed
    else:
        answers = {k: v for k, v in form.items() if k.startswith("answer_")}
        if questions and "options" in questions[0]:
            total_score, total_possible = grade_mcq(questions, answers)
        else:
            total_score, total_possible = grade_open_ended(questions, answers)

    try:
        supabase.table("test_attempts").insert({
            "test_id": test_id,
            "respondent_name": respondent_name,
            "answers": answers,
            "score": total_score,
            "total": total_possible,
            "violation_reason": violation_reason,
        }).execute()
    except Exception as e:
        print(f"Supabase test_attempts insert notice: {e}")

    return templates.TemplateResponse(request=request, name="result.html", context={
        "respondent_name": respondent_name,
        "score": total_score,
        "total": total_possible,
        "pending_manual_review": pending_manual_review,
        "violation_reason": violation_reason,
    })


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, username: str = Depends(get_current_user)):
    tests = get_dashboard_data()
    ngrok_base = os.getenv("NGROK_BASE_URL", "")
    return templates.TemplateResponse(request=request, name="dashboard.html", context={
        "tests": tests, "ngrok_base": ngrok_base
    })


@app.post("/dashboard/generate-async")
async def dashboard_generate_async(request: Request, username: str = Depends(get_current_user)):
    form = await request.form()
    prompt = form.get("prompt", "")
    if prompt:
        create_test(prompt)
    return RedirectResponse(url="/dashboard", status_code=303)


@app.get("/", response_class=RedirectResponse)
def root():
    return RedirectResponse(url="/chat", status_code=303)


@app.get("/chat", response_class=HTMLResponse)
def chat_page(request: Request, username: str = Depends(get_current_user)):
    return templates.TemplateResponse(request=request, name="chat.html", context={})


@app.post("/api/generate-test")
async def api_generate_test(request: Request, username: str = Depends(get_current_user_api)):
    body = await request.json()
    prompt = body.get("prompt", "")
    if not prompt:
        return {"error": "No prompt given"}

    try:
        test_id = create_test(prompt)
    except Exception as e:
        return {"error": str(e)}

    ngrok_base = os.getenv("NGROK_BASE_URL", "http://localhost:8000")
    return {"test_id": test_id, "link": f"{ngrok_base}/test/{test_id}"}


@app.get("/api/scores")
def api_scores(username: str = Depends(get_current_user_api)):
    tests = get_dashboard_data()
    return {"tests": tests}


@app.post("/api/chat-history/new")
async def api_new_chat_session(request: Request, username: str = Depends(get_current_user_api)):
    body = await request.json()
    first_message = body.get("first_message", "")
    category = body.get("category", "test_gen")
    session_id = chat_history.create_session(first_message, category=category)
    return {"session_id": session_id}


@app.post("/api/chat-history/{session_id}/save")
async def api_save_chat_session(session_id: str, request: Request, username: str = Depends(get_current_user_api)):
    body = await request.json()
    messages = body.get("messages", [])
    category = body.get("category", None)
    chat_history.save_session_messages(session_id, messages, category=category)
    return {"status": "saved"}


@app.get("/api/chat-history")
def api_list_chat_sessions(category: str = None, username: str = Depends(get_current_user_api)):
    return {"sessions": chat_history.list_sessions(category=category)}


@app.get("/api/chat-history/{session_id}")
def api_get_chat_session(session_id: str, username: str = Depends(get_current_user_api)):
    session = chat_history.get_session(session_id)
    if not session:
        return {"error": "Session not found"}
    return session


@app.delete("/api/chat-history/{session_id}")
def api_delete_chat_session(session_id: str, username: str = Depends(get_current_user_api)):
    chat_history.delete_session(session_id)
    return {"status": "deleted"}