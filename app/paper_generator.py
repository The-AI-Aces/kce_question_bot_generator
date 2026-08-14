import os
import re
import json
import time
import random
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from supabase import create_client
from dotenv import load_dotenv

from config import call_ollama_chat

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY"))

_FETCH_EXECUTOR = ThreadPoolExecutor(max_workers=3, thread_name_prefix="course-fetch")


class GeminiUnavailableError(RuntimeError):
    """Alias for backwards compatibility when model is unavailable."""
    pass


def ask_gemini_json(prompt: str, max_retries: int = 4):
    """
    Calls local Ollama chat endpoint via call_ollama_chat.
    """
    return call_ollama_chat(prompt, response_json=True)


# ---------- 1. FETCH COURSE CONTEXT ----------

def extract_clean_concept_phrases(topics: list) -> list:
    """Splits long concatenated topic strings into clean individual concept phrases."""
    concepts = []
    for t in topics:
        if not isinstance(t, str):
            continue
        parts = re.split(r'[,;\-\n]', t)
        for p in parts:
            cleaned = p.strip()
            if len(cleaned) > 2 and not cleaned.lower().startswith("unit"):
                concepts.append(cleaned)
    return concepts or topics


def fetch_course_context(course_id: str):
    try:
        course_future = _FETCH_EXECUTOR.submit(
            lambda: supabase.table("courses").select("*").eq("id", course_id).single().execute().data
        )
        units_future = _FETCH_EXECUTOR.submit(
            lambda: supabase.table("syllabus_units")
            .select("*")
            .eq("course_id", course_id)
            .order("unit_number")
            .execute()
            .data
        )
        outcomes_future = _FETCH_EXECUTOR.submit(
            lambda: supabase.table("course_outcomes")
            .select("*")
            .eq("course_id", course_id)
            .order("unit_number")
            .execute()
            .data
        )

        course = course_future.result()
        units = units_future.result()
        outcomes = outcomes_future.result()

        if course and units:
            co_by_unit = {o["unit_number"]: o for o in (outcomes or [])}
            unit_by_number = {u["unit_number"]: u for u in units}
            return course, unit_by_number, co_by_unit
    except Exception as e:
        print(f"Supabase fetch_course_context notice: {e}")

    from syllabus_parser import LOCAL_COURSES, LOCAL_SYLLABUS_UNITS, LOCAL_COURSE_OUTCOMES

    course = LOCAL_COURSES.get(course_id, {
        "id": course_id,
        "course_code": "23ADR507",
        "course_name": "Data Visualization"
    })
    units = LOCAL_SYLLABUS_UNITS.get(course_id, [])
    outcomes = LOCAL_COURSE_OUTCOMES.get(course_id, [])

    unit_by_number = {u["unit_number"]: u for u in units}
    co_by_unit = {o["unit_number"]: o for o in outcomes}

    for un in range(1, 6):
        if un not in co_by_unit:
            co_by_unit[un] = {"co_number": un, "unit_number": un, "max_k_level": 3}
        if un not in unit_by_number:
            unit_by_number[un] = {"unit_number": un, "unit_title": f"Unit {un}", "topics": ["Definition and methodology", "Design objectives", "Data representation and presentation", "Seven stages of visualization"]}

    return course, unit_by_number, co_by_unit


