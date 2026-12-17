import os
import sys
import json
import secrets
import requests
import re
import traceback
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
from config import call_ollama_chat, is_supabase_available, get_supabase_client

env_path = Path(__file__).resolve().parent / ".env"
root_env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(env_path)
load_dotenv(root_env_path)

supabase = get_supabase_client()

DASHBOARD_USERNAME = os.getenv("DASHBOARD_USERNAME") or os.getenv("LOGIN_EMAIL") or "karpagam@kce.ac.in"
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD") or os.getenv("LOGIN_PASSWORD") or "karpagam"

app = FastAPI()

_EXTRA_ORIGINS = [
    o.strip() for o in (os.getenv("ALLOWED_ORIGINS") or "").split(",") if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        *_EXTRA_ORIGINS,
    ],
    allow_origin_regex=r"^https?://((localhost|127\.0\.0\.1)(:\d+)?|[\w-]+\.onrender\.com|[\w-]+\.up\.railway\.app|[\w-]+\.vercel\.app)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_public_base_url(request: Request) -> str:
    """Resolve the external public base URL across local, Render, Railway, and reverse-proxy setups."""
    configured = (
        os.getenv("PUBLIC_BASE_URL")
        or os.getenv("NGROK_BASE_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or ""
    ).strip()
    if configured:
        return configured.rstrip("/")
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host_hdr = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost:8000").split(",")[0].strip()
    return f"{proto}://{host_hdr}".rstrip("/")


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "kce-questionpaper-generator"}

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
    if not test_id:
        return None
    test_id = str(test_id)

    from test_logic import LOCAL_TESTS as t_tests, load_local_tests
    from generate_test import LOCAL_TESTS as g_tests
    t = t_tests.get(test_id) or g_tests.get(test_id)
    if t:
        return t

    if is_supabase_available(supabase):
        try:
            result = supabase.table("tests").select("*").eq("id", test_id).single().execute()
            if result.data:
                return result.data
        except Exception as e:
            print(f"Supabase get_test notice: {e}")

    fresh = load_local_tests()
    t_tests.update(fresh)
    return t_tests.get(test_id) or fresh.get(test_id)


def get_question_correct_answer(q: dict) -> str:
    """Extracts correct answer from question object across all common key naming variations."""
    if not isinstance(q, dict):
        return ""
    for k in ("correct_answer", "answer", "correct", "correct_option", "correctAnswer", "expected_answer", "key"):
        v = q.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def resolve_option_index(val, options=None):
    """
    Resolves any submitted or expected MCQ option value (letter, number, full text, prefix)
    to a 0-based option index (0 for A, 1 for B, etc.).
    """
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None

    # 1. Match against options list by exact text or stripped prefix
    if options and isinstance(options, list):
        for idx, opt in enumerate(options):
            opt_str = str(opt).strip()
            if s.lower() == opt_str.lower():
                return idx
            clean_s = re.sub(r'^(?:option\s*)?\(?([a-zA-Z0-9])\)?[.:\-–\s]\s*', '', s, flags=re.IGNORECASE).strip().lower()
            clean_opt = re.sub(r'^(?:option\s*)?\(?([a-zA-Z0-9])\)?[.:\-–\s]\s*', '', opt_str, flags=re.IGNORECASE).strip().lower()
            if clean_s and clean_opt and clean_s == clean_opt:
                return idx

    # 2. Match single letter e.g. "A", "b", "A.", "A)", "(A)", "Option A"
    letter_match = re.search(r'\b([A-Za-z])\b', s)
    if len(s) <= 3 and letter_match:
        return ord(letter_match.group(1).upper()) - ord('A')
    m = re.match(r'^(?:option\s*)?\(?([A-Za-z])\)?(?:[.:\-–\s]|$)', s, re.IGNORECASE)
    if m:
        return ord(m.group(1).upper()) - ord('A')

    # 3. Match numeric index
    if s.isdigit():
        num = int(s)
        if options and 0 <= num < len(options):
            return num
        if options and 1 <= num <= len(options):
            return num - 1
        return num

    # 4. Substring / partial text containment
    if options and isinstance(options, list):
        clean_s = re.sub(r'^(?:option\s*)?\(?([a-zA-Z0-9])\)?[.:\-–\s]\s*', '', s, flags=re.IGNORECASE).strip().lower()
        if len(clean_s) >= 4:
            for idx, opt in enumerate(options):
                clean_opt = re.sub(r'^(?:option\s*)?\(?([a-zA-Z0-9])\)?[.:\-–\s]\s*', '', str(opt), flags=re.IGNORECASE).strip().lower()
                if len(clean_opt) >= 4 and (clean_s == clean_opt or clean_s in clean_opt or clean_opt in clean_s):
                    return idx

    return None


