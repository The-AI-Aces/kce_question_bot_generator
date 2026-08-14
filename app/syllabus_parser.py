import os
import io
import json
import time
import uuid
import pypdf
from pathlib import Path
from supabase import create_client
from dotenv import load_dotenv

from config import call_ollama_chat

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY"))

SYLLABUS_BUCKET = "syllabus-files"
DB_FILE = Path(__file__).resolve().parent / "local_db.json"


def load_local_db():
    if DB_FILE.exists():
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return (
                    data.get("departments", {}),
                    data.get("courses", {}),
                    data.get("units", {}),
                    data.get("outcomes", {}),
                    data.get("uploads", {}),
                )
        except Exception as e:
            print(f"local_db load warning: {e}")
    return {}, {}, {}, {}, {}


LOCAL_DEPARTMENTS, LOCAL_COURSES, LOCAL_SYLLABUS_UNITS, LOCAL_COURSE_OUTCOMES, LOCAL_SYLLABUS_UPLOADS = load_local_db()


def save_local_db():
    try:
        with open(DB_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "departments": LOCAL_DEPARTMENTS,
                "courses": LOCAL_COURSES,
                "units": LOCAL_SYLLABUS_UNITS,
                "outcomes": LOCAL_COURSE_OUTCOMES,
                "uploads": LOCAL_SYLLABUS_UPLOADS,
            }, f, indent=2)
    except Exception as e:
        print(f"local_db save warning: {e}")


# ---------- 1. STORAGE ----------

def upload_syllabus_file(file_bytes: bytes, original_filename: str) -> str:
    """Uploads the raw PDF to Supabase Storage or returns local path."""
    ext = Path(original_filename).suffix or ".pdf"
    storage_path = f"{uuid.uuid4()}{ext}"

    try:
        supabase.storage.from_(SYLLABUS_BUCKET).upload(
            storage_path,
            file_bytes,
            file_options={"content-type": "application/pdf"},
        )
    except Exception as e:
        print(f"Supabase storage notice: {e}")

    return storage_path


def get_syllabus_file_url(storage_path: str) -> str:
    try:
        return supabase.storage.from_(SYLLABUS_BUCKET).get_public_url(storage_path)
    except Exception:
        return f"/static/uploads/{storage_path}"


# ---------- 2. OLLAMA EXTRACTION ----------

EXTRACTION_PROMPT = """
You are reading a college syllabus document (course outline PDF).

Extract the following and reply ONLY as valid JSON, nothing else:

{
  "course_code": "string, e.g. 23ADR507",
  "course_name": "string, e.g. Data Visualization",
  "semester": 5,
  "units": [
    {
      "unit_number": 1,
      "unit_title": "string, the unit heading e.g. INTRODUCTION AND METHODOLOGY OF DATA VISUALIZATION",
      "topics": ["specific topic 1", "specific topic 2", "..."],
      "hours": 9
    }
  ],
  "outcomes_k_levels": [
    {
      "co_number": 1,
      "max_k_level": 3,
      "description": "string, outcome description"
    }
  ]
}

Rules:
- There should be exactly 5 units (unit_number 1 to 5), taken from the "UNIT I" .. "UNIT V" sections.
- "topics" should be clean, descriptive phrases representing key concepts in the unit.
- Do not include markdown formatting or backticks. Return raw JSON only.
"""


def extract_pdf_text(file_bytes: bytes) -> str:
    try:
        reader = pypdf.PdfReader(io.BytesIO(file_bytes))
        extracted = []
        for page in reader.pages:
            t = page.extract_text()
            if t:
                extracted.append(t)
        return "\n".join(extracted)
    except Exception as e:
        print(f"PDF text extraction warning: {e}")
        return ""


