from fastapi import APIRouter, Request, Form
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pathlib import Path
import json

from db import supabase
# ASSUMPTION: adjust import to match your actual test_logic.py / code_harness.py
from test_logic import grade_mcq, grade_coding

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))


@router.get("/test/{test_id}", response_class=HTMLResponse)
async def show_test(request: Request, test_id: int):
    result = supabase.table("tests").select("*").eq("id", test_id).execute()
    if not result.data:
        return HTMLResponse("Test not found", status_code=404)

    test = result.data[0]
    questions = test["questions"]  # stored as JSON in the tests table

    return templates.TemplateResponse(
        "test.html",
        {"request": request, "test": test, "questions": questions},
    )


@router.post("/test/{test_id}/submit", response_class=HTMLResponse)
async def submit_test(request: Request, test_id: int):
    form = await request.form()

    respondent_name = form.get("respondent_name", "Unknown")
    violation_reason = form.get("violation_reason", "")  # "" = normal submit

    result = supabase.table("tests").select("*").eq("id", test_id).execute()
    if not result.data:
        return HTMLResponse("Test not found", status_code=404)

    test = result.data[0]
    questions = test["questions"]

    graded = []
    score = 0
    total = 0

    for idx, q in enumerate(questions):
        total += 1
        entry = {"question": q["question"]}

        if q.get("starter_code"):
            # Coding question
            code = form.get(f"code_{idx}", "")
            language = form.get(f"language_{idx}", "python")
            # ASSUMPTION: grade_coding(code, language, test_cases, function_name)
            # returns (passed: bool, details: dict) — confirm against code_harness.py
            passed, details = grade_coding(
                code=code,
                language=language,
                test_cases=q["test_cases"],
                function_name=q["function_name"],
            )
            entry.update({"type": "coding", "language": language, "code": code,
                          "passed": passed, "details": details})
            if passed:
                score += 1

        elif q.get("options"):
            # MCQ
            answer = form.get(f"answer_{idx}", "")
            correct = grade_mcq(answer, q["correct_answer"])
            entry.update({"type": "mcq", "answer": answer,
                          "correct_answer": q["correct_answer"], "correct": correct})
            if correct:
                score += 1

        else:
            # Open-ended — not auto-graded
            answer = form.get(f"answer_{idx}", "")
            entry.update({"type": "open_ended", "answer": answer, "graded": False})

        graded.append(entry)

    supabase.table("test_attempts").insert({
        "test_id": test_id,
        "respondent_name": respondent_name,
        "score": score,
        "total": total,
        "answers": graded,
        "violation_reason": violation_reason or None,
    }).execute()

    return templates.TemplateResponse(
        "result.html",
        {
            "request": request,
            "test": test,
            "respondent_name": respondent_name,
            "score": score,
            "total": total,
            "graded": graded,
            "violation_reason": violation_reason,
        },
    )