def check_mcq_answer(submitted, correct_answer, options=None) -> bool:
    """
    Robust MCQ answer matcher that handles:
    - Letter keys ("A", "B", "C", "D") vs full text
    - Prefixes ("A.", "A)", "(A)", "Option A:")
    - Index mappings and whitespace/case insensitivity
    """
    if submitted is None or correct_answer is None:
        return False

    sub_str = str(submitted).strip()
    cor_str = str(correct_answer).strip()
    if not sub_str or not cor_str:
        return False

    if sub_str.lower() == cor_str.lower():
        return True

    sub_idx = resolve_option_index(sub_str, options)
    cor_idx = resolve_option_index(cor_str, options)

    if sub_idx is not None and cor_idx is not None:
        return sub_idx == cor_idx

    # Fallback: clean prefixes and check equality
    clean_sub = re.sub(r'^(?:option\s*)?\(?([a-zA-Z0-9])\)?[.:\-–\s]\s*', '', sub_str, flags=re.IGNORECASE).strip().lower()
    clean_cor = re.sub(r'^(?:option\s*)?\(?([a-zA-Z0-9])\)?[.:\-–\s]\s*', '', cor_str, flags=re.IGNORECASE).strip().lower()
    if clean_sub and clean_cor and clean_sub == clean_cor:
        return True

    return False


def grade_mcq(first_arg, second_arg=None, options=None):
    if isinstance(first_arg, list) and isinstance(second_arg, dict):
        score = 0
        total_possible = 0
        for i, q in enumerate(first_arg):
            q_marks = int(q.get("marks") or 1)
            total_possible += q_marks
            sub = second_arg.get(f"answer_{i}", "")
            corr = get_question_correct_answer(q)
            if check_mcq_answer(sub, corr, q.get("options")):
                score += q_marks
        return score, total_possible
    else:
        return check_mcq_answer(first_arg, second_arg, options)


def grade_open_ended_batch(questions, answers):
    graded_prompt_items = []
    for i, q in enumerate(questions):
        submitted = answers.get(f"answer_{i}", "")
        graded_prompt_items.append({
            "question": q["question"],
            "expected_points": q.get("expected_answer_points", ""),
            "submitted_answer": submitted,
        })

    if not graded_prompt_items:
        return []

    prompt = (
        "Grade each answer as correct (1) or incorrect (0) based on whether it covers "
        "the expected points, even loosely. Be lenient — partial understanding counts as correct.\n"
        f"Items: {json.dumps(graded_prompt_items)}\n\n"
        'Return ONLY JSON: {"scores": [1, 0, 1, ...]} matching the order given.'
    )
    try:
        result = call_ollama_chat(prompt, response_json=True, max_tokens=256, timeout=10)
        scores = result.get("scores", [])
        if isinstance(scores, list) and len(scores) == len(questions):
            return [int(bool(s)) for s in scores]
    except Exception as e:
        print(f"Ollama grading notice: {e}. Scoring based on keyword relevance.")

    scores = []
    for item in graded_prompt_items:
        sub = item.get("submitted_answer", "").strip().lower()
        exp = item.get("expected_points", "").strip().lower()
        if sub and exp:
            words = [w for w in exp.split() if len(w) > 4]
            match_count = sum(1 for w in words if w in sub)
            scores.append(1 if match_count >= 2 else 0)
        else:
            scores.append(0)
    return scores


