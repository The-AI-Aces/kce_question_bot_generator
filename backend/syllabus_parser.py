import os
import io
import re
import json
import time
import uuid
import copy
import hashlib
import pypdf
from pathlib import Path
from supabase import create_client
from dotenv import load_dotenv

from config import call_ollama_chat, is_supabase_available, get_supabase_client

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = get_supabase_client()

SYLLABUS_BUCKET = "syllabus-files"
DB_FILE = Path(__file__).resolve().parent / "local_db.json"


DANGLING_TOPIC_END_WORDS = {
    "and", "or", "the", "a", "an", "to", "of", "in", "for", "with", "on", "at",
    "from", "by", "as", "into", "between", "through", "during", "including",
    "such", "is", "are", "its", "their", "key", "ui", "ul", "high", "data",
    "de", "e", "non", "pre", "sub", "multi", "co", "re", "load", "store",
    "design", "requirement", "group", "interaction", "conduct", "wireflow"
}

CONTINUATION_TOPIC_START_WORDS = {
    "and", "or", "its", "their", "to", "of", "in", "for", "with", "on",
    "files", "definition", "elements", "accessibility", "fidelity",
    "operator", "functions", "loading", "imagery", "commerce", "identifying",
    "behaviors", "creation", "methodology", "usability", "psychology"
}


def repair_split_topic_list(raw_topics: list) -> list:
    """
    Rejoins topic strings that were split mid-phrase across PDF line wraps
    or compound-word hyphens (e.g., 'Psychology for e' + 'commerce sites.',
    'Demo on de' + 'identifying...', 'UX Design Process and' + 'its Methodology').
    """
    if not isinstance(raw_topics, list):
        return []

    cleaned_raw = []
    for item in raw_topics:
        if not isinstance(item, str):
            continue
        s = re.sub(r'\s+', ' ', item).strip()
        # Fix common OCR splits like "Design ing" -> "Designing", "Prototypin g" -> "Prototyping", "Ul" -> "UI"
        s = re.sub(r'\b([A-Za-z]{3,})\s+ing\b', r'\1ing', s)
        s = re.sub(r'\bUl\b', 'UI', s)
        if s:
            cleaned_raw.append(s)

    merged = []
    i = 0
    while i < len(cleaned_raw):
        curr = cleaned_raw[i]
        while i + 1 < len(cleaned_raw):
            nxt = cleaned_raw[i + 1]
            curr_words = curr.rstrip(".,;:-–— ").split()
            nxt_words = nxt.lstrip(".,;:-–— ").split()
            if not curr_words or not nxt_words:
                break

            last_w = re.sub(r'[^\w]', '', curr_words[-1]).lower()
            first_w = re.sub(r'[^\w]', '', nxt_words[0]).lower()

            # Check hyphenated prefix split e.g. ("e", "commerce"), ("de", "identifying"), ("high", "fidelity"), ("non", "linear")
            if (last_w in ("e", "de", "non", "pre", "sub", "multi", "co", "re") and first_w) or \
               (last_w == "high" and first_w == "fidelity"):
                curr = curr.rstrip(" -–—") + "-" + nxt.lstrip(" -–—")
                i += 1
                continue

            # Check if curr ends with a comma or dangling word, or nxt starts with lowercase / continuation word
            ends_with_comma = curr.rstrip().endswith(",")
            nxt_starts_lower = nxt[0].islower()
            should_join = (
                ends_with_comma
                or last_w in DANGLING_TOPIC_END_WORDS
                or first_w in CONTINUATION_TOPIC_START_WORDS
                or nxt_starts_lower
            )
            if should_join:
                curr = curr.rstrip(" ") + " " + nxt.lstrip(" ")
                i += 1
            else:
                break

        curr = curr.strip(" ,;.")
        if len(curr) > 2:
            merged.append(curr)
        i += 1

    return merged


