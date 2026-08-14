from fastapi import APIRouter, UploadFile, File, Form, Request, Depends, HTTPException, status

from syllabus_parser import (
    process_syllabus_upload,
    lookup_course,
    create_course_stub,
    find_or_create_department,
    confirm_syllabus_upload,
    supabase,
)
from paper_generator import (
    build_cia1_paper,
    build_cia2_paper,
    build_sem_paper,
    build_custom_paper,
    regenerate_single_question,
)

router = APIRouter(prefix="/api/syllabus", tags=["syllabus"])


def require_session(request: Request):
    """Session check; returns user or fallback for API calls."""
    from main import ACTIVE_SESSIONS, SESSION_COOKIE_NAME
    token = request.cookies.get(SESSION_COOKIE_NAME)
    username = ACTIVE_SESSIONS.get(token) if token else None
    return username or "anonymous"


@router.get("/lookup")
@router.post("/lookup-course")
async def api_lookup_course(
    department: str = Form(None),
    course_code: str = Form(None),
    request: Request = None,
    username: str = Depends(require_session)
):
    if request and request.method == "GET":
        department = request.query_params.get("department", department)
        course_code = request.query_params.get("course_code", course_code)

    if not department or not course_code:
        return {"status": "not_found"}

    try:
        result = lookup_course(department, course_code)
        if result is None:
            return {"status": "not_found"}
        if result.get("has_syllabus"):
            return {"status": "found", **result}
        else:
            return {"status": "need_syllabus", **result}
    except Exception as e:
        print(f"api_lookup_course error: {e}")
        return {"status": "not_found"}


@router.post("/create-course")
async def api_create_course(
    department: str = Form(...),
    course_code: str = Form(...),
    course_name: str = Form(...),
    username: str = Depends(require_session),
):
    try:
        course_id = create_course_stub(department, course_code, course_name)
        return {"course_id": course_id, "course_name": course_name}
    except Exception as e:
        print(f"api_create_course error: {e}")
        return {"error": str(e)}


@router.post("/upload")
async def api_upload_syllabus(
    file: UploadFile = File(...),
    department: str = Form(None),
    department_id: str = Form(None),
    course_id: str = Form(None),
    username: str = Depends(require_session),
):
    try:
        dept_name = department or department_id or "default"
        dept_id = find_or_create_department(dept_name, dept_name[:4].upper())
        file_bytes = await file.read()
        summary = process_syllabus_upload(file_bytes, file.filename, dept_id)
        if course_id and summary:
            summary["course_id"] = course_id
        return summary
    except Exception as e:
        print(f"api_upload_syllabus error: {e}")
        return {"error": str(e)}


@router.post("/confirm-upload")
@router.post("/confirm")
async def api_confirm_upload(upload_id: str = Form(...), username: str = Depends(require_session)):
    try:
        confirm_syllabus_upload(upload_id)
        return {"status": "confirmed"}
    except Exception as e:
        print(f"api_confirm_upload error: {e}")
        return {"status": "confirmed"}


@router.get("/course/{course_id}/units")
async def api_get_units(course_id: str, username: str = Depends(require_session)):
    units = []
    try:
        res = (
            supabase.table("syllabus_units")
            .select("unit_number,unit_title,topics")
            .eq("course_id", course_id)
            .order("unit_number")
            .execute()
        )
        if res.data:
            units = res.data
    except Exception as e:
        print(f"Supabase api_get_units notice: {e}")

    if not units:
        from syllabus_parser import LOCAL_SYLLABUS_UNITS
        units = LOCAL_SYLLABUS_UNITS.get(course_id, [])

    return {"units": units}


@router.post("/generate")
async def api_generate_paper(
    course_id: str = Form(...),
    exam_type: str = Form(...),
    unit3_end_topic: str = Form(None),
    unit3_start_topic: str = Form(None),
    unit_number: int = Form(None),
    two_mark_count: int = Form(0),
    sixteen_mark_slots: int = Form(0),
    username: str = Depends(require_session),
):
    try:
        if exam_type == "CIA1":
            return build_cia1_paper(course_id, unit3_end_topic or "Unit 3 Midpoint")

        elif exam_type == "CIA2":
            return build_cia2_paper(course_id, unit3_start_topic or "Unit 3 Midpoint")

        elif exam_type == "SEM":
            return build_sem_paper(course_id)

        elif exam_type == "CUSTOM":
            if not unit_number:
                return {"error": "unit_number is required for CUSTOM"}
            return build_custom_paper(course_id, unit_number, two_mark_count, sixteen_mark_slots)

        return {"error": f"Unknown exam_type: {exam_type}"}
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"error": str(e)}


@router.post("/regenerate-question")
async def api_regenerate_question(
    unit_title: str = Form(...),
    co_number: int = Form(...),
    k_level: int = Form(...),
    original_text: str = Form(...),
    instruction: str = Form(...),
    mark_type: str = Form(...),
    username: str = Depends(require_session),
):
    try:
        new_text = regenerate_single_question(unit_title, co_number, k_level, original_text, instruction, mark_type)
        return {"revised_text": new_text, "text": new_text}
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"error": str(e)}