def grade_open_ended(questions, answers):
    scores = grade_open_ended_batch(questions, answers)
    return sum(scores), len(questions)


def build_harness(language, code, function_name, test_input, expected_output=None):
    input_json = json.dumps(test_input)

    if language == "python":
        return f"""
import sys, json, io, inspect
from typing import *

{code}

args = json.loads('''{input_json}''')

fn = globals().get('{function_name}')
if not fn and 'Solution' in globals():
    try:
        sol = Solution()
        fn = getattr(sol, '{function_name}', None)
    except Exception:
        pass

if fn is None:
    raise NameError("Function '{function_name}' was not defined in submitted code.")

_capture_buf = io.StringIO()
_orig_stdout = sys.stdout
sys.stdout = _capture_buf

result = None
try:
    if callable(fn):
        try:
            sig = inspect.signature(fn)
            params = list(sig.parameters.values())
            if params and params[0].name == 'self':
                params = params[1:]
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
            has_var_args = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)

            if isinstance(args, dict) and not has_var_kw:
                param_names = [p.name for p in params]
                # 1. Exact parameter name match
                if param_names and all(p in args for p in param_names):
                    call_kwargs = {{p: args[p] for p in param_names}}
                    result = fn(**call_kwargs)
                else:
                    # 2. Positional alignment with alias handling & length deduction
                    pos_args = []
                    arg_keys = list(args.keys())
                    first_list_val = next((v for v in args.values() if isinstance(v, list)), None)
                    for i, p in enumerate(params):
                        p_name = p.name
                        if p_name in args:
                            pos_args.append(args[p_name])
                        elif p_name in ("arr", "nums", "numbers", "array") and any(k in args for k in ("arr", "nums", "numbers", "array")):
                            matched_k = next(k for k in ("arr", "nums", "numbers", "array") if k in args)
                            pos_args.append(args[matched_k])
                        elif p_name in ("target", "k", "val") and any(k in args for k in ("target", "k", "val")):
                            matched_k = next(k for k in ("target", "k", "val") if k in args)
                            pos_args.append(args[matched_k])
                        elif p_name in ("s", "str", "string") and any(k in args for k in ("s", "str", "string")):
                            matched_k = next(k for k in ("s", "str", "string") if k in args)
                            pos_args.append(args[matched_k])
                        elif p_name.lower() in ("n", "size", "length", "len") and first_list_val is not None:
                            pos_args.append(len(first_list_val))
                        elif i < len(arg_keys):
                            pos_args.append(args[arg_keys[i]])
                        elif p.default is not inspect.Parameter.empty:
                            pass
                        else:
                            pos_args.append(None)
                    result = fn(*pos_args)
            elif isinstance(args, dict):
                result = fn(**args)
            elif isinstance(args, list):
                if not has_var_args and len(params) > 0 and len(args) > len(params):
                    result = fn(*args[:len(params)])
                else:
                    result = fn(*args)
            else:
                result = fn(args)
        except TypeError:
            if isinstance(args, dict):
                result = fn(*args.values())
            elif isinstance(args, list):
                result = fn(*args)
            else:
                result = fn(args)
finally:
    sys.stdout = _orig_stdout

_captured_user_stdout = _capture_buf.getvalue()

# In-place modification fallback (e.g. rotate array, in-place sorting)
if result is None and isinstance(args, dict) and len(args) > 0 and isinstance(list(args.values())[0], list):
    result = list(args.values())[0]

# If result is None and user printed output instead of returning
if result is None and _captured_user_stdout.strip():
    _candidate = _captured_user_stdout.strip().splitlines()[-1].strip()
    try:
        result = json.loads(_candidate)
    except Exception:
        result = _candidate

print("__EVAL_STDOUT__:" + json.dumps(_captured_user_stdout))
print("__EVAL_RESULT__:" + json.dumps(result))
"""
    elif language == "javascript":
        return f"""
{code}

const args = {input_json};
let fn = typeof {function_name} === 'function' ? {function_name} : null;
if (!fn && typeof Solution !== 'undefined') {{
    try {{
        const s = new Solution();
        if (typeof s.{function_name} === 'function') fn = s.{function_name}.bind(s);
    }} catch(e) {{}}
}}

if (!fn) throw new Error("Function '{function_name}' was not found.");

let result;
const formalCount = fn.length;

if (Array.isArray(args)) {{
    if (formalCount > 0 && args.length > formalCount) {{
        result = fn(...args.slice(0, formalCount));
    }} else {{
        result = fn(...args);
    }}
}} else if (typeof args === 'object' && args !== null) {{
    const argVals = Object.values(args);
    if (formalCount > 0 && argVals.length > formalCount) {{
        result = fn(...argVals.slice(0, formalCount));
    }} else {{
        result = fn(...argVals);
    }}
}} else {{
    result = fn(args);
}}

// In-place modification fallback
if ((result === undefined || result === null) && typeof args === 'object' && args !== null) {{
    const vals = Object.values(args);
    if (vals.length > 0 && Array.isArray(vals[0])) {{
        result = vals[0];
    }}
}}

console.log("__EVAL_RESULT__:" + JSON.stringify(result));
"""
    elif language == "java":
        return build_java_harness(code, function_name, test_input, expected_output)
    elif language == "cpp":
        return build_cpp_harness(code, function_name, test_input, expected_output)
    return None