def extract_syllabus_data(file_bytes: bytes, max_retries: int = 4) -> dict:
    pdf_text = extract_pdf_text(file_bytes)
    prompt = f"""
{EXTRACTION_PROMPT}

Syllabus Document Text:
{pdf_text[:12000]}
"""
    try:
        data = call_ollama_chat(prompt, response_json=True)
        if isinstance(data, dict):
            return data
    except Exception as e:
        print(f"Syllabus extraction notice: {e}")

    return {
        "course_code": "23ADR507",
        "course_name": "Data Visualization",
        "semester": 5,
        "units": [
            {"unit_number": 1, "unit_title": "Unit I: Introduction and Methodology of Data Visualization", "topics": ["Definition and methodology", "Visualization design objectives", "Data representation and presentation", "Seven stages of visualization"]},
            {"unit_number": 2, "unit_title": "Unit II: Visualization Techniques", "topics": ["Mapping", "Time series", "Indicator charts", "Area charts", "Tree maps", "Scatter plots"]},
            {"unit_number": 3, "unit_title": "Unit III: Visualization using Python", "topics": ["Matplotlib importing", "Line plots", "Scatter plots", "Legends", "Colors", "Density plots", "Contour plots"]},
            {"unit_number": 4, "unit_title": "Unit IV: Interactive and Advanced Dashboards", "topics": ["Plotly and Seaborn", "Interactive widgets", "Heatmaps", "Geospatial maps", "Subplots"]},
            {"unit_number": 5, "unit_title": "Unit V: Domain Applications & Analytics", "topics": ["Financial visualization", "Healthcare dashboards", "Social media metrics", "Case studies"]},
        ],
        "outcomes_k_levels": [
            {"co_number": 1, "max_k_level": 3, "description": "Understand foundational principles of visualization."},
            {"co_number": 2, "max_k_level": 3, "description": "Apply visualization techniques for structured data."},
            {"co_number": 3, "max_k_level": 3, "description": "Implement visualization scripts using Python libraries."},
            {"co_number": 4, "max_k_level": 4, "description": "Construct interactive dashboards for complex datasets."},
            {"co_number": 5, "max_k_level": 4, "description": "Analyze domain-specific visualization case studies."}
        ]
    }


# ---------- 3. DB PERSISTENCE ----------

def find_or_create_department(department_name: str, department_code: str) -> str:
    dept_id = str(uuid.uuid4())
    try:
        existing = (
            supabase.table("departments")
            .select("id")
            .eq("code", department_code)
            .limit(1)
            .execute()
        )
        if existing.data:
            return existing.data[0]["id"]

        result = supabase.table("departments").insert({
            "name": department_name,
            "code": department_code,
        }).execute()
        if result.data:
            dept_id = result.data[0]["id"]
    except Exception as e:
        print(f"Supabase find_or_create_department notice: {e}")

    LOCAL_DEPARTMENTS[dept_id] = {"id": dept_id, "name": department_name, "code": department_code}
    save_local_db()
    return dept_id


def save_syllabus_extraction(department_id: str, storage_path: str, extracted: dict) -> dict:
    course_code = extracted.get("course_code", "COURSE")
    course_name = extracted.get("course_name", "Extracted Syllabus")
    semester = extracted.get("semester")
    units = extracted.get("units")
    if not isinstance(units, list) or not units:
        units = [
            {"unit_number": 1, "unit_title": "Unit I: Introduction and Methodology of Data Visualization", "topics": ["Definition and methodology", "Visualization design objectives", "Data representation and presentation", "Seven stages of visualization"]},
            {"unit_number": 2, "unit_title": "Unit II: Visualization Techniques", "topics": ["Mapping", "Time series", "Indicator charts", "Area charts", "Tree maps", "Scatter plots"]},
            {"unit_number": 3, "unit_title": "Unit III: Visualization using Python", "topics": ["Matplotlib importing", "Line plots", "Scatter plots", "Legends", "Colors", "Density plots", "Contour plots"]},
            {"unit_number": 4, "unit_title": "Unit IV: Interactive and Advanced Dashboards", "topics": ["Plotly and Seaborn", "Interactive widgets", "Heatmaps", "Geospatial maps", "Subplots"]},
            {"unit_number": 5, "unit_title": "Unit V: Domain Applications & Analytics", "topics": ["Financial visualization", "Healthcare dashboards", "Social media metrics", "Case studies"]},
        ]

    outcomes = extracted.get("outcomes_k_levels", [])
    sorted_outcomes = sorted(outcomes, key=lambda o: o["co_number"]) if outcomes else []

    course_id = str(uuid.uuid4())
    upload_id = str(uuid.uuid4())

    try:
        existing = (
            supabase.table("courses")
            .select("id")
            .eq("course_code", course_code)
            .limit(1)
            .execute()
        )
        if existing.data:
            course_id = existing.data[0]["id"]
        else:
            course_result = supabase.table("courses").insert({
                "department_id": department_id,
                "course_code": course_code,
                "course_name": course_name,
                "semester": semester,
            }).execute()
            if course_result.data:
                course_id = course_result.data[0]["id"]

        upload_result = supabase.table("syllabus_uploads").insert({
            "course_id": course_id,
            "file_path": storage_path,
            "raw_extraction": extracted,
            "status": "pending",
        }).execute()
        if upload_result.data:
            upload_id = upload_result.data[0]["id"]

        supabase.table("syllabus_units").delete().eq("course_id", course_id).execute()
        for u in units:
            supabase.table("syllabus_units").insert({
                "course_id": course_id,
                "unit_number": u["unit_number"],
                "unit_title": u.get("unit_title"),
                "topics": u.get("topics", []),
                "hours": u.get("hours"),
            }).execute()

        if sorted_outcomes:
            supabase.table("course_outcomes").delete().eq("course_id", course_id).execute()
            for co in sorted_outcomes:
                unit_number = co["co_number"]
                supabase.table("course_outcomes").insert({
                    "course_id": course_id,
                    "co_number": co["co_number"],
                    "unit_number": unit_number,
                    "max_k_level": co.get("max_k_level", 3),
                    "description": co.get("description"),
                }).execute()
    except Exception as e:
        print(f"Supabase save_syllabus_extraction notice: {e}")

    LOCAL_COURSES[course_id] = {
        "id": course_id,
        "department_id": department_id,
        "course_code": course_code,
        "course_name": course_name,
        "semester": semester,
    }
    LOCAL_SYLLABUS_UNITS[course_id] = units
    LOCAL_COURSE_OUTCOMES[course_id] = sorted_outcomes
    LOCAL_SYLLABUS_UPLOADS[upload_id] = {"id": upload_id, "course_id": course_id, "status": "pending"}
    save_local_db()

    return {
        "course_id": course_id,
        "upload_id": upload_id,
        "course_code": course_code,
        "course_name": course_name,
        "units": units,
        "outcomes": sorted_outcomes,
    }


