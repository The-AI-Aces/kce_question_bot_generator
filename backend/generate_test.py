import os
import json
import uuid
import re
from pathlib import Path
from supabase import create_client
from dotenv import load_dotenv

from config import call_ollama_chat, is_supabase_available, get_supabase_client

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = get_supabase_client()
from test_logic import (
    LOCAL_TESTS,
    save_local_tests,
    shuffle_mcq_options,
    sanitize_question_starter_code,
    ensure_complete_question_sentence,
    assign_question_marks,
    fallback_generate_coding,
    fallback_generate_mcq,
    fallback_generate_interview,
    normalize_coding_topic,
    fallback_extract_intent,
    KNOWN_BANK_TOPICS,
)


def ask_gemini_json(prompt: str):
    return call_ollama_chat(prompt, response_json=True, max_tokens=1536, timeout=15)

_DEFAULT_ASK_GEMINI_JSON = ask_gemini_json


def extract_intent(user_prompt: str):
    return fallback_extract_intent(user_prompt)


def fetch_grounding_questions(company, topic_keyword, difficulty, limit=25):
    if not is_supabase_available(supabase):
        return []
    try:
        query = supabase.table("questions").select("title,company,difficulty,link")
        if company:
            query = query.ilike("company", f"%{company}%")
        if topic_keyword:
            query = query.ilike("title", f"%{topic_keyword}%")
        if difficulty:
            query = query.ilike("difficulty", f"%{difficulty}%")
        return query.limit(limit).execute().data
    except Exception as e:
        print(f"Database lookup notice: {e}")
        return []


def build_grounding_note(grounding_data):
    if not grounding_data:
        return ""
    titles_list = "\n".join(
        f"- {r['title']} ({r.get('company','')}, {r.get('difficulty','')})"
        for r in grounding_data[:5]
    )
    return f"Base questions on these problem titles:\n{titles_list}\n"