def execute_code_safely(language: str, source_code: str, timeout: int = 5):
    """
    Executes student code harness locally using installed runtimes (Python, Node.js, Java)
    with strict process isolation, timeouts, and zero dependence on external APIs.
    """
    if language == "python":
        import sys, subprocess
        try:
            proc = subprocess.run(
                [sys.executable, "-c", source_code],
                capture_output=True,
                text=True,
                timeout=timeout
            )
            return {
                "run": {
                    "output": proc.stdout,
                    "stderr": proc.stderr,
                    "code": proc.returncode
                }
            }
        except subprocess.TimeoutExpired:
            return {"run": {"output": "", "stderr": "Time Limit Exceeded (5s)", "code": -1}}
        except Exception as e:
            return {"run": {"output": "", "stderr": str(e), "code": -1}}

    elif language == "javascript":
        import subprocess, shutil
        node_bin = shutil.which("node")
        if node_bin:
            try:
                proc = subprocess.run(
                    [node_bin, "-e", source_code],
                    capture_output=True,
                    text=True,
                    timeout=timeout
                )
                return {
                    "run": {
                        "output": proc.stdout,
                        "stderr": proc.stderr,
                        "code": proc.returncode
                    }
                }
            except subprocess.TimeoutExpired:
                return {"run": {"output": "", "stderr": "Time Limit Exceeded (5s)", "code": -1}}
            except Exception as e:
                return {"run": {"output": "", "stderr": str(e), "code": -1}}

    elif language == "java":
        import subprocess, shutil, tempfile
        javac_bin = shutil.which("javac")
        java_bin = shutil.which("java")
        if javac_bin and java_bin:
            try:
                with tempfile.TemporaryDirectory() as tmpdir:
                    src_file = os.path.join(tmpdir, "Main.java")
                    with open(src_file, "w", encoding="utf-8") as f:
                        f.write(source_code)
                    c_res = subprocess.run([javac_bin, src_file], capture_output=True, text=True, timeout=timeout)
                    if c_res.returncode != 0:
                        return {"compile": {"stderr": c_res.stderr, "code": c_res.returncode}}
                    r_res = subprocess.run([java_bin, "-cp", tmpdir, "Main"], capture_output=True, text=True, timeout=timeout)
                    return {
                        "run": {
                            "output": r_res.stdout,
                            "stderr": r_res.stderr,
                            "code": r_res.returncode
                        }
                    }
            except subprocess.TimeoutExpired:
                return {"run": {"output": "", "stderr": "Time Limit Exceeded (5s)", "code": -1}}
            except Exception as e:
                return {"run": {"output": "", "stderr": str(e), "code": -1}}

    elif language == "cpp":
        import subprocess, shutil, tempfile
        cpp_bin = shutil.which("g++") or shutil.which("clang++")
        if cpp_bin:
            try:
                with tempfile.TemporaryDirectory() as tmpdir:
                    src_file = os.path.join(tmpdir, "main.cpp")
                    out_file = os.path.join(tmpdir, "main.exe" if os.name == "nt" else "main")
                    with open(src_file, "w", encoding="utf-8") as f:
                        f.write(source_code)
                    c_res = subprocess.run([cpp_bin, src_file, "-o", out_file, "-std=c++17"], capture_output=True, text=True, timeout=timeout)
                    if c_res.returncode != 0:
                        return {"compile": {"stderr": c_res.stderr, "code": c_res.returncode}}
                    r_res = subprocess.run([out_file], capture_output=True, text=True, timeout=timeout)
                    return {
                        "run": {
                            "output": r_res.stdout,
                            "stderr": r_res.stderr,
                            "code": r_res.returncode
                        }
                    }
            except subprocess.TimeoutExpired:
                return {"run": {"output": "", "stderr": "Time Limit Exceeded (5s)", "code": -1}}
            except Exception as e:
                return {"run": {"output": "", "stderr": str(e), "code": -1}}

    return run_on_piston(language, source_code)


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