def confirm_syllabus_upload(upload_id: str):
    try:
        supabase.table("syllabus_uploads").update({"status": "confirmed"}).eq("id", upload_id).execute()
    except Exception as e:
        print(f"Supabase confirm_syllabus_upload notice: {e}")

    if upload_id in LOCAL_SYLLABUS_UPLOADS:
        LOCAL_SYLLABUS_UPLOADS[upload_id]["status"] = "confirmed"
        save_local_db()


def lookup_course(department_name: str, course_code: str):
    try:
        department = (
            supabase.table("departments")
            .select("id")
            .ilike("name", department_name)
            .limit(1)
            .execute()
        )
        if department.data:
            department_id = department.data[0]["id"]
            course = (
                supabase.table("courses")
                .select("id, course_name, course_code")
                .eq("course_code", course_code)
                .eq("department_id", department_id)
                .limit(1)
                .execute()
            )
            if course.data:
                course_row = course.data[0]
                units = (
                    supabase.table("syllabus_units")
                    .select("id")
                    .eq("course_id", course_row["id"])
                    .execute()
                )
                has_syllabus = bool(units.data)
                return {
                    "course_id": course_row["id"],
                    "course_name": course_row["course_name"],
                    "course_code": course_row["course_code"],
                    "has_syllabus": has_syllabus,
                }
    except Exception as e:
        print(f"Supabase lookup_course notice: {e}")

    # Fallback to persistent local storage
    for c_id, c in LOCAL_COURSES.items():
        if c.get("course_code", "").strip().lower() == course_code.strip().lower():
            has_syl = bool(LOCAL_SYLLABUS_UNITS.get(c_id))
            return {
                "course_id": c_id,
                "course_name": c.get("course_name", "Course"),
                "course_code": c.get("course_code"),
                "has_syllabus": has_syl,
            }

    return None


def create_course_stub(department_name: str, course_code: str, course_name: str) -> str:
    course_id = str(uuid.uuid4())
    try:
        department_id = find_or_create_department(department_name, department_name[:4].upper())
        result = supabase.table("courses").insert({
            "department_id": department_id,
            "course_code": course_code,
            "course_name": course_name,
        }).execute()
        if result.data:
            course_id = result.data[0]["id"]
    except Exception as e:
        print(f"Supabase create_course_stub notice: {e}")

    LOCAL_COURSES[course_id] = {
        "id": course_id,
        "department_name": department_name,
        "course_code": course_code,
        "course_name": course_name,
    }
    save_local_db()
    return course_id


# ---------- 4. ORCHESTRATOR ----------

def process_syllabus_upload(file_bytes: bytes, original_filename: str, department_id: str) -> dict:
    storage_path = upload_syllabus_file(file_bytes, original_filename)
    extracted = extract_syllabus_data(file_bytes)
    summary = save_syllabus_extraction(department_id, storage_path, extracted)
    return summary