def load_local_db():
    if DB_FILE.exists():
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                units_dict = data.get("units", {})
                for cid, u_list in units_dict.items():
                    if isinstance(u_list, list):
                        for u in u_list:
                            if isinstance(u, dict) and isinstance(u.get("topics"), list):
                                u["topics"] = repair_split_topic_list(u["topics"])
                return (
                    data.get("departments", {}),
                    data.get("courses", {}),
                    units_dict,
                    data.get("outcomes", {}),
                    data.get("uploads", {}),
                    data.get("unit3_cutoffs", {}),
                )
        except Exception as e:
            print(f"local_db load warning: {e}")
    return {}, {}, {}, {}, {}, {}


LOCAL_DEPARTMENTS, LOCAL_COURSES, LOCAL_SYLLABUS_UNITS, LOCAL_COURSE_OUTCOMES, LOCAL_SYLLABUS_UPLOADS, LOCAL_UNIT3_CUTOFFS = load_local_db()


def save_local_db():
    try:
        with open(DB_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "departments": LOCAL_DEPARTMENTS,
                "courses": LOCAL_COURSES,
                "units": LOCAL_SYLLABUS_UNITS,
                "outcomes": LOCAL_COURSE_OUTCOMES,
                "uploads": LOCAL_SYLLABUS_UPLOADS,
                "unit3_cutoffs": LOCAL_UNIT3_CUTOFFS,
            }, f, indent=2)
    except Exception as e:
        print(f"local_db save warning: {e}")


def save_unit3_cutoff(course_id: str, cutoff_topic: str):
    """Persists the selected Unit 3 cutoff topic for a syllabus so CIA 1 and CIA 2 stay consistent."""
    if not course_id or not cutoff_topic:
        return
    cid = str(course_id).strip()
    topic_str = str(cutoff_topic).strip()
    if not cid or not topic_str or topic_str.lower() == "unit 3 midpoint":
        return
    LOCAL_UNIT3_CUTOFFS[cid] = topic_str
    if cid in LOCAL_COURSES and isinstance(LOCAL_COURSES[cid], dict):
        LOCAL_COURSES[cid]["unit3_cutoff_topic"] = topic_str
    save_local_db()


def get_unit3_cutoff(course_id: str) -> str:
    """Retrieves the saved Unit 3 cutoff topic for a syllabus course_id, if any."""
    if not course_id:
        return ""
    cid = str(course_id).strip()
    if cid in LOCAL_UNIT3_CUTOFFS and LOCAL_UNIT3_CUTOFFS[cid]:
        return str(LOCAL_UNIT3_CUTOFFS[cid]).strip()
    if cid in LOCAL_COURSES and isinstance(LOCAL_COURSES[cid], dict):
        val = LOCAL_COURSES[cid].get("unit3_cutoff_topic")
        if val:
            return str(val).strip()
    return ""


_SUPABASE_AVAILABLE = None
_PDF_TEXT_CACHE = {}
_PARSED_SYLLABUS_CACHE = {}


def check_supabase() -> bool:
    global _SUPABASE_AVAILABLE
    if _SUPABASE_AVAILABLE is not None:
        return _SUPABASE_AVAILABLE
    _SUPABASE_AVAILABLE = is_supabase_available(supabase)
    return _SUPABASE_AVAILABLE


# ---------- 1. STORAGE ----------

def upload_syllabus_file(file_bytes: bytes, original_filename: str) -> str:
    """Uploads the raw PDF to Supabase Storage or returns local path."""
    ext = Path(original_filename).suffix or ".pdf"
    storage_path = f"{uuid.uuid4()}{ext}"

    if check_supabase():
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
    if check_supabase():
        try:
            return supabase.storage.from_(SYLLABUS_BUCKET).get_public_url(storage_path)
        except Exception:
            pass
    return f"/static/uploads/{storage_path}"


# ---------- 2. OLLAMA EXTRACTION ----------

