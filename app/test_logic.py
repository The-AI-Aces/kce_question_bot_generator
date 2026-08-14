import os
import json
import uuid
from pathlib import Path
from supabase import create_client
from dotenv import load_dotenv

from config import call_ollama_chat

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY"))
LOCAL_TESTS = {}


def ask_gemini_json(prompt: str):
    return call_ollama_chat(prompt, response_json=True)


def extract_intent(user_prompt: str):
    prompt = (
        "Extract test parameters from this request. "
        "Reply ONLY as JSON with keys: "
        "company (string or null), topic_keyword (string or null), "
        "question_type ('mcq' or 'interview' or 'open_ended' or 'coding'), "
        "count (integer, default 3), difficulty (string or null).\n\n"
        f"Request: {user_prompt}"
    )
    return ask_gemini_json(prompt)


def fetch_grounding_questions(company, topic_keyword, difficulty, limit=25):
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


def generate_coding_questions(user_prompt, grounding_data, count):
    grounding_note = build_grounding_note(grounding_data)
    count = min(int(count or 3), 5)

    prompt = f"""
Generate {count} coding interview questions (LeetCode/HackerRank style).
User request: {user_prompt}
{grounding_note}

CRITICAL RULES:
1. Do NOT include any solution code, answer, or explanation in the question text.
2. Provide ONLY: Problem description, Constraints, Example 1 (Input/Output), Example 2 (Input/Output).
3. "starter_code" must contain ONLY the empty function signature (no code implementation).
4. Provide 3 test cases in "test_cases" (these will be evaluated as hidden test cases to score the candidate).

Return ONLY valid JSON in this exact shape:
{{
  "questions": [
    {{
      "question": "Given an array of integers nums and an integer target, return indices of the two numbers such that they add up to target.\\n\\nExample 1:\\nInput: nums = [2,7,11,15], target = 9\\nOutput: [0,1]\\n\\nConstraints:\\n- 2 <= nums.length <= 10^4",
      "function_name": "twoSum",
      "difficulty": "Easy",
      "starter_code": {{
        "python": "def twoSum(nums, target):\\n    # Write your solution here\\n    pass",
        "java": "class Solution {{\\n    public int[] twoSum(int[] nums, int target) {{\\n        // Write your solution here\\n        return new int[]{{}};\\n    }}\\n}}",
        "cpp": "class Solution {{\\npublic:\\n    vector<int> twoSum(vector<int>& nums, int target) {{\\n        // Write your solution here\\n        return {{}};\\n    }}\\n}};",
        "javascript": "var twoSum = function(nums, target) {{\\n    // Write your solution here\\n    return [];\\n}};"
      }},
      "test_cases": [
        {{"input": {{"nums": [2,7,11,15], "target": 9}}, "expected_output": [0,1]}},
        {{"input": {{"nums": [3,2,4], "target": 6}}, "expected_output": [1,2]}},
        {{"input": {{"nums": [3,3], "target": 6}}, "expected_output": [0,1]}}
      ]
    }}
  ]
}}
"""
    return ask_gemini_json(prompt)["questions"]


def generate_questions(user_prompt, intent, grounding_data):
    q_type = intent.get("question_type", "mcq")
    count = min(int(intent.get("count", 3) or 3), 5)

    if q_type == "coding":
        return generate_coding_questions(user_prompt, grounding_data, count)

    grounding_note = build_grounding_note(grounding_data)

    if q_type == "mcq":
        format_instruction = (
            'Return JSON: {"questions": [{"question": "...", "options": ["A","B","C","D"], '
            '"correct_answer": "A", "explanation": "..."}]}'
        )
    else:
        format_instruction = (
            'Return JSON: {"questions": [{"question": "...", "expected_answer_points": "..."}]}'
        )

    prompt = (
        f"Generate {count} {q_type} questions.\n"
        f"User request: {user_prompt}\n"
        f"{grounding_note}"
        f"{format_instruction}\n"
        f"Do NOT include the answer in the question text. Only return valid JSON."
    )

    result = ask_gemini_json(prompt)
    return result["questions"]


def create_test(user_prompt: str):
    intent = extract_intent(user_prompt)
    grounding = fetch_grounding_questions(
        intent.get("company"), intent.get("topic_keyword"), intent.get("difficulty")
    )
    questions = generate_questions(user_prompt, intent, grounding)

    test_id = str(uuid.uuid4())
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
    }

    return test_id


def get_dashboard_data():
    tests = []
    try:
        tests = supabase.table("tests").select("id,title,created_at").order("created_at", desc=True).execute().data
        for test in tests:
            attempts = (
                supabase.table("test_attempts")
                .select("respondent_name,score,total,submitted_at,violation_reason")
                .eq("test_id", test["id"])
                .order("submitted_at", desc=True)
                .execute()
                .data
            )
            test["attempts"] = attempts
    except Exception as e:
        print(f"Supabase dashboard data notice: {e}")
        tests = list(LOCAL_TESTS.values())

    return tests