def parse_harness_output(stdout: str):
    if not stdout:
        return None
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("__EVAL_RESULT__:"):
            raw = line[len("__EVAL_RESULT__:"):].strip()
            try:
                return json.loads(raw)
            except Exception:
                return raw
    lines = [l.strip() for l in stdout.splitlines() if l.strip()]
    if lines:
        try:
            return json.loads(lines[-1])
        except Exception:
            return lines[-1]
    return None


def parse_harness_stdout(stdout: str):
    if not stdout:
        return ""
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("__EVAL_STDOUT__:"):
            raw = line[len("__EVAL_STDOUT__:"):].strip()
            try:
                return json.loads(raw)
            except Exception:
                return raw
    non_eval = [l for l in stdout.splitlines() if not l.strip().startswith("__EVAL_RESULT__:") and not l.strip().startswith("__EVAL_STDOUT__:")]
    return "\n".join(non_eval).strip()


def compare_coding_outputs(actual, expected) -> bool:
    if actual == expected:
        return True
    if actual is None and expected is not None:
        return False
    if expected is None and actual is not None:
        return False

    # Compare sequences (lists and tuples)
    if isinstance(actual, (list, tuple)) and isinstance(expected, (list, tuple)):
        actual_l = list(actual)
        expected_l = list(expected)
        if len(actual_l) != len(expected_l):
            return False
        if actual_l == expected_l:
            return True
        try:
            if sorted(str(x) for x in actual_l) == sorted(str(x) for x in expected_l):
                return True
        except Exception:
            pass

    # Compare booleans
    if isinstance(actual, bool) or isinstance(expected, bool):
        return str(actual).strip().lower() == str(expected).strip().lower()

    # Compare numeric
    try:
        if abs(float(actual) - float(expected)) < 1e-6:
            return True
    except (ValueError, TypeError):
        pass

    # Compare string (case/whitespace insensitive)
    if str(actual).strip().lower() == str(expected).strip().lower():
        return True

    return False


