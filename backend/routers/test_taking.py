from fastapi import APIRouter, Request, Form
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pathlib import Path
import json

from db import supabase
from test_logic import grade_mcq, grade_coding, check_mcq_answer, get_question_correct_answer, LOCAL_TESTS

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))


@router.get("/test/{test_id}", response_class=HTMLResponse)
async def show_test(request: Request, test_id: str):
    test = None
    try:
        result = supabase.table("tests").select("*").eq("id", test_id).execute()
        if result.data:
            test = result.data[0]
    except Exception:
        pass

    if not test:
        test = LOCAL_TESTS.get(str(test_id))

    if not test:
        return HTMLResponse("Test not found", status_code=404)

    questions = test.get("questions", [])

    return templates.TemplateResponse(
        "test.html",
        {"request": request, "test": test, "questions": questions},
    )


@router.post("/test/{test_id}/submit", response_class=HTMLResponse)
async def submit_test(request: Request, test_id: str):
    form = await request.form()

    respondent_name = form.get("respondent_name", "Unknown")
    violation_reason = form.get("violation_reason", "")  # "" = normal submit

    test = None
    try:
        result = supabase.table("tests").select("*").eq("id", test_id).execute()
        if result.data:
            test = result.data[0]
    except Exception:
        pass

    if not test:
        test = LOCAL_TESTS.get(str(test_id))

    if not test:
        return HTMLResponse("Test not found", status_code=404)

    questions = test.get("questions", [])

    graded = []
    score = 0
    total = 0

    for idx, q in enumerate(questions):
        entry = {"question": q.get("question", "")}

        if q.get("starter_code"):
            # Coding question: scale marks based on difficulty and Bloom's level
            q_diff = str(q.get("difficulty", "Medium")).strip().lower()
            default_marks = 5 if "easy" in q_diff else (15 if "hard" in q_diff else 10)
            q_marks = q.get("marks")
            if not isinstance(q_marks, (int, float)) or q_marks <= 1:
                q_marks = default_marks
            q_marks = int(q_marks)
            total += q_marks

            code = form.get(f"code_{idx}", "")
            language = form.get(f"language_{idx}", "python")
            passed, details = grade_coding(
                code=code,
                language=language,
                test_cases=q.get("test_cases", []),
                function_name=q.get("function_name", ""),
            )
            entry.update({
                "type": "coding",
                "language": language,
                "code": code,
                "passed": passed,
                "details": details,
                "marks": q_marks,
            })
            if passed:
                score += q_marks

        elif q.get("options"):
            # MCQ: resolve option text, letters, and indices accurately
            q_marks = int(q.get("marks") or 1)
            total += q_marks

            answer = form.get(f"answer_{idx}", "")
            corr = get_question_correct_answer(q)
            correct = check_mcq_answer(answer, corr, q.get("options"))
            entry.update({
                "type": "mcq",
                "answer": answer,
                "correct_answer": corr,
                "correct": correct,
                "marks": q_marks,
            })
            if correct:
                score += q_marks

        else:
            # Open-ended
            q_marks = int(q.get("marks") or 5)
            total += q_marks
            answer = form.get(f"answer_{idx}", "")
            entry.update({"type": "open_ended", "answer": answer, "graded": False, "marks": q_marks})

        graded.append(entry)

    try:
        supabase.table("test_attempts").insert({
            "test_id": test_id,
            "respondent_name": respondent_name,
            "score": score,
            "total": total,
            "answers": graded,
            "violation_reason": violation_reason or None,
        }).execute()
    except Exception as e:
        print(f"Supabase test_attempts insert notice: {e}")

    try:
        from test_logic import save_test_attempt
        save_test_attempt(str(test_id), respondent_name, score, total, graded, violation_reason)
    except Exception as e:
        print(f"Local test_attempts save notice: {e}")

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