EXTRACTION_PROMPT = """
You are reading a college syllabus document (course outline PDF).

Extract the following and reply ONLY as valid JSON, nothing else:

{
  "course_code": "string, exact course code found in document (e.g. CS3351, 23ADR507, etc.)",
  "course_name": "string, exact title of the course",
  "department": "string, department name if mentioned in document or header",
  "semester": 5,
  "units": [
    {
      "unit_number": 1,
      "unit_title": "string, the unit heading",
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
    if not file_bytes:
        return ""
    file_hash = hashlib.sha256(file_bytes).hexdigest()
    if file_hash in _PDF_TEXT_CACHE:
        return _PDF_TEXT_CACHE[file_hash]

    text_out = ""
    # Check if bytes start with %PDF header before invoking pypdf
    if file_bytes.lstrip()[:4] == b"%PDF":
        try:
            reader = pypdf.PdfReader(io.BytesIO(file_bytes))
            extracted = []
            for page in reader.pages:
                t = page.extract_text()
                if t:
                    extracted.append(t)
            text_out = "\n".join(extracted)
        except Exception as e:
            print(f"PDF text extraction warning: {e}")

    if not text_out.strip():
        try:
            decoded = file_bytes.decode("utf-8", errors="ignore")
            if decoded.strip():
                text_out = decoded
        except Exception:
            pass

    _PDF_TEXT_CACHE[file_hash] = text_out
    return text_out


def sanitize_course_title(raw_name: str, course_code: str = "") -> str:
    """Universally cleans any extracted syllabus course title, removing credit strings, unit markers,
    dangling punctuation, institutional headers, and colon/dash topic dumps."""
    if not raw_name:
        return "CORE ENGINEERING"

    # 1. Take first line only
    t = str(raw_name).splitlines()[0].strip()

    # 2. Strip leading labels: "Course Title:", "Subject:", "Course Name:", "Paper:", etc.
    t = re.sub(r'^(?:course\s*(?:name|title|code)?|subject\s*(?:name|title)?|paper\s*(?:name|title)?)\s*[:\-–—]+\s*', '', t, flags=re.IGNORECASE)

    # 3. Strip course code if present in title (both explicit and pattern)
    if course_code and course_code.strip() and course_code.strip().upper() != "COURSE":
        t = re.sub(rf'\b{re.escape(course_code.strip())}\b[:\-–—\s]*', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\b([0-9]{2}[A-Z]{2,4}[0-9]{3,4}[A-Z]?|[A-Z]{2,4}[0-9]{3,5}[A-Z]?)\b[:\-–—\s]*', '', t)

    # 4. Strip parentheses contents like (Common to CSE & IT) or (Regulations 2021) or (Autonomous)
    t = re.sub(r'[\(\[\{].*?[\)\]\}]', '', t)

    # 5. Strip credit markers and hours
    # E.g. L T P C, L : T : P : C, 3 0 0 3, Credits: 3, 45 Hours, etc.
    t = re.sub(r'\bL\s*[:\-–]?\s*T\s*[:\-–]?\s*P\s*[:\-–]?\s*C\b.*$', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\b\d\s+\d\s+\d\s+\d\b.*$', '', t)
    t = re.sub(r'\b(?:credits?|periods?|hours?|total\s*hours?)\s*[:\-–]?\s*\d+.*$', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\b\d+\s*(?:credits?|periods?|hours?)\b.*$', '', t, flags=re.IGNORECASE)

    # 6. Strip unit / syllabus / module markers if attached
    t = re.sub(r'\b(?:unit|module|chapter)\s+[0-9ivx]+.*$', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\b(?:course\s+outcomes?|objectives?|syllabus|text\s*books?|references?).*$', '', t, flags=re.IGNORECASE)

    # 7. Strip institutional boilerplate
    t = re.sub(r'\(?\s*autonomous\s*\)?', '', t, flags=re.IGNORECASE)
    t = re.sub(r'coimbatore\s*[-–—]?\s*[0-9]{2,6}', '', t, flags=re.IGNORECASE)
    t = re.sub(r'karpagam\s+college\s+of\s+engineering', '', t, flags=re.IGNORECASE)
    t = re.sub(r'anna\s+university.*$', '', t, flags=re.IGNORECASE)
    t = re.sub(r'regulations?\s+[0-9]{4}.*$', '', t, flags=re.IGNORECASE)
    t = re.sub(r'choice\s+based\s+credit\s+system.*$', '', t, flags=re.IGNORECASE)
    t = re.sub(r'cbcs.*$', '', t, flags=re.IGNORECASE)

    # Strip any dangling brackets
    t = re.sub(r'[\(\[\{\)\]\}]', '', t)

    # 8. Colon & topic dump handling:
    # If colon exists and what follows looks like topics or is long, keep only before colon
    if ':' in t:
        parts = t.split(':', 1)
        before_col = parts[0].strip()
        after_col = parts[1].strip()
        topic_indicators = ['component', 'intro', 'flow', 'network', 'protocol', 'model', 'data', 'concept', '–', '-', '•', ';']
        if (3 <= len(before_col) <= 60 and len(before_col.split()) <= 7 and 
            (any(w in after_col.lower() for w in topic_indicators) or len(after_col.split()) > 3)):
            t = before_col

    # 9. Dash-separated topic sequences:
    # If string has multiple dashes (e.g. "Components - Data Flow - Networks") or is very long with a dash
    dash_parts = re.split(r'[\-–—]', t)
    if len(dash_parts) >= 2:
        first_part = dash_parts[0].strip()
        if 3 <= len(first_part) <= 60 and len(first_part.split()) <= 7:
            second_part = dash_parts[1].strip()
            if (len(dash_parts) >= 3 or 
                any(w in second_part.lower() for w in ['unit', 'intro', 'chapter', 'data flow', 'categories', 'network', 'model', 'protocol', 'semester']) or
                len(t) > 35):
                t = first_part

    # 10. Clean punctuation and whitespace
    t = re.sub(r'[\s\-–—:,./]+$', '', t).strip()
    t = re.sub(r'^[\s\-–—:,./]+', '', t).strip()
    t = re.sub(r'\s+', ' ', t).strip()

    # 11. Word count cap: genuine course titles are 1-7 words
    words = t.split()
    if len(words) > 7:
        t = " ".join(words[:6])

    t = t.strip(" ,-–—:\t\r\n")
    return t.upper() if (t and len(t) >= 3) else "CORE ENGINEERING"


def fast_parse_syllabus_text(text: str) -> dict:
    """Extracts curriculum units, topics, and course outcomes using fast pattern matching in <0.1s."""
    roman_map = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5}

    unit_pattern = re.compile(
        r'(?:UNIT|MODULE)[\s\-–—:]+([I|V|X|1-5]+)[:\s\-–—]+([^\n\r]+)([\s\S]*?)(?=(?:UNIT|MODULE)[\s\-–—:]+[I|V|X|1-5]+|COURSE OUTCOMES|REFERENCES|TEXT BOOKS|TOTAL\s*:\s*\d+|$)',
        re.IGNORECASE
    )
    matches = list(unit_pattern.finditer(text))
    extracted_units = []

    for m in matches:
        raw_num = m.group(1).strip().upper()
        unit_num = roman_map.get(raw_num)
        if not unit_num:
            continue
        raw_title = m.group(2).strip()
        body = m.group(3).strip()

        # Separate unit title from hours
        h_match = re.match(r'^(.*?)\s+(\d{1,2})\s*(.*)$', raw_title)
        if h_match:
            title = h_match.group(1).strip()
            extra_body = h_match.group(3).strip()
            body = (extra_body + ' ' + body).strip()
        else:
            title = raw_title
        title = re.sub(r'\s+', ' ', title).title()

        # Rejoin PDF hyphenated line breaks and soft line wraps before splitting into topics
        normalized_body = re.sub(r'([A-Za-z])\-\s*[\r\n]+\s*([A-Za-z])', r'\1-\2', body)
        normalized_body = re.sub(r'[\r\n]+(?=\s*[^\u2219\u2022•])', ' ', normalized_body)
        normalized_body = re.sub(r'\b([A-Za-z]{3,})\s+ing\b', r'\1ing', normalized_body)
        normalized_body = re.sub(r'\bUl\b', 'UI', normalized_body)

        # Split only on bullets, semicolons, en/em-dashes, or spaced hyphens — NEVER on unspaced hyphens inside compound words
        raw_parts = re.split(r'[\u2219\u2022•;\–—]|\s+\-\s+|\.\s+(?=[A-Z])', normalized_body)
        topics = [
            re.sub(r'\s+', ' ', p).strip(" ,;.") for p in raw_parts
            if len(re.sub(r'\s+', ' ', p).strip(" ,;.")) > 3 and not re.search(r'\b(hours|period|unit|total)\b', p, re.IGNORECASE)
        ]
        topics = repair_split_topic_list(topics)
        extracted_units.append({
            "unit_number": unit_num,
            "unit_title": f"Unit {raw_num}: {title}",
            "topics": topics if topics else [f"Unit {unit_num} Core Concepts"]
        })

    # Deduplicate units by unit_number
    unique_units = {}
    for u in extracted_units:
        num = u["unit_number"]
        if num not in unique_units:
            unique_units[num] = u
        else:
            for t in u.get("topics", []):
                if t not in unique_units[num]["topics"]:
                    unique_units[num]["topics"].append(t)

    sorted_units = [unique_units[k] for k in sorted(unique_units.keys())]

    if len(sorted_units) >= 3:
        existing_nums = {u["unit_number"] for u in sorted_units}
        for n in range(1, 6):
            if n not in existing_nums:
                sorted_units.append({
                    "unit_number": n,
                    "unit_title": f"Unit {n}: Core Topics and Applied Principles",
                    "topics": [f"Fundamental principles of Unit {n}", f"Key methodologies and implementation in Unit {n}"]
                })
        sorted_units.sort(key=lambda u: u["unit_number"])

        outcomes = []
        co_matches = re.finditer(r'CO\s*([1-5])[:\s\-]+([^\n\r]+)', text, re.IGNORECASE)
        for cm in co_matches:
            c_num = int(cm.group(1))
            c_desc = cm.group(2).strip()
            k_match = re.search(r'\bK([1-6])\b', c_desc, re.IGNORECASE)
            k_val = int(k_match.group(1)) if k_match else (2 if c_num == 1 else 3)
            outcomes.append({
                "co_number": c_num,
                "max_k_level": k_val,
                "description": c_desc
            })

        if not outcomes:
            outcomes = [
                {"co_number": 1, "max_k_level": 3, "description": "Understand core principles of Unit 1."},
                {"co_number": 2, "max_k_level": 3, "description": "Apply methodologies of Unit 2."},
                {"co_number": 3, "max_k_level": 3, "description": "Implement practical applications of Unit 3."},
                {"co_number": 4, "max_k_level": 4, "description": "Analyze complex frameworks in Unit 4."},
                {"co_number": 5, "max_k_level": 4, "description": "Evaluate advanced strategies and implementations in Unit 5."}
            ]

        return {
            "units": sorted_units[:5],
            "outcomes_k_levels": outcomes
        }

    return None


def extract_syllabus_data(file_bytes: bytes, max_retries: int = 4) -> dict:
    """Extracts ONLY curriculum units and course outcomes from the uploaded syllabus PDF.
    Caches parsed result by SHA-256 of file_bytes so repeated calls reuse the parsed syllabus immediately.
    Header fields (department, semester, course_code, course_name) are NOT auto-detected
    here — they are provided directly by the user via the input form."""
    file_hash = hashlib.sha256(file_bytes or b"").hexdigest()
    if file_hash in _PARSED_SYLLABUS_CACHE:
        return copy.deepcopy(_PARSED_SYLLABUS_CACHE[file_hash])

    pdf_text = extract_pdf_text(file_bytes)

    # 1. Fast Pattern Extraction (<0.1 second)
    fast_data = fast_parse_syllabus_text(pdf_text)
    if fast_data and len(fast_data.get("units", [])) >= 3:
        result = {
            "units": fast_data["units"],
            "outcomes_k_levels": fast_data.get("outcomes_k_levels", []),
        }
        _PARSED_SYLLABUS_CACHE[file_hash] = copy.deepcopy(result)
        return result

    # 2. Targeted Prompt Extraction (units and outcomes only)
    trimmed_text = pdf_text
    unit_start = re.search(r'(?:UNIT|MODULE)[\s\-–—:]+[I|1]', pdf_text, re.IGNORECASE)
    if unit_start:
        start_pos = max(0, unit_start.start() - 500)
        trimmed_text = pdf_text[start_pos:start_pos + 3500]
    else:
        trimmed_text = pdf_text[:3500]

    if trimmed_text.strip():
        prompt = f"""
{EXTRACTION_PROMPT}