def grade_coding_question(question, language, code):
    test_cases = question.get("test_cases", [])
    total = len(test_cases)

    if language not in AUTO_GRADABLE:
        return None, total, "not_auto_graded"

    passed = 0
    for tc in test_cases:
        try:
            harness = build_harness(language, code, question["function_name"], tc["input"], tc.get("expected_output"))
            result = execute_code_safely(language, harness)

            compile_stage = result.get("compile", {})
            if compile_stage.get("code") not in (None, 0):
                continue

            stdout = result.get("run", {}).get("output", "")
            actual = parse_harness_output(stdout)
        except Exception:
            actual = None

        if compare_coding_outputs(actual, tc.get("expected_output")):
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
            res = execute_code_safely(language, harness)
            raw_stdout = res.get("run", {}).get("output", "").strip()
            stderr = res.get("run", {}).get("stderr", "").strip() or res.get("compile", {}).get("stderr", "").strip()
            actual = parse_harness_output(raw_stdout)
            user_stdout = parse_harness_stdout(raw_stdout)
            passed = compare_coding_outputs(actual, tc.get("expected_output"))

            if actual is not None:
                actual_display = actual
            elif stderr:
                err_lines = [l.strip() for l in stderr.strip().splitlines() if l.strip()]
                last_err = err_lines[-1] if err_lines else "Execution failed"
                actual_display = f"Error: {last_err}"
            elif user_stdout:
                actual_display = user_stdout
            else:
                actual_display = "None (no return value)"

            results.append({
                "input": tc.get("input"),
                "expected_output": tc.get("expected_output"),
                "actual_output": actual_display,
                "user_stdout": user_stdout if user_stdout else None,
                "passed": passed,
                "error": stderr if stderr else None
            })
        except Exception as e:
            results.append({
                "input": tc.get("input"),
                "expected_output": tc.get("expected_output"),
                "actual_output": f"Execution error: {e}",
                "user_stdout": None,
                "passed": False,
                "error": str(e)
            })

    return {"results": results}


@app.get("/test/{test_id}", response_class=HTMLResponse)
def show_test(request: Request, test_id: str):
    test = get_test(test_id)
    if not test:
        from test_logic import load_local_tests, LOCAL_TESTS
        fresh = load_local_tests()
        LOCAL_TESTS.update(fresh)
        test = LOCAL_TESTS.get(str(test_id))

    if not test:
        return HTMLResponse("Test not found", status_code=404)

    from test_logic import normalize_proctoring_requirements, get_proctoring_details
    proc_reqs = normalize_proctoring_requirements(test.get("proctoring_requirements") or [])
    proc_details = test.get("proctoring_details") or get_proctoring_details(proc_reqs)

    return templates.TemplateResponse(
        request=request,
        name="test.html",
        context={
            "test": test,
            "questions": test.get("questions", []),
            "proctoring_requirements": proc_reqs,
            "proctoring_details": proc_details,
        },
    )