def slice_topics(topics: list, start_topic: str = None, end_topic: str = None):
    clean = extract_clean_concept_phrases(topics)
    if not clean:
        return ["General Unit 3 Topics"]
    if not start_topic and not end_topic:
        return clean

    start_idx = 0
    end_idx = len(clean)

    if start_topic:
        found = False
        for i, t in enumerate(clean):
            if start_topic.strip().lower() in t.lower():
                start_idx = i
                found = True
                break
        if not found:
            start_idx = max(0, len(clean) // 2)

    if end_topic:
        found = False
        for i, t in enumerate(clean):
            if end_topic.strip().lower() in t.lower():
                end_idx = i + 1
                found = True
                break
        if not found:
            end_idx = max(1, len(clean) // 2)

    return clean[start_idx:end_idx] or clean


# ---------- 2. QUESTION GENERATION ----------

def normalize_k_level(value):
    if isinstance(value, int):
        return value
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits) if digits else 3


def generate_single_unit_section(spec: dict) -> dict:
    """Generates natural, realistic exam questions for a single unit section."""
    unit_num = spec["unit_number"]
    unit_title = spec["unit_title"]
    co_num = spec["co_number"]
    raw_topics = spec["topics"] or ["Core principles", "Design methodologies", "Implementation techniques"]
    clean_concepts = extract_clean_concept_phrases(raw_topics)
    topics_text = "\n".join(f"- {t}" for t in clean_concepts)

    two_count = spec["two_mark_count"]
    sixteen_count = spec["sixteen_mark_slots"]
    sixteen_k = max(spec["sixteen_mark_k_level"], 3)

    two_mark_examples = []
    for i in range(1, two_count + 1):
        k_lev = 1 if i % 2 != 0 else 2
        concept = clean_concepts[(i - 1) % len(clean_concepts)]
        if k_lev == 1:
            two_mark_examples.append(f'{{"text": "What is {concept}?", "co": {co_num}, "k_level": 1}}')
        else:
            two_mark_examples.append(f'{{"text": "Explain the significance of {concept}.", "co": {co_num}, "k_level": 2}}')
    two_mark_json_str = ",\n    ".join(two_mark_examples)

    sixteen_mark_examples = []
    for i in range(1, sixteen_count + 1):
        concept = clean_concepts[(i - 1) % len(clean_concepts)]
        if i % 2 == 1:
            parts_a = f'[{{"label": "i.", "text": "Analyze the methodologies and key applications of {concept}.", "marks": 8}}, {{"label": "ii.", "text": "Evaluate the design principles and features of {concept}.", "marks": 8}}]'
            parts_b = f'[{{"label": "i.", "text": "Discuss the comprehensive working mechanism and structural implementation of {concept}.", "marks": 16}}]'
        else:
            parts_a = f'[{{"label": "i.", "text": "Detail the core mechanisms and underlying principles of {concept}.", "marks": 10}}, {{"label": "ii.", "text": "Compare performance characteristics and advantages of {concept}.", "marks": 6}}]'
            parts_b = f'[{{"label": "i.", "text": "Examine the technical workflow and implementation steps of {concept}.", "marks": 8}}, {{"label": "ii.", "text": "Assess key optimization strategies and trade-offs for {concept}.", "marks": 8}}]'

        sixteen_mark_examples.append(f"""{{
      "primary": {{"co": {co_num}, "k_level": {sixteen_k}, "parts": {parts_a}}},
      "or_alt": {{"co": {co_num}, "k_level": {sixteen_k}, "parts": {parts_b}}}
    }}""")
    sixteen_mark_json_str = ",\n    ".join(sixteen_mark_examples)

    prompt = f"""
You are setting an official university exam paper for Unit {unit_num}: {unit_title} (CO{co_num}).

Syllabus Concepts:
{topics_text}

CRITICAL RULES FOR NATURAL QUESTION WRITING:
1. Write CLEAN, NATURAL, DIRECT university exam questions.
2. DO NOT use clumsy repeated phrases like "in the context of" or long concatenated topic lists.
3. Keep 2-mark questions short and clear (e.g., "What is a scatter plot?", "Define visualization design objectives.", "Explain the purpose of indicator charts.").
4. Two-mark questions MUST strictly alternate between K1 (Remember) and K2 (Understand).
5. Sixteen-mark questions MUST be at K-level {sixteen_k} (Apply/Analyze/Evaluate) and sub-parts MUST sum to 16 (ONLY 16, 8+8, or 10+6).

Return ONLY valid JSON in this exact structure:
{{
  "unit_number": {unit_num},
  "unit_title": "{unit_title}",
  "two_mark_questions": [
    {two_mark_json_str}
  ],
  "sixteen_mark_pairs": [
    {sixteen_mark_json_str}
  ]
}}
"""
    try:
        data = ask_gemini_json(prompt)
        if isinstance(data, dict):
            return data
    except Exception as e:
        print(f"Notice: Unit {unit_num} generation fallback ({e})")

    return {}


def ensure_exact_question_counts(sections: list, sections_spec: list):
    """Guarantees exact question count & subpart compliance for every section."""
    sections_by_unit = {}
    if isinstance(sections, list):
        for s in sections:
            if isinstance(s, dict) and "unit_number" in s:
                sections_by_unit[s["unit_number"]] = s

    final_sections = []

    for spec in sections_spec:
        unit_num = spec["unit_number"]
        two_count_needed = spec["two_mark_count"]
        sixteen_count_needed = spec["sixteen_mark_slots"]
        co_num = spec["co_number"]
        raw_topics = spec["topics"] or [f"Unit {unit_num} Core Concepts"]
        clean_concepts = extract_clean_concept_phrases(raw_topics)
        target_k = max(spec["sixteen_mark_k_level"], 3)

        sec = sections_by_unit.get(unit_num)
        if not isinstance(sec, dict):
            sec = {
                "unit_number": unit_num,
                "unit_title": spec["unit_title"],
                "two_mark_questions": [],
                "sixteen_mark_pairs": [],
            }

        # 1. Fill 2-mark questions
        q_list = sec.get("two_mark_questions")
        if not isinstance(q_list, list):
            q_list = []

        valid_q_list = []
        for q in q_list:
            if isinstance(q, dict) and "text" in q:
                kl = normalize_k_level(q.get("k_level", 1))
                q["k_level"] = min(max(kl, 1), 2)
                q["co"] = co_num
                valid_q_list.append(q)

        while len(valid_q_list) < two_count_needed:
            idx = len(valid_q_list) + 1
            k_lev = 1 if idx % 2 != 0 else 2
            concept = clean_concepts[(idx - 1) % len(clean_concepts)]
            valid_q_list.append({
                "text": f"What is meant by {concept}?" if k_lev == 1 else f"Explain the significance and key features of {concept}.",
                "co": co_num,
                "k_level": k_lev,
            })
        sec["two_mark_questions"] = valid_q_list[:two_count_needed]

        # 2. Fill 16-mark pairs & enforce K >= 3
        p_list = sec.get("sixteen_mark_pairs")
        if not isinstance(p_list, list):
            p_list = []

        valid_p_list = []
        for p in p_list:
            if isinstance(p, dict):
                valid_p_list.append(p)

        while len(valid_p_list) < sixteen_count_needed:
            idx = len(valid_p_list) + 1
            concept = clean_concepts[(idx - 1) % len(clean_concepts)]
            valid_p_list.append({
                "primary": {
                    "co": co_num,
                    "k_level": target_k,
                    "parts": [
                        {"label": "i.", "text": f"Analyze in detail the key principles, methodologies, and practical applications of {concept}.", "marks": 8},
                        {"label": "ii.", "text": f"Evaluate the architectural design and performance considerations of {concept}.", "marks": 8}
                    ]
                },
                "or_alt": {
                    "co": co_num,
                    "k_level": target_k,
                    "parts": [
                        {"label": "i.", "text": f"Discuss the comprehensive working mechanism and structural implementation of {concept}.", "marks": 16}
                    ]
                }
            })

        for p in valid_p_list:
            if isinstance(p, dict):
                for k in ("primary", "or_alt"):
                    if k in p and isinstance(p[k], dict):
                        p[k]["co"] = co_num
                        p[k]["k_level"] = max(normalize_k_level(p[k].get("k_level", 3)), 3)

        sec["sixteen_mark_pairs"] = valid_p_list[:sixteen_count_needed]
        final_sections.append(sec)

    return final_sections


def generate_full_paper(sections_spec: list):
    """Generates all unit sections in parallel using multi-threaded execution for maximum speed."""
    sections = []
    with ThreadPoolExecutor(max_workers=len(sections_spec) or 1) as executor:
        futures = [executor.submit(generate_single_unit_section, spec) for spec in sections_spec]
        for f in futures:
            try:
                sec = f.result()
                if sec:
                    sections.append(sec)
            except Exception as e:
                print(f"Parallel unit generation notice: {e}")

    return ensure_exact_question_counts(sections, sections_spec)


def build_sections_spec(unit_by_number, co_by_unit, unit_specs):
    specs = []
    for unit_number, two_mark_count, sixteen_mark_slots, topics_override in unit_specs:
        unit = unit_by_number.get(unit_number, {"unit_title": f"Unit {unit_number}", "topics": []})
        co = co_by_unit.get(unit_number, {"co_number": unit_number, "max_k_level": 3})
        topics = topics_override if topics_override is not None else unit.get("topics", [])
        if not topics:
            topics = [f"Unit {unit_number} Core Concepts"]
        max_k = co.get("max_k_level", 3)

        two_mark_k_level = min(max(max_k, 1), 2)
        sixteen_mark_k_level = max(max_k, 3)

        specs.append({
            "unit_number": unit_number,
            "unit_title": unit.get("unit_title", f"Unit {unit_number}"),
            "topics": topics,
            "co_number": co.get("co_number", unit_number),
            "two_mark_k_level": two_mark_k_level,
            "sixteen_mark_k_level": sixteen_mark_k_level,
            "two_mark_count": two_mark_count,
            "sixteen_mark_slots": sixteen_mark_slots,
        })
    return specs


# ---------- 3. EXAM PAPER BUILDERS ----------

def build_cia1_paper(course_id: str, unit3_end_topic: str = "Unit 3 Midpoint"):
    course, unit_by_number, co_by_unit = fetch_course_context(course_id)
    u3_topics_list = unit_by_number.get(3, {}).get("topics", [])
    unit3_topics = slice_topics(u3_topics_list, end_topic=unit3_end_topic or "Unit 3 Midpoint")

    unit_specs = [
        (1, 4, 2, None),          # Unit 1: 4 Two-marks, 2 Sixteen-mark OR-pairs
        (2, 4, 2, None),          # Unit 2: 4 Two-marks, 2 Sixteen-mark OR-pairs
        (3, 2, 1, unit3_topics),  # Unit 3: 2 Two-marks, 1 Sixteen-mark OR-pair
    ]
    specs = build_sections_spec(unit_by_number, co_by_unit, unit_specs)
    sections = generate_full_paper(specs)

    return {
        "exam_type": "CIA1",
        "course_code": course.get("course_code", "23ADR507"),
        "course_name": course.get("course_name", "Data Visualization"),
        "total_marks": 100,
        "sections": sections,
    }


def build_cia2_paper(course_id: str, unit3_start_topic: str = "Unit 3 Midpoint"):
    course, unit_by_number, co_by_unit = fetch_course_context(course_id)
    u3_topics_list = unit_by_number.get(3, {}).get("topics", [])
    unit3_topics = slice_topics(u3_topics_list, start_topic=unit3_start_topic or "Unit 3 Midpoint")

    unit_specs = [
        (3, 2, 1, unit3_topics),  # Unit 3: 2 Two-marks, 1 Sixteen-mark OR-pair
        (4, 4, 2, None),          # Unit 4: 4 Two-marks, 2 Sixteen-mark OR-pairs
        (5, 4, 2, None),          # Unit 5: 4 Two-marks, 2 Sixteen-mark OR-pairs
    ]
    specs = build_sections_spec(unit_by_number, co_by_unit, unit_specs)
    sections = generate_full_paper(specs)

    return {
        "exam_type": "CIA2",
        "course_code": course.get("course_code", "23ADR507"),
        "course_name": course.get("course_name", "Data Visualization"),
        "total_marks": 100,
        "sections": sections,
    }


def build_sem_paper(course_id: str):
    course, unit_by_number, co_by_unit = fetch_course_context(course_id)

    unit_specs = [
        (1, 2, 1, None),  # Unit 1: 2 Two-marks, 1 Sixteen-mark OR-pair
        (2, 2, 1, None),  # Unit 2: 2 Two-marks, 1 Sixteen-mark OR-pair
        (3, 2, 1, None),  # Unit 3: 2 Two-marks, 1 Sixteen-mark OR-pair
        (4, 2, 1, None),  # Unit 4: 2 Two-marks, 1 Sixteen-mark OR-pair
        (5, 2, 1, None),  # Unit 5: 2 Two-marks, 1 Sixteen-mark OR-pair
    ]
    specs = build_sections_spec(unit_by_number, co_by_unit, unit_specs)
    sections = generate_full_paper(specs)

    return {
        "exam_type": "SEM",
        "course_code": course.get("course_code", "23ADR507"),
        "course_name": course.get("course_name", "Data Visualization"),
        "total_marks": 100,
        "sections": sections,
    }


def build_custom_paper(course_id: str, unit_number: int, two_mark_count: int = 0, sixteen_mark_slots: int = 0):
    course, unit_by_number, co_by_unit = fetch_course_context(course_id)

    specs = build_sections_spec(unit_by_number, co_by_unit, [(unit_number, two_mark_count, sixteen_mark_slots, None)])
    sections = generate_full_paper(specs)

    return {
        "exam_type": "CUSTOM",
        "course_code": course.get("course_code", "23ADR507"),
        "course_name": course.get("course_name", "Data Visualization"),
        "sections": sections,
    }


def regenerate_single_question(unit_title, co_number, k_level, original_text, instruction, mark_type, is_two_mark=False):
    if is_two_mark:
        k_level = min(max(k_level, 1), 2)
    else:
        k_level = max(k_level, 3)

    prompt = f"""
You are editing ONE exam question from unit "{unit_title}".
Original question: {original_text}
This question is worth: {mark_type}
It must stay at Bloom's Taxonomy level K{k_level} and mapped to CO{co_number}.
{"This is a 2-mark question, so it must stay strictly at K1 or K2." if is_two_mark else "This is a 16-mark question, so it must stay strictly ABOVE K2 (K3, K4, K5)."}

User's requested change: {instruction}

Return ONLY JSON: {{"text": "the revised question text"}}
"""
    return ask_gemini_json(prompt)["text"]