Syllabus Document Text:
{trimmed_text}
"""
        try:
            data = call_ollama_chat(prompt, response_json=True, timeout=12, max_tokens=1024)
            if isinstance(data, dict) and data.get("units"):
                result = {
                    "units": data["units"],
                    "outcomes_k_levels": data.get("outcomes_k_levels", []),
                }
                _PARSED_SYLLABUS_CACHE[file_hash] = copy.deepcopy(result)
                return result
        except Exception as e:
            print(f"Syllabus extraction notice: {e}")

    # 3. Dynamic Fallback (units and outcomes only; header comes from user input form)
    fallback_result = {
        "units": [
            {
                "unit_number": i,
                "unit_title": f"Unit {i}: Core Concepts and Applied Principles {i}",
                "topics": [
                    f"Fundamental principles of Unit {i}",
                    f"Methodologies and frameworks of Unit {i}",
                    f"Practical implementations and analysis in Unit {i}"
                ]
            }
            for i in range(1, 6)
        ],
        "outcomes_k_levels": [
            {"co_number": i, "max_k_level": 3, "description": f"Understand and apply concepts of Unit {i}."}
            for i in range(1, 6)
        ]
    }
    _PARSED_SYLLABUS_CACHE[file_hash] = copy.deepcopy(fallback_result)
    return fallback_result


# ---------- 3. DB PERSISTENCE ----------

def find_or_create_department(department_name: str, department_code: str) -> str:
    # 1. Look up existing department in local DB first by name or code
    for d_id, d in LOCAL_DEPARTMENTS.items():
        if d.get("name", "").strip().lower() == department_name.strip().lower() or \
           d.get("code", "").strip().upper() == department_code.strip().upper():
            return d_id

    # 2. If Supabase is available, sync to Supabase
    if check_supabase():
        try:
            existing = (
                supabase.table("departments")
                .select("id")
                .eq("code", department_code)
                .limit(1)
                .execute()
            )
            if existing.data:
                dept_id = existing.data[0]["id"]
                LOCAL_DEPARTMENTS[dept_id] = {"id": dept_id, "name": department_name, "code": department_code}
                save_local_db()
                return dept_id

            result = supabase.table("departments").insert({
                "name": department_name,
                "code": department_code,
            }).execute()
            if result.data:
                dept_id = result.data[0]["id"]
                LOCAL_DEPARTMENTS[dept_id] = {"id": dept_id, "name": department_name, "code": department_code}
                save_local_db()
                return dept_id
        except Exception as e:
            print(f"Supabase find_or_create_department notice: {e}")

    dept_id = str(uuid.uuid4())
    LOCAL_DEPARTMENTS[dept_id] = {"id": dept_id, "name": department_name, "code": department_code}
    save_local_db()
    return dept_id


def save_syllabus_extraction(department_id: str, storage_path: str, extracted: dict, user_department: str = None) -> dict:
    # Do NOT auto-detect or infer department, semester, course_code, or course_name from the syllabus or DB.
    # Only store the curriculum units and course outcomes for this upload session.
    units = extracted.get("units")
    if not isinstance(units, list) or not units:
        units = [
            {
                "unit_number": i,
                "unit_title": f"Unit {i}: Core Concepts and Module {i}",
                "topics": [
                    f"Fundamental principles of Unit {i}",
                    f"Methodologies and frameworks of Unit {i}",
                    f"Practical applications and analysis in Unit {i}"
                ]
            }
            for i in range(1, 6)
        ]

    outcomes = extracted.get("outcomes_k_levels", [])
    sorted_outcomes = sorted(outcomes, key=lambda o: o["co_number"]) if outcomes else []

    # Generate fresh IDs for this upload session
    course_id = str(uuid.uuid4())
    upload_id = str(uuid.uuid4())

    LOCAL_SYLLABUS_UNITS[course_id] = units
    LOCAL_COURSE_OUTCOMES[course_id] = sorted_outcomes
    LOCAL_SYLLABUS_UPLOADS[upload_id] = {"id": upload_id, "course_id": course_id, "status": "pending"}
    save_local_db()

    return {
        "course_id": course_id,
        "upload_id": upload_id,
        "units": units,
        "outcomes": sorted_outcomes,
    }


def confirm_syllabus_upload(upload_id: str):
    if check_supabase():
        try:
            supabase.table("syllabus_uploads").update({"status": "confirmed"}).eq("id", upload_id).execute()
        except Exception as e:
            print(f"Supabase confirm_syllabus_upload notice: {e}")

    if upload_id in LOCAL_SYLLABUS_UPLOADS:
        LOCAL_SYLLABUS_UPLOADS[upload_id]["status"] = "confirmed"
        save_local_db()


def lookup_course(department_name: str, course_code: str):
    if check_supabase():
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

    # Fallback to persistent local storage (prefer courses that already have parsed units)
    matched_entry = None
    for c_id, c in LOCAL_COURSES.items():
        if c.get("course_code", "").strip().lower() == course_code.strip().lower():
            has_syl = bool(LOCAL_SYLLABUS_UNITS.get(c_id))
            if has_syl:
                return {
                    "course_id": c_id,
                    "course_name": c.get("course_name", "Course"),
                    "course_code": c.get("course_code", course_code),
                    "has_syllabus": True,
                }
            if matched_entry is None:
                matched_entry = {
                    "course_id": c_id,
                    "course_name": c.get("course_name", "Course"),
                    "course_code": c.get("course_code", course_code),
                    "has_syllabus": False,
                }

    if matched_entry:
        return matched_entry

    return None


def create_course_stub(department_name: str, course_code: str, course_name: str) -> str:
    course_id = str(uuid.uuid4())
    if check_supabase():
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

def process_syllabus_upload(file_bytes: bytes, original_filename: str, department_id: str, user_department: str = None) -> dict:
    storage_path = upload_syllabus_file(file_bytes, original_filename)
    extracted = extract_syllabus_data(file_bytes)
    summary = save_syllabus_extraction(department_id, storage_path, extracted, user_department=user_department)
    try:
        from paper_generator import extract_clean_concept_phrases
        course_id = summary.get("course_id", "")
        units = summary.get("units", [])
        u3 = next((u for u in units if isinstance(u, dict) and int(u.get("unit_number", 0) or 0) == 3), None)
        u3_topics = extract_clean_concept_phrases(u3.get("topics", [])) if u3 else []
        summary["unit3_topics"] = u3_topics
        saved_cutoff = get_unit3_cutoff(course_id)
        if not saved_cutoff and u3_topics:
            mid_idx = max(0, (len(u3_topics) + 1) // 2 - 1)
            saved_cutoff = u3_topics[mid_idx]
        summary["unit3_cutoff_topic"] = saved_cutoff
    except Exception:
        pass
    return summary