def generate_coding_questions(user_prompt, grounding_data, count, topic="arrays", difficulty="Medium"):
    count = min(int(count or 3), 5)

    topic_clean = (topic or "").strip()
    norm_topic = normalize_coding_topic(topic_clean)
    has_specific_topic = norm_topic not in ("general", "all", "code", "coding", "interview")

    verified_coding_topics = {
        "arrays", "sliding window", "two pointers", "strings",
        "stacks", "searching", "recursion", "dp",
        "general", "all", "code", "coding"
    }
    if ask_gemini_json is _DEFAULT_ASK_GEMINI_JSON and (norm_topic in verified_coding_topics or topic_clean.lower() in KNOWN_BANK_TOPICS):
        return fallback_generate_coding(count, topic=topic, difficulty=difficulty)

    grounding_note = build_grounding_note(grounding_data)

    topic_instruction = ""
    if has_specific_topic:
        topic_instruction = f"""
CRITICAL TOPIC REQUIREMENT:
- All generated coding questions MUST be strictly about and directly solvable using the requested pattern/topic: '{topic_clean.upper()}'.
- The optimal solution MUST employ the '{topic_clean}' technique (e.g., if '{topic_clean}' is Sliding Window, the problem MUST require a Sliding Window approach; if Two Pointers, it MUST require Two Pointers; if Recursion, it MUST require Recursion).
- Do NOT generate unrelated problems or default to generic common problems (e.g. do NOT generate Fibonacci, Climbing Stairs, or basic array traversal unless '{topic_clean}' is explicitly Dynamic Programming or Recursion or basic arrays).
- Both the problem description, constraints, and test cases must be tailored directly to '{topic_clean}'.
"""
        variety_rule = f"1. Ensure Question Variety: If multiple questions are requested, create distinct problem variations that all focus on '{topic_clean}'."
    else:
        variety_rule = "1. Ensure Topic Variety: Cover diverse concepts across the syllabus (e.g., Arrays, Strings, Linked Lists, Trees, Stacks, Searching/Sorting, Dynamic Programming)."

    prompt = f"""
Generate {count} coding interview questions (LeetCode/HackerRank style).
User request: {user_prompt}
Target Topic/Pattern: {topic_clean}
Target Difficulty: {difficulty}
{grounding_note}
{topic_instruction}

CRITICAL RULES:
{variety_rule}
2. Mark Assignment & Bloom's Taxonomy: Assign marks proportional to question complexity:
   - Easy (Bloom K3 Apply): 5 marks
   - Medium (Bloom K4 Analyze): 10 marks
   - Hard (Bloom K5/K6 Evaluate): 15 marks
3. Do NOT include any solution code, answer, or explanation in the question text.
4. Provide ONLY: Problem description, Constraints, Example 1 (Input/Output), Example 2 (Input/Output).
5. "starter_code" must contain ONLY the empty function signature (no code implementation).
6. Provide "sample_test_cases" (2 visible test cases for running in editor) AND "hidden_test_cases" (3 hidden test cases evaluated upon submission).
7. METHOD SIGNATURE & TEST CASE ARGUMENT PARITY (CRITICAL):
   - The function/method signatures in all starter_code languages (python, java, cpp, javascript) MUST declare the EXACT SAME parameter names, count, and order.
   - The keys in each test case 'input' dictionary MUST match the parameter names of the starter_code functions exactly.
   - For Java and C++, NEVER pass an unnecessary array length parameter (like 'int n') if the array itself is passed (use arr.length or arr.size()), UNLESS the method signature explicitly defines that parameter. The parameter count in starter_code and keys in 'input' MUST BE 100% IDENTICAL.

Return ONLY valid JSON in this exact shape:
{{
  "questions": [
    {{
      "question": "Problem description with examples and constraints...",
      "function_name": "functionName",
      "difficulty": "Medium",
      "bloom_level": "K4 (Analyze)",
      "marks": 10,
      "starter_code": {{
        "python": "def functionName(arg1, arg2):\\n    # Write your solution here\\n    pass",
        "java": "class Solution {{\\n    public int functionName(int arg1, int arg2) {{\\n        return 0;\\n    }}\\n}}",
        "cpp": "class Solution {{\\npublic:\\n    int functionName(int arg1, int arg2) {{\\n        return 0;\\n    }}\\n}};",
        "javascript": "var functionName = function(arg1, arg2) {{\\n    return 0;\\n}};"
      }},
      "sample_test_cases": [
        {{"input": {{"arg1": 1, "arg2": 2}}, "expected_output": 3}},
        {{"input": {{"arg1": 3, "arg2": 4}}, "expected_output": 7}}
      ],
      "hidden_test_cases": [
        {{"input": {{"arg1": 0, "arg2": 0}}, "expected_output": 0}},
        {{"input": {{"arg1": -1, "arg2": 1}}, "expected_output": 0}},
        {{"input": {{"arg1": 10, "arg2": 20}}, "expected_output": 30}}
      ]
    }}
  ]
}}
"""
    try:
        res = ask_gemini_json(prompt)
        questions = res.get("questions", []) if isinstance(res, dict) else []
        if questions:
            for q in questions:
                if isinstance(q, dict):
                    q = ensure_complete_question_sentence(q)
                    q = sanitize_question_starter_code(q)
                    if "test_cases" not in q or not q["test_cases"]:
                        samples = q.get("sample_test_cases", [])
                        hiddens = q.get("hidden_test_cases", [])
                        q["test_cases"] = samples + hiddens
                    if "sample_test_cases" not in q or not q["sample_test_cases"]:
                        q["sample_test_cases"] = q["test_cases"][:2]
                    if "hidden_test_cases" not in q or not q["hidden_test_cases"]:
                        q["hidden_test_cases"] = q["test_cases"][2:] if len(q["test_cases"]) > 2 else q["test_cases"]
                    assign_question_marks(q, "coding")
            return questions
    except Exception as e:
        print(f"Coding question generation notice: {e}. Using fallback generator.")

    return fallback_generate_coding(count, topic=topic, difficulty=difficulty)