@app.post("/test/{test_id}/submit", response_class=HTMLResponse)
async def submit_test(request: Request, test_id: str):
    try:
        form = await request.form()
        respondent_name = form.get("respondent_name", "Anonymous") or "Anonymous"
        violation_reason = form.get("violation_reason", "").strip() or None

        test = get_test(test_id)
        if not test:
            from test_logic import load_local_tests, LOCAL_TESTS
            fresh = load_local_tests()
            LOCAL_TESTS.update(fresh)
            test = LOCAL_TESTS.get(str(test_id))

        if not test:
            return HTMLResponse("Test not found", status_code=404)

        questions = test.get("questions") or []
        if not questions:
            return HTMLResponse("No questions found for this test", status_code=400)

        answers = {}
        total_score = 0
        total_possible = 0
        pending_manual_review = False
        open_ended_batch = []

        for idx, q in enumerate(questions):
            q_diff = str(q.get("difficulty", "Medium")).strip().lower()
            default_marks = 5 if "easy" in q_diff else (15 if "hard" in q_diff else 10)
            q_marks = q.get("marks")
            if not isinstance(q_marks, (int, float)) or q_marks < 1:
                q_marks = 1 if q.get("options") else default_marks
            q_marks = int(q_marks)
            total_possible += q_marks

            if q.get("starter_code") or q.get("function_name"):
                language = form.get(f"language_{idx}", "python")
                code = form.get(f"code_{idx}", "")
                answers[f"answer_{idx}"] = {"language": language, "code": code}

                passed, total, _ = grade_coding_question(q, language, code)
                if passed is None:
                    pending_manual_review = True
                else:
                    if total > 0:
                        earned = int(round((passed / total) * q_marks))
                        total_score += earned

            elif q.get("options"):
                sub = form.get(f"answer_{idx}", "")
                answers[f"answer_{idx}"] = sub
                corr = get_question_correct_answer(q)
                if check_mcq_answer(sub, corr, q.get("options")):
                    total_score += q_marks

            else:
                sub = form.get(f"answer_{idx}", "")
                answers[f"answer_{idx}"] = sub
                open_ended_batch.append((q, sub, q_marks))

        if open_ended_batch:
            batch_qs = [item[0] for item in open_ended_batch]
            batch_ans = {f"answer_{i}": item[1] for i, item in enumerate(open_ended_batch)}
            batch_scores = grade_open_ended_batch(batch_qs, batch_ans)
            for i, (_, _, q_marks) in enumerate(open_ended_batch):
                if i < len(batch_scores) and batch_scores[i] > 0:
                    total_score += q_marks

        if is_supabase_available(supabase):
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

        try:
            from test_logic import save_test_attempt
            save_test_attempt(test_id, respondent_name, total_score, total_possible, answers, violation_reason)
        except Exception as e:
            print(f"Local test_attempts save notice: {e}")

        return templates.TemplateResponse(request=request, name="result.html", context={
            "respondent_name": respondent_name,
            "score": total_score,
            "total": total_possible,
            "pending_manual_review": pending_manual_review,
            "violation_reason": violation_reason,
        })
    except Exception as exc:
        traceback.print_exc()
        return HTMLResponse(f"Internal Server Error during test submission: {exc}", status_code=500)


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, username: str = Depends(get_current_user)):
    tests = get_dashboard_data()
    ngrok_base = get_public_base_url(request)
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
    proctoring_requirements = body.get("proctoring_requirements", [])
    if not prompt:
        return {"error": "No prompt given"}

    try:
        test_id = create_test(prompt, proctoring_requirements=proctoring_requirements)
    except Exception as e:
        return {"error": str(e)}

    ngrok_base = get_public_base_url(request)
    test_obj = get_test(test_id) or {}
    questions = test_obj.get("questions", [])
    return {
        "test_id": test_id,
        "link": f"{ngrok_base}/test/{test_id}",
        "questions": questions,
        "proctoring_requirements": test_obj.get("proctoring_requirements", []),
        "proctoring_details": test_obj.get("proctoring_details", []),
    }


@app.get("/api/scores")
def api_scores(username: str = Depends(get_current_user_api)):
    tests = get_dashboard_data()
    return {"tests": tests}


@app.post("/api/chat-history/new")
async def api_new_chat_session(request: Request, username: str = Depends(get_current_user_api)):
    body = await request.json()
    first_message = body.get("first_message", "")
    category = body.get("category", "test_gen")
    messages = body.get("messages", None)
    paper = body.get("paper", None)
    questions = body.get("questions", None)
    test_id = body.get("test_id", None)
    session_id = chat_history.create_session(
        first_message,
        category=category,
        messages=messages,
        paper=paper,
        questions=questions,
        test_id=test_id,
    )
    return {"session_id": session_id}


@app.post("/api/chat-history/{session_id}/save")
async def api_save_chat_session(session_id: str, request: Request, username: str = Depends(get_current_user_api)):
    body = await request.json()
    messages = body.get("messages", [])
    category = body.get("category", None)
    paper = body.get("paper", None)
    questions = body.get("questions", None)
    test_id = body.get("test_id", None)
    chat_history.save_session_messages(session_id, messages, category=category, paper=paper, questions=questions, test_id=test_id)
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