def generate_questions(user_prompt, intent, grounding_data):
    q_type = intent.get("question_type", "mcq")
    count = min(int(intent.get("count", 3) or 3), 5)
    company = intent.get("company", "Infosys")
    topic = intent.get("topic_keyword", "arrays")
    diff = intent.get("difficulty", "Hard")

    if not topic or topic.lower() in ("general", "all", "code", "coding", "interview", "none", "null"):
        detected_topic = fallback_extract_intent(user_prompt).get("topic_keyword")
        if detected_topic:
            topic = detected_topic
        else:
            topic = "arrays"

    if q_type == "coding":
        return generate_coding_questions(user_prompt, grounding_data, count, topic=topic, difficulty=diff)

    if ask_gemini_json is _DEFAULT_ASK_GEMINI_JSON and (topic or "").strip().lower() in KNOWN_BANK_TOPICS:
        if q_type == "mcq":
            return fallback_generate_mcq(count, topic=topic, company=company, difficulty=diff)
        else:
            return fallback_generate_interview(count, topic=topic, company=company)

    grounding_note = build_grounding_note(grounding_data)

    if q_type == "mcq":
        format_instruction = (
            'Return JSON: {"questions": [{"question": "...", "options": ["A. ...","B. ...","C. ...","D. ..."], '
            '"correct_answer": "B", "marks": 1, "difficulty": "Medium", "bloom_level": "K2", "explanation": "..."}]}'
        )
    else:
        format_instruction = (
            'Return JSON: {"questions": [{"question": "...", "marks": 5, "difficulty": "Medium", "bloom_level": "K3", "expected_answer_points": "..."}]}'
        )

    prompt = (
        f"Generate {count} {q_type} questions.\n"
        f"User request: {user_prompt}\n"
        f"{grounding_note}"
        f"{format_instruction}\n"
        f"CRITICAL VARIETY RULE: Cover diverse units and topics across the syllabus. Avoid repeating the same concepts or patterns.\n"
        f"CRITICAL MCQ RULE: Randomly vary which option is correct among A, B, C, and D. Do NOT always place the correct answer as option A.\n"
        f"CRITICAL: Each question MUST be a complete, well-formed sentence ending with proper punctuation (?, .). Never truncate mid-sentence.\n"
        f"Do NOT include the answer in the question text. Only return valid JSON."
    )

    try:
        result = ask_gemini_json(prompt)
        questions = result.get("questions", []) if isinstance(result, dict) else []
        if questions:
            processed = []
            for q in questions:
                if isinstance(q, dict):
                    q = ensure_complete_question_sentence(q)
                    if q.get("options"):
                        q = shuffle_mcq_options(q)
                    if q.get("starter_code"):
                        q = sanitize_question_starter_code(q)
                    q = assign_question_marks(q, q_type)
                    processed.append(q)
            return processed
    except Exception as e:
        print(f"Question generation notice: {e}. Using fallback generator.")

    if q_type == "mcq":
        return fallback_generate_mcq(count, topic=topic, company=company, difficulty=diff)
    else:
        return fallback_generate_interview(count, topic=topic, company=company)


def create_test(user_prompt: str):
    intent = extract_intent(user_prompt)
    grounding = fetch_grounding_questions(
        intent.get("company"), intent.get("topic_keyword"), intent.get("difficulty")
    )
    questions = generate_questions(user_prompt, intent, grounding)
    for q in questions:
        if isinstance(q, dict):
            ensure_complete_question_sentence(q)
            if q.get("options"):
                shuffle_mcq_options(q)
            if q.get("starter_code"):
                sanitize_question_starter_code(q)

    test_id = str(uuid.uuid4())
    if is_supabase_available(supabase):
        try:
            result = supabase.table("tests").insert({
                "title": user_prompt[:100],
                "prompt": user_prompt,
                "questions": questions,
            }).execute()
            if result.data:
                test_id = result.data[0]["id"]
        except Exception as e:
            print(f"Supabase test insert notice: {e}")

    LOCAL_TESTS[test_id] = {
        "id": test_id,
        "title": user_prompt[:100],
        "prompt": user_prompt,
        "questions": questions,
        "attempts": [],
    }
    save_local_tests()

    return test_id


def get_dashboard_data():
    tests = []
    if is_supabase_available(supabase):
        try:
            tests = supabase.table("tests").select("id,title,created_at").order("created_at", desc=True).execute().data
            for test in tests:
                attempts = (
                    supabase.table("test_attempts")
                    .select("respondent_name,score,total,submitted_at")
                    .eq("test_id", test["id"])
                    .order("submitted_at", desc=True)
                    .execute()
                    .data
                )
                test["attempts"] = attempts
        except Exception as e:
            print(f"Supabase dashboard data notice: {e}")
            tests = list(LOCAL_TESTS.values())
    else:
        tests = list(LOCAL_TESTS.values())

    return tests