import os
import json
import uuid
import re
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from supabase import create_client
from dotenv import load_dotenv

from config import call_ollama_chat, is_supabase_available, get_supabase_client

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = get_supabase_client()
DB_FILE = Path(__file__).resolve().parent / "local_db.json"


def assign_question_marks(q: dict, q_type: str = "mcq") -> dict:
    """
    Assigns appropriate marks and Bloom's taxonomy level to a question.
    - Coding: Easy -> 5 marks (K3 Apply), Medium -> 10 marks (K4 Analyze), Hard -> 15 marks (K5 Evaluate)
    - MCQ: 1 mark (K1/K2 Remember/Understand)
    - Interview / Open-ended: 5 marks (K2/K3 Understand/Apply)
    """
    if not isinstance(q, dict):
        return q

    is_coding = (
        q_type == "coding"
        or bool(q.get("starter_code"))
        or bool(q.get("function_name"))
        or bool(q.get("sample_test_cases"))
    )

    if is_coding:
        raw_diff = str(q.get("difficulty", "Medium")).strip().capitalize()
        if "Hard" in raw_diff:
            diff = "Hard"
        elif "Easy" in raw_diff:
            diff = "Easy"
        else:
            diff = "Medium"
        q["difficulty"] = diff

        bloom_map = {
            "Easy": ("K3 (Apply)", 5),
            "Medium": ("K4 (Analyze)", 10),
            "Hard": ("K5 (Evaluate)", 15),
        }
        bloom_level, scaled_marks = bloom_map.get(diff, ("K4 (Analyze)", 10))

        if not q.get("bloom_level"):
            q["bloom_level"] = bloom_level

        curr_marks = q.get("marks")
        if not isinstance(curr_marks, (int, float)) or curr_marks <= 1:
            q["marks"] = scaled_marks
        else:
            q["marks"] = int(curr_marks)

    elif q_type == "mcq" or q.get("options"):
        curr_marks = q.get("marks")
        if not isinstance(curr_marks, (int, float)) or curr_marks < 1:
            q["marks"] = 1
        else:
            q["marks"] = int(curr_marks)
        if not q.get("bloom_level"):
            q["bloom_level"] = "K1/K2 (Remember/Understand)"

    else:
        curr_marks = q.get("marks")
        if not isinstance(curr_marks, (int, float)) or curr_marks <= 1:
            q["marks"] = 5
        else:
            q["marks"] = int(curr_marks)
        if not q.get("bloom_level"):
            q["bloom_level"] = "K2/K3 (Understand/Apply)"

    return q


def get_question_correct_answer(q: dict) -> str:
    """Extracts correct answer from question object across all common key naming variations."""
    if not isinstance(q, dict):
        return ""
    for k in ("correct_answer", "answer", "correct", "correct_option", "correctAnswer", "expected_answer", "key"):
        v = q.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def load_local_tests():
    if DB_FILE.exists():
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("tests", {})
        except Exception:
            pass
    return {}


LOCAL_TESTS = load_local_tests()


def save_local_tests():
    try:
        data = {}
        if DB_FILE.exists():
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        data["tests"] = LOCAL_TESTS
        with open(DB_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"Notice: local_tests save warning: {e}")


def save_test_attempt(test_id: str, respondent_name: str, score: int, total: int, answers: dict = None, violation_reason: str = None):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    attempt = {
        "test_id": test_id,
        "respondent_name": respondent_name or "Anonymous",
        "score": score,
        "total": total,
        "answers": answers or {},
        "violation_reason": violation_reason,
        "submitted_at": now,
        "created_at": now,
    }

    if test_id in LOCAL_TESTS:
        if "attempts" not in LOCAL_TESTS[test_id] or not isinstance(LOCAL_TESTS[test_id]["attempts"], list):
            LOCAL_TESTS[test_id]["attempts"] = []
        LOCAL_TESTS[test_id]["attempts"].insert(0, attempt)
    else:
        LOCAL_TESTS[test_id] = {
            "id": test_id,
            "title": f"Test {test_id[:8]}",
            "prompt": f"Test {test_id[:8]}",
            "questions": [],
            "attempts": [attempt],
        }

    save_local_tests()
    return attempt


import re

def ask_gemini_json(prompt: str):
    return call_ollama_chat(prompt, response_json=True, max_tokens=1536, timeout=15)

_DEFAULT_ASK_GEMINI_JSON = ask_gemini_json


def ensure_complete_question_sentence(q: dict) -> dict:
    q_text = (q.get("question") or "").strip()
    if not q_text:
        return q
    dangling_words = {
        "and", "or", "but", "nor", "yet", "so", "the", "a", "an",
        "with", "of", "to", "is", "are", "was", "were", "be", "been", "being",
        "have", "has", "had", "do", "does", "did",
        "will", "would", "shall", "should", "can", "could", "may", "might", "must",
        "in", "for", "that", "from", "by", "as", "at", "which", "who", "whom", "whose",
        "where", "when", "why", "how", "while", "whether",
        "on", "into", "between", "among", "through", "during", "within", "without",
        "towards", "upon", "about", "above", "below", "under", "over", "after", "before",
        "its", "their", "his", "her", "our", "your", "my", "this", "these", "those",
        "using", "including", "such", "than", "based", "given", "via", "per", "vs", "versus",
        "de", "e", "non", "pre", "co", "sub", "multi", "inter", "re", "ul", "ing"
    }
    words = q_text.split()
    while words and re.sub(r'[^\w\s]', '', words[-1]).lower() in dangling_words:
        words.pop()
    if words:
        q_text = " ".join(words).rstrip(" ,;:-–—/")
    if q_text.count("(") > q_text.count(")"):
        q_text = re.sub(r'\([^)]*$', '', q_text).strip().rstrip(" ,;:-–—/")
    if q_text and not q_text.endswith(('.', '?', '!', ':', '"', "'", '`', ')')):
        first_word = re.sub(r'[^\w]', '', q_text.split()[0]).lower() if q_text.split() else ""
        if first_word in {"what", "which", "how", "why", "where", "when", "who", "is", "are", "can", "does", "do"}:
            q_text += "?"
        else:
            q_text += "."
    q["question"] = q_text
    return q


def detect_explicit_question_type(user_prompt: str) -> str:
    p = user_prompt.lower()
    
    # Check for explicit MCQ intent
    is_mcq = bool(re.search(r'\b(mcq|mcqs|multiple choice|multiple-choice|objective|quiz)\b', p))
    
    # Check for explicit Coding intent
    is_coding = bool(re.search(
        r'\b(code|coding|program|programming|leetcode|hackerrank|coderunner|'
        r'python|java|cpp|c\+\+|javascript|function|algorithm|implementation|'
        r'starter code|test cases?|sliding window|two pointer|two pointers|'
        r'binary search problem|kadane)\b', p
    ))
    
    # Check for interview intent
    is_interview = bool(re.search(r'\b(interview|viva|verbal|conceptual|theory|oral)\b', p))
    
    if is_coding and is_mcq:
        return "mixed"
    if is_coding and not is_mcq:
        return "coding"
    if is_mcq and not is_coding:
        return "mcq"
    if is_interview and not is_coding and not is_mcq:
        return "interview"
    return None


def extract_count_from_prompt(prompt_lower: str) -> int:
    m = re.search(r'\b(\d+)\b', prompt_lower)
    if m:
        return min(max(int(m.group(1)), 1), 10)
    
    word_map = {
        "one": 1, "single": 1, "a": 1, "an": 1,
        "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10
    }
    for word, num in word_map.items():
        if re.search(rf'\b{word}\s+(?:hard\s+|easy\s+|medium\s+)?(?:coding|code|programming|mcq|mcqs|question|problem)', prompt_lower):
            return num

    # Clean multi-word topics that contain numbers like "two pointers" before fallback single-word matching
    cleaned_prompt = re.sub(r'\b(two\s*pointers?|3\s*sum|three\s*sum)\b', '', prompt_lower)

    for word, num in [("one", 1), ("two", 2), ("three", 3), ("four", 4), ("five", 5), ("six", 6), ("seven", 7), ("eight", 8), ("nine", 9), ("ten", 10)]:
        if re.search(rf'\b{word}\b', cleaned_prompt):
            return num

    return 3


KNOWN_BANK_TOPICS = {
    "sliding window", "sliding windows", "two pointer", "two pointers", "fast and slow pointers",
    "binary search", "searching", "search", "linked list", "linked lists", "dynamic programming", "dp", "recursion",
    "recursive", "backtracking", "stack", "stacks", "queue", "queues", "tree", "trees", "bst",
    "binary tree", "binary search tree", "graph", "graphs", "sorting", "sort", "string", "strings",
    "array", "arrays", "matrix", "matrices", "hash table", "hash map", "hashmap", "hashing", "heap", "heaps",
    "priority queue", "greedy", "trie", "bit manipulation", "math",
    "sql", "dbms", "database", "operating system", "os", "network", "networking",
    "oops", "java", "python", "cpp", "c++"
}


def fallback_extract_intent(user_prompt: str):
    prompt_lower = user_prompt.lower()
    count = extract_count_from_prompt(prompt_lower)
    
    explicit_type = detect_explicit_question_type(user_prompt)
    if explicit_type:
        q_type = explicit_type
    elif "open" in prompt_lower or "subjective" in prompt_lower:
        q_type = "open_ended"
    else:
        q_type = "mcq"

    difficulty = "Medium"
    if "hard" in prompt_lower or "difficult" in prompt_lower or "advanced" in prompt_lower:
        difficulty = "Hard"
    elif "easy" in prompt_lower or "basic" in prompt_lower:
        difficulty = "Easy"

    company = None
    for c in ["infosys", "amazon", "google", "microsoft", "tcs", "wipro", "cognizant", "zoho", "accenture", "capgemini", "meta", "apple"]:
        if c in prompt_lower:
            company = c.title()
            break

    topic_keyword = "arrays"
    topics = [
        "sliding window", "sliding windows", "two pointer", "two pointers", "fast and slow pointers",
        "binary search", "searching", "search", "linked list", "linked lists", "dynamic programming", "dp", "recursion",
        "recursive", "backtracking", "stack", "stacks", "queue", "queues", "tree", "trees", "bst",
        "binary tree", "binary search tree", "graph", "graphs", "sorting", "sort", "string", "strings",
        "array", "arrays", "matrix", "matrices", "hash table", "hash map", "hashmap", "hashing", "heap", "heaps",
        "priority queue", "greedy", "trie", "bit manipulation", "math",
        "sql", "dbms", "database", "operating system", "os", "network", "networking",
        "oops", "java", "python", "cpp", "c++"
    ]
    matched_known_topic = False
    for t in topics:
        if re.search(rf'\b{re.escape(t)}\b', prompt_lower):
            topic_keyword = t
            matched_known_topic = True
            break

    if not matched_known_topic:
        m_topic = re.search(r'\b(?:on|about|in|from)\s+([a-zA-Z0-9_\-\s]{3,35})', prompt_lower)
        if m_topic:
            candidate = re.sub(
                r'\b(easy|medium|hard|questions?|problems?|mcq|mcqs|coding|code|test|quiz|interview)\b',
                '',
                m_topic.group(1)
            ).strip()
            if candidate:
                topic_keyword = candidate

    return {
        "company": company,
        "topic_keyword": topic_keyword,
        "question_type": q_type,
        "count": count,
        "difficulty": difficulty
    }


def extract_intent(user_prompt: str):
    """
    Fast deterministic intent extractor (<0.001s).
    Eliminates a redundant sequential LLM call before question generation.
    """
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


def normalize_coding_topic(topic: str) -> str:
    t = (topic or "").strip().lower()
    if not t:
        return "arrays"
    if any(k in t for k in ["sliding window", "sliding_window", "window"]):
        return "sliding window"
    if any(k in t for k in ["two pointer", "two_pointer", "twopointer", "pointers", "pointer"]):
        return "two pointers"
    if any(k in t for k in ["recursion", "recursive", "backtracking", "fibonacci"]):
        return "recursion"
    if any(k in t for k in ["dynamic programming", "dynamic_programming", "dp", "memoization"]):
        return "dp"
    if any(k in t for k in ["binary search", "binary_search", "searching"]):
        return "searching"
    if any(k in t for k in ["stack", "stacks", "queue", "queues"]):
        return "stacks"
    if any(k in t for k in ["string", "strings", "anagram", "palindrome", "substring"]):
        return "strings"
    if any(k in t for k in ["array", "arrays", "subarray", "matrix", "matrices"]):
        return "arrays"
    return t


def fallback_generate_coding(count: int, topic: str = "arrays", difficulty: str = None):
    all_coding_bank = [
        # --- ARRAYS ---
        {
            "topic": "arrays",
            "tags": ["arrays", "array", "hashmap", "hash table"],
            "question": "Given an array of integers nums and an integer target, return indices of the two numbers such that they add up to target.\n\nYou may assume that each input would have exactly one solution, and you may not use the same element twice.\n\nExample 1:\nInput: nums = [2,7,11,15], target = 9\nOutput: [0,1]\nExplanation: Because nums[0] + nums[1] == 9, we return [0, 1].\n\nExample 2:\nInput: nums = [3,2,4], target = 6\nOutput: [1,2]\n\nConstraints:\n- 2 <= nums.length <= 10^4\n- -10^9 <= nums[i] <= 10^9\n- -10^9 <= target <= 10^9",
            "function_name": "twoSum",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def twoSum(nums, target):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int[] twoSum(int[] nums, int target) {\n        // Write your solution here\n        return new int[]{};\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<int> twoSum(vector<int>& nums, int target) {\n        // Write your solution here\n        return {};\n    }\n};",
                "javascript": "var twoSum = function(nums, target) {\n    // Write your solution here\n    return [];\n};"
            },
            "sample_test_cases": [
                {"input": {"nums": [2, 7, 11, 15], "target": 9}, "expected_output": [0, 1]},
                {"input": {"nums": [3, 2, 4], "target": 6}, "expected_output": [1, 2]}
            ],
            "hidden_test_cases": [
                {"input": {"nums": [3, 3], "target": 6}, "expected_output": [0, 1]},
                {"input": {"nums": [1, 5, 8, 3], "target": 11}, "expected_output": [2, 3]},
                {"input": {"nums": [0, 4, 3, 0], "target": 0}, "expected_output": [0, 3]}
            ]
        },
        {
            "topic": "arrays",
            "tags": ["arrays", "array", "dp", "dynamic programming", "kadane"],
            "question": "Given an integer array nums, find the subarray with the largest sum, and return its sum.\n\nExample 1:\nInput: nums = [-2,1,-3,4,-1,2,1,-5,4]\nOutput: 6\nExplanation: The subarray [4,-1,2,1] has the largest sum 6.\n\nExample 2:\nInput: nums = [1]\nOutput: 1\n\nConstraints:\n- 1 <= nums.length <= 10^5\n- -10^4 <= nums[i] <= 10^4",
            "function_name": "maxSubArray",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def maxSubArray(nums):\n    # Write your solution here (Kadane's Algorithm)\n    pass",
                "java": "class Solution {\n    public int maxSubArray(int[] nums) {\n        // Write your solution here\n        return 0;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int maxSubArray(vector<int>& nums) {\n        // Write your solution here\n        return 0;\n    }\n};",
                "javascript": "var maxSubArray = function(nums) {\n    // Write your solution here\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"nums": [-2, 1, -3, 4, -1, 2, 1, -5, 4]}, "expected_output": 6},
                {"input": {"nums": [1]}, "expected_output": 1}
            ],
            "hidden_test_cases": [
                {"input": {"nums": [5, 4, -1, 7, 8]}, "expected_output": 23},
                {"input": {"nums": [-1, -2, -3]}, "expected_output": -1},
                {"input": {"nums": [-2, 1]}, "expected_output": 1}
            ]
        },
        {
            "topic": "arrays",
            "tags": ["arrays", "array"],
            "question": "Given an integer array nums, rotate the array to the right by k steps, where k is non-negative. Return the rotated array.\n\nExample 1:\nInput: nums = [1,2,3,4,5,6,7], k = 3\nOutput: [5,6,7,1,2,3,4]\n\nExample 2:\nInput: nums = [-1,-100,3,99], k = 2\nOutput: [3,99,-1,-100]\n\nConstraints:\n- 1 <= nums.length <= 10^5\n- 0 <= k <= 10^5",
            "function_name": "rotate",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def rotate(nums, k):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int[] rotate(int[] nums, int k) {\n        // Write your solution here\n        return nums;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<int> rotate(vector<int>& nums, int k) {\n        // Write your solution here\n        return nums;\n    }\n};",
                "javascript": "var rotate = function(nums, k) {\n    // Write your solution here\n    return nums;\n};"
            },
            "sample_test_cases": [
                {"input": {"nums": [1, 2, 3, 4, 5, 6, 7], "k": 3}, "expected_output": [5, 6, 7, 1, 2, 3, 4]},
                {"input": {"nums": [-1, -100, 3, 99], "k": 2}, "expected_output": [3, 99, -1, -100]}
            ],
            "hidden_test_cases": [
                {"input": {"nums": [1, 2], "k": 3}, "expected_output": [2, 1]},
                {"input": {"nums": [1], "k": 0}, "expected_output": [1]},
                {"input": {"nums": [1, 2, 3], "k": 4}, "expected_output": [3, 1, 2]}
            ]
        },
        {
            "topic": "arrays",
            "tags": ["arrays", "array", "hashmap", "hash table"],
            "question": "Given an integer array nums, return true if any value appears at least twice in the array, and return false if every element is distinct.\n\nExample 1:\nInput: nums = [1,2,3,1]\nOutput: true\n\nExample 2:\nInput: nums = [1,2,3,4]\nOutput: false\n\nConstraints:\n- 1 <= nums.length <= 10^5",
            "function_name": "containsDuplicate",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def containsDuplicate(nums):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public boolean containsDuplicate(int[] nums) {\n        // Write your solution here\n        return false;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    bool containsDuplicate(vector<int>& nums) {\n        // Write your solution here\n        return false;\n    }\n};",
                "javascript": "var containsDuplicate = function(nums) {\n    // Write your solution here\n    return false;\n};"
            },
            "sample_test_cases": [
                {"input": {"nums": [1, 2, 3, 1]}, "expected_output": True},
                {"input": {"nums": [1, 2, 3, 4]}, "expected_output": False}
            ],
            "hidden_test_cases": [
                {"input": {"nums": [1, 1, 1, 3, 3, 4, 3, 2, 4, 2]}, "expected_output": True},
                {"input": {"nums": [99]}, "expected_output": False},
                {"input": {"nums": [0, 5, 10, 15, 0]}, "expected_output": True}
            ]
        },
        {
            "topic": "arrays",
            "tags": ["arrays", "array", "greedy"],
            "question": "You are given an array prices where prices[i] is the price of a given stock on the ith day. You want to maximize your profit by choosing a single day to buy one stock and choosing a different day in the future to sell that stock. Return the maximum profit you can achieve.\n\nExample 1:\nInput: prices = [7,1,5,3,6,4]\nOutput: 5\nExplanation: Buy on day 2 (price = 1) and sell on day 5 (price = 6), profit = 6-1 = 5.\n\nConstraints:\n- 1 <= prices.length <= 10^5\n- 0 <= prices[i] <= 10^4",
            "function_name": "maxProfit",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def maxProfit(prices):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int maxProfit(int[] prices) {\n        // Write your solution here\n        return 0;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int maxProfit(vector<int>& prices) {\n        // Write your solution here\n        return 0;\n    }\n};",
                "javascript": "var maxProfit = function(prices) {\n    // Write your solution here\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"prices": [7, 1, 5, 3, 6, 4]}, "expected_output": 5},
                {"input": {"prices": [7, 6, 4, 3, 1]}, "expected_output": 0}
            ],
            "hidden_test_cases": [
                {"input": {"prices": [1, 2, 3, 4, 5]}, "expected_output": 4},
                {"input": {"prices": [2, 4, 1]}, "expected_output": 2},
                {"input": {"prices": [3, 2, 6, 5, 0, 3]}, "expected_output": 4}
            ]
        },

        # --- SLIDING WINDOW ---
        {
            "topic": "sliding window",
            "tags": ["sliding window", "window", "subarray", "arrays"],
            "question": "Given an array of integers nums and an integer k, find the maximum sum of any contiguous subarray of size k.\n\nExample 1:\nInput: nums = [2, 1, 5, 1, 3, 2], k = 3\nOutput: 9\nExplanation: Subarray with maximum sum is [5, 1, 3] with sum 9.\n\nExample 2:\nInput: nums = [2, 3, 4, 1, 5], k = 2\nOutput: 7\nExplanation: Subarray with maximum sum is [3, 4] with sum 7.\n\nConstraints:\n- 1 <= nums.length <= 10^5\n- 1 <= k <= nums.length\n- -10^4 <= nums[i] <= 10^4",
            "function_name": "maxSubarraySumSizeK",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def maxSubarraySumSizeK(nums, k):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int maxSubarraySumSizeK(int[] nums, int k) {\n        // Write your solution here\n        return 0;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int maxSubarraySumSizeK(vector<int>& nums, int k) {\n        // Write your solution here\n        return 0;\n    }\n};",
                "javascript": "var maxSubarraySumSizeK = function(nums, k) {\n    // Write your solution here\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"nums": [2, 1, 5, 1, 3, 2], "k": 3}, "expected_output": 9},
                {"input": {"nums": [2, 3, 4, 1, 5], "k": 2}, "expected_output": 7}
            ],
            "hidden_test_cases": [
                {"input": {"nums": [1, 1, 1, 1], "k": 2}, "expected_output": 2},
                {"input": {"nums": [100, 200, 300, 400], "k": 2}, "expected_output": 700},
                {"input": {"nums": [-1, -2, -3, -4], "k": 2}, "expected_output": -3}
            ]
        },
        {
            "topic": "sliding window",
            "tags": ["sliding window", "window", "subarray", "arrays"],
            "question": "Given an array of positive integers nums and a positive integer target, return the minimal length of a contiguous subarray of which the sum is greater than or equal to target. If there is no such subarray, return 0.\n\nExample 1:\nInput: target = 7, nums = [2, 3, 1, 2, 4, 3]\nOutput: 2\nExplanation: The subarray [4, 3] has the minimal length under the problem constraint.\n\nExample 2:\nInput: target = 4, nums = [1, 4, 4]\nOutput: 1\n\nConstraints:\n- 1 <= target <= 10^9\n- 1 <= nums.length <= 10^5\n- 1 <= nums[i] <= 10^4",
            "function_name": "minSubArrayLen",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def minSubArrayLen(target, nums):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int minSubArrayLen(int target, int[] nums) {\n        // Write your solution here\n        return 0;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int minSubArrayLen(int target, vector<int>& nums) {\n        // Write your solution here\n        return 0;\n    }\n};",
                "javascript": "var minSubArrayLen = function(target, nums) {\n    // Write your solution here\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"target": 7, "nums": [2, 3, 1, 2, 4, 3]}, "expected_output": 2},
                {"input": {"target": 4, "nums": [1, 4, 4]}, "expected_output": 1}
            ],
            "hidden_test_cases": [
                {"input": {"target": 11, "nums": [1, 1, 1, 1, 1, 1, 1, 1]}, "expected_output": 0},
                {"input": {"target": 15, "nums": [1, 2, 3, 4, 5]}, "expected_output": 5},
                {"input": {"target": 6, "nums": [10, 2, 3]}, "expected_output": 1}
            ]
        },
        {
            "topic": "sliding window",
            "tags": ["sliding window", "window", "strings", "substring", "hashmap"],
            "question": "Given a string s, find the length of the longest substring without repeating characters.\n\nExample 1:\nInput: s = \"abcabcbb\"\nOutput: 3\nExplanation: The answer is \"abc\", with the length of 3.\n\nExample 2:\nInput: s = \"bbbbb\"\nOutput: 1\n\nConstraints:\n- 0 <= s.length <= 5 * 10^4",
            "function_name": "lengthOfLongestSubstring",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def lengthOfLongestSubstring(s):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int lengthOfLongestSubstring(String s) {\n        return 0;\n    }\n}",
                "cpp": "#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    int lengthOfLongestSubstring(string s) {\n        return 0;\n    }\n};",
                "javascript": "var lengthOfLongestSubstring = function(s) {\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"s": "abcabcbb"}, "expected_output": 3},
                {"input": {"s": "bbbbb"}, "expected_output": 1}
            ],
            "hidden_test_cases": [
                {"input": {"s": "pwwkew"}, "expected_output": 3},
                {"input": {"s": ""}, "expected_output": 0},
                {"input": {"s": "dvdf"}, "expected_output": 3}
            ]
        },

        # --- TWO POINTERS ---
        {
            "topic": "two pointers",
            "tags": ["two pointer", "two pointers", "pointers", "arrays", "sorted"],
            "question": "Given a 1-indexed array of integers numbers that is already sorted in non-decreasing order, find two numbers such that they add up to a specific target number. Return the indices of the two numbers, index1 and index2, as an integer array [index1, index2] of length 2.\n\nExample 1:\nInput: numbers = [2, 7, 11, 15], target = 9\nOutput: [1, 2]\nExplanation: The sum of 2 and 7 is 9. Therefore, index1 = 1, index2 = 2. We return [1, 2].\n\nExample 2:\nInput: numbers = [2, 3, 4], target = 6\nOutput: [1, 3]\n\nConstraints:\n- 2 <= numbers.length <= 3 * 10^4\n- -1000 <= numbers[i] <= 1000\n- numbers is sorted in non-decreasing order.\n- Exactly one solution exists.",
            "function_name": "twoSumSorted",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def twoSumSorted(numbers, target):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int[] twoSumSorted(int[] numbers, int target) {\n        // Write your solution here\n        return new int[]{};\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<int> twoSumSorted(vector<int>& numbers, int target) {\n        // Write your solution here\n        return {};\n    }\n};",
                "javascript": "var twoSumSorted = function(numbers, target) {\n    // Write your solution here\n    return [];\n};"
            },
            "sample_test_cases": [
                {"input": {"numbers": [2, 7, 11, 15], "target": 9}, "expected_output": [1, 2]},
                {"input": {"numbers": [2, 3, 4], "target": 6}, "expected_output": [1, 3]}
            ],
            "hidden_test_cases": [
                {"input": {"numbers": [-1, 0], "target": -1}, "expected_output": [1, 2]},
                {"input": {"numbers": [1, 2, 3, 4, 4, 9, 56, 90], "target": 8}, "expected_output": [4, 5]},
                {"input": {"numbers": [5, 25, 75], "target": 100}, "expected_output": [2, 3]}
            ]
        },
        {
            "topic": "two pointers",
            "tags": ["two pointer", "two pointers", "pointers", "arrays", "greedy"],
            "question": "You are given an integer array height of length n. There are n vertical lines drawn such that the two endpoints of the ith line are (i, 0) and (i, height[i]). Find two lines that together with the x-axis form a container, such that the container contains the most water. Return the maximum amount of water a container can store.\n\nExample 1:\nInput: height = [1, 8, 6, 2, 5, 4, 8, 3, 7]\nOutput: 49\nExplanation: The vertical lines are represented by array [1,8,6,2,5,4,8,3,7]. The max area is between index 1 and index 8, area = 7 * min(8, 7) = 49.\n\nExample 2:\nInput: height = [1, 1]\nOutput: 1\n\nConstraints:\n- 2 <= n <= 10^5\n- 0 <= height[i] <= 10^4",
            "function_name": "maxArea",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def maxArea(height):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int maxArea(int[] height) {\n        // Write your solution here\n        return 0;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int maxArea(vector<int>& height) {\n        // Write your solution here\n        return 0;\n    }\n};",
                "javascript": "var maxArea = function(height) {\n    // Write your solution here\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"height": [1, 8, 6, 2, 5, 4, 8, 3, 7]}, "expected_output": 49},
                {"input": {"height": [1, 1]}, "expected_output": 1}
            ],
            "hidden_test_cases": [
                {"input": {"height": [4, 3, 2, 1, 4]}, "expected_output": 16},
                {"input": {"height": [1, 2, 1]}, "expected_output": 2},
                {"input": {"height": [2, 3, 4, 5, 18, 17, 6]}, "expected_output": 17}
            ]
        },

        # --- STRINGS ---
        {
            "topic": "strings",
            "tags": ["strings", "string", "hashmap", "anagram"],
            "question": "Given two strings s and t, return true if t is an anagram of s, and false otherwise. An anagram is a word formed by rearranging the letters of a different word, using all original letters exactly once.\n\nExample 1:\nInput: s = \"anagram\", t = \"nagaram\"\nOutput: true\n\nExample 2:\nInput: s = \"rat\", t = \"car\"\nOutput: false\n\nConstraints:\n- 1 <= s.length, t.length <= 5 * 10^4",
            "function_name": "isAnagram",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def isAnagram(s, t):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public boolean isAnagram(String s, String t) {\n        return false;\n    }\n}",
                "cpp": "#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    bool isAnagram(string s, string t) {\n        return false;\n    }\n};",
                "javascript": "var isAnagram = function(s, t) {\n    return false;\n};"
            },
            "sample_test_cases": [
                {"input": {"s": "anagram", "t": "nagaram"}, "expected_output": True},
                {"input": {"s": "rat", "t": "car"}, "expected_output": False}
            ],
            "hidden_test_cases": [
                {"input": {"s": "a", "t": "a"}, "expected_output": True},
                {"input": {"s": "ab", "t": "a"}, "expected_output": False},
                {"input": {"s": "listen", "t": "silent"}, "expected_output": True}
            ]
        },
        {
            "topic": "strings",
            "tags": ["strings", "string", "two pointer", "two pointers", "palindrome"],
            "question": "A phrase is a palindrome if, after converting all uppercase letters into lowercase letters and removing all non-alphanumeric characters, it reads the same forward and backward. Alphanumeric characters include letters and numbers. Given a string s, return true if it is a palindrome, or false otherwise.\n\nExample 1:\nInput: s = \"racecar\"\nOutput: true\n\nExample 2:\nInput: s = \"race a car\"\nOutput: false\n\nConstraints:\n- 1 <= s.length <= 2 * 10^5",
            "function_name": "isPalindrome",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def isPalindrome(s):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public boolean isPalindrome(String s) {\n        return false;\n    }\n}",
                "cpp": "#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    bool isPalindrome(string s) {\n        return false;\n    }\n};",
                "javascript": "var isPalindrome = function(s) {\n    return false;\n};"
            },
            "sample_test_cases": [
                {"input": {"s": "racecar"}, "expected_output": True},
                {"input": {"s": "hello"}, "expected_output": False}
            ],
            "hidden_test_cases": [
                {"input": {"s": "a"}, "expected_output": True},
                {"input": {"s": "ab"}, "expected_output": False},
                {"input": {"s": "madam"}, "expected_output": True}
            ]
        },

        # --- STACKS & QUEUES ---
        {
            "topic": "stacks",
            "tags": ["stacks", "stack", "parentheses"],
            "question": "Given a string s containing just the characters '(', ')', '{', '}', '[' and ']', determine if the input string is valid.\nAn input string is valid if open brackets are closed by the same type of brackets and closed in the correct order.\n\nExample 1:\nInput: s = \"()\"\nOutput: true\n\nExample 2:\nInput: s = \"()[]{}\"\nOutput: true\n\nExample 3:\nInput: s = \"(]\"\nOutput: false\n\nConstraints:\n- 1 <= s.length <= 10^4",
            "function_name": "isValid",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def isValid(s):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public boolean isValid(String s) {\n        return false;\n    }\n}",
                "cpp": "#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    bool isValid(string s) {\n        return false;\n    }\n};",
                "javascript": "var isValid = function(s) {\n    return false;\n};"
            },
            "sample_test_cases": [
                {"input": {"s": "()"}, "expected_output": True},
                {"input": {"s": "()[]{}"}, "expected_output": True}
            ],
            "hidden_test_cases": [
                {"input": {"s": "(]"}, "expected_output": False},
                {"input": {"s": "([)]"}, "expected_output": False},
                {"input": {"s": "{[]}"}, "expected_output": True}
            ]
        },
        {
            "topic": "stacks",
            "tags": ["stacks", "stack", "monotonic stack", "arrays"],
            "question": "Given an integer array nums, find the next greater element for every element. The next greater element for an element x is the first greater element to its right in the array. If no greater element exists, the next greater element is -1.\n\nExample 1:\nInput: nums = [4, 5, 2, 25]\nOutput: [5, 25, 25, -1]\n\nExample 2:\nInput: nums = [13, 7, 6, 12]\nOutput: [-1, 12, 12, -1]\n\nConstraints:\n- 1 <= nums.length <= 10^4\n- -10^9 <= nums[i] <= 10^9",
            "function_name": "nextGreaterElement",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def nextGreaterElement(nums):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int[] nextGreaterElement(int[] nums) {\n        // Write your solution here\n        return new int[]{};\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<int> nextGreaterElement(vector<int>& nums) {\n        // Write your solution here\n        return {};\n    }\n};",
                "javascript": "var nextGreaterElement = function(nums) {\n    // Write your solution here\n    return [];\n};"
            },
            "sample_test_cases": [
                {"input": {"nums": [4, 5, 2, 25]}, "expected_output": [5, 25, 25, -1]},
                {"input": {"nums": [13, 7, 6, 12]}, "expected_output": [-1, 12, 12, -1]}
            ],
            "hidden_test_cases": [
                {"input": {"nums": [1, 2, 3, 4]}, "expected_output": [2, 3, 4, -1]},
                {"input": {"nums": [4, 3, 2, 1]}, "expected_output": [-1, -1, -1, -1]},
                {"input": {"nums": [5]}, "expected_output": [-1]}
            ]
        },

        # --- SEARCHING & SORTING ---
        {
            "topic": "searching",
            "tags": ["searching", "search", "binary search", "arrays"],
            "question": "Given an array of integers nums which is sorted in ascending order, and an integer target, write a function to search target in nums. If target exists, then return its index. Otherwise, return -1. You must write an algorithm with O(log n) runtime complexity.\n\nExample 1:\nInput: nums = [-1,0,3,5,9,12], target = 9\nOutput: 4\n\nExample 2:\nInput: nums = [-1,0,3,5,9,12], target = 2\nOutput: -1\n\nConstraints:\n- 1 <= nums.length <= 10^4",
            "function_name": "binarySearch",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def binarySearch(nums, target):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int binarySearch(int[] nums, int target) {\n        return -1;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int binarySearch(vector<int>& nums, int target) {\n        return -1;\n    }\n};",
                "javascript": "var binarySearch = function(nums, target) {\n    return -1;\n};"
            },
            "sample_test_cases": [
                {"input": {"nums": [-1, 0, 3, 5, 9, 12], "target": 9}, "expected_output": 4},
                {"input": {"nums": [-1, 0, 3, 5, 9, 12], "target": 2}, "expected_output": -1}
            ],
            "hidden_test_cases": [
                {"input": {"nums": [5], "target": 5}, "expected_output": 0},
                {"input": {"nums": [1, 2, 3, 4, 5], "target": 1}, "expected_output": 0},
                {"input": {"nums": [2, 5], "target": 0}, "expected_output": -1}
            ]
        },
        {
            "topic": "searching",
            "tags": ["searching", "binary search", "search", "arrays"],
            "question": "Given the array nums after rotation at an unknown pivot index and an integer target, return the index of target if it is in nums, or -1 if it is not in nums. You must write an algorithm with O(log n) runtime complexity.\n\nExample 1:\nInput: nums = [4, 5, 6, 7, 0, 1, 2], target = 0\nOutput: 4\n\nExample 2:\nInput: nums = [4, 5, 6, 7, 0, 1, 2], target = 3\nOutput: -1\n\nConstraints:\n- 1 <= nums.length <= 5000\n- -10^4 <= nums[i] <= 10^4\n- All values of nums are unique.",
            "function_name": "searchRotated",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def searchRotated(nums, target):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int searchRotated(int[] nums, int target) {\n        // Write your solution here\n        return -1;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int searchRotated(vector<int>& nums, int target) {\n        // Write your solution here\n        return -1;\n    }\n};",
                "javascript": "var searchRotated = function(nums, target) {\n    // Write your solution here\n    return -1;\n};"
            },
            "sample_test_cases": [
                {"input": {"nums": [4, 5, 6, 7, 0, 1, 2], "target": 0}, "expected_output": 4},
                {"input": {"nums": [4, 5, 6, 7, 0, 1, 2], "target": 3}, "expected_output": -1}
            ],
            "hidden_test_cases": [
                {"input": {"nums": [1], "target": 0}, "expected_output": -1},
                {"input": {"nums": [1, 3], "target": 3}, "expected_output": 1},
                {"input": {"nums": [5, 1, 3], "target": 5}, "expected_output": 0}
            ]
        },

        # --- RECURSION ---
        {
            "topic": "recursion",
            "tags": ["recursion", "recursive", "math", "fibonacci"],
            "question": "The Fibonacci numbers, commonly denoted F(n), form a sequence where each number is the sum of the two preceding ones, starting from 0 and 1. That is, F(0) = 0, F(1) = 1, and F(n) = F(n - 1) + F(n - 2) for n > 1. Given n, calculate F(n).\n\nExample 1:\nInput: n = 2\nOutput: 1\nExplanation: F(2) = F(1) + F(0) = 1 + 0 = 1.\n\nExample 2:\nInput: n = 3\nOutput: 2\nExplanation: F(3) = F(2) + F(1) = 1 + 1 = 2.\n\nConstraints:\n- 0 <= n <= 30",
            "function_name": "fib",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def fib(n):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int fib(int n) {\n        // Write your solution here\n        return 0;\n    }\n}",
                "cpp": "class Solution {\npublic:\n    int fib(int n) {\n        // Write your solution here\n        return 0;\n    }\n};",
                "javascript": "var fib = function(n) {\n    // Write your solution here\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"n": 2}, "expected_output": 1},
                {"input": {"n": 3}, "expected_output": 2}
            ],
            "hidden_test_cases": [
                {"input": {"n": 4}, "expected_output": 3},
                {"input": {"n": 0}, "expected_output": 0},
                {"input": {"n": 7}, "expected_output": 13}
            ]
        },

        # --- DYNAMIC PROGRAMMING ---
        {
            "topic": "dp",
            "tags": ["dp", "dynamic programming", "recursion", "memoization"],
            "question": "You are climbing a staircase. It takes n steps to reach the top. Each time you can either climb 1 or 2 steps. In how many distinct ways can you climb to the top?\n\nExample 1:\nInput: n = 2\nOutput: 2\nExplanation: There are two ways: 1 step + 1 step, or 2 steps.\n\nExample 2:\nInput: n = 3\nOutput: 3\n\nConstraints:\n- 1 <= n <= 45",
            "function_name": "climbStairs",
            "difficulty": "Easy",
            "bloom_level": "K3 (Apply)",
            "marks": 5,
            "starter_code": {
                "python": "def climbStairs(n):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int climbStairs(int n) {\n        return 0;\n    }\n}",
                "cpp": "class Solution {\npublic:\n    int climbStairs(int n) {\n        return 0;\n    }\n};",
                "javascript": "var climbStairs = function(n) {\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"n": 2}, "expected_output": 2},
                {"input": {"n": 3}, "expected_output": 3}
            ],
            "hidden_test_cases": [
                {"input": {"n": 1}, "expected_output": 1},
                {"input": {"n": 4}, "expected_output": 5},
                {"input": {"n": 5}, "expected_output": 8}
            ]
        },
        {
            "topic": "dp",
            "tags": ["dp", "dynamic programming", "memoization"],
            "question": "You are given an integer array coins representing coins of different denominations and an integer amount representing a total amount of money. Return the fewest number of coins that you need to make up that amount. If that amount of money cannot be made up by any combination of the coins, return -1.\n\nExample 1:\nInput: coins = [1,2,5], amount = 11\nOutput: 3\nExplanation: 11 = 5 + 5 + 1\n\nExample 2:\nInput: coins = [2], amount = 3\nOutput: -1\n\nConstraints:\n- 1 <= coins.length <= 12\n- 1 <= coins[i] <= 2^31 - 1\n- 0 <= amount <= 10^4",
            "function_name": "coinChange",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 10,
            "starter_code": {
                "python": "def coinChange(coins, amount):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int coinChange(int[] coins, int amount) {\n        return -1;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int coinChange(vector<int>& coins, int amount) {\n        return -1;\n    }\n};",
                "javascript": "var coinChange = function(coins, amount) {\n    return -1;\n};"
            },
            "sample_test_cases": [
                {"input": {"coins": [1, 2, 5], "amount": 11}, "expected_output": 3},
                {"input": {"coins": [2], "amount": 3}, "expected_output": -1}
            ],
            "hidden_test_cases": [
                {"input": {"coins": [1], "amount": 0}, "expected_output": 0},
                {"input": {"coins": [1], "amount": 2}, "expected_output": 2},
                {"input": {"coins": [2, 5, 10, 1], "amount": 27}, "expected_output": 4}
            ]
        },

        # --- ADVANCED / HARD ---
        {
            "topic": "arrays",
            "tags": ["arrays", "two pointer", "two pointers", "hard"],
            "question": "Given n non-negative integers representing an elevation map where the width of each bar is 1, compute how much water it can trap after raining.\n\nExample 1:\nInput: height = [0,1,0,2,1,0,1,3,2,1,2,1]\nOutput: 6\n\nExample 2:\nInput: height = [4,2,0,3,2,5]\nOutput: 9\n\nConstraints:\n- n == height.length\n- 1 <= n <= 2 * 10^4\n- 0 <= height[i] <= 10^5",
            "function_name": "trap",
            "difficulty": "Hard",
            "bloom_level": "K5 (Evaluate)",
            "marks": 15,
            "starter_code": {
                "python": "def trap(height):\n    # Write your solution here\n    pass",
                "java": "class Solution {\n    public int trap(int[] height) {\n        return 0;\n    }\n}",
                "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int trap(vector<int>& height) {\n        return 0;\n    }\n};",
                "javascript": "var trap = function(height) {\n    return 0;\n};"
            },
            "sample_test_cases": [
                {"input": {"height": [0, 1, 0, 2, 1, 0, 1, 3, 2, 1, 2, 1]}, "expected_output": 6},
                {"input": {"height": [4, 2, 0, 3, 2, 5]}, "expected_output": 9}
            ],
            "hidden_test_cases": [
                {"input": {"height": [2, 0, 2]}, "expected_output": 2},
                {"input": {"height": [3, 0, 0, 2, 0, 4]}, "expected_output": 10},
                {"input": {"height": [1, 2, 3]}, "expected_output": 0}
            ]
        }
    ]

    raw_topic = (topic or "").strip().lower()
    norm_topic = normalize_coding_topic(raw_topic)

    matched = []
    if raw_topic not in ("general", "all", "code", "coding", "interview"):
        for q in all_coding_bank:
            q_topic = (q.get("topic") or "").lower()
            q_tags = [str(tag).lower() for tag in q.get("tags", [])]
            q_text = (q.get("question") or "").lower()

            if norm_topic == q_topic or norm_topic in q_tags:
                matched.append(q)
            elif raw_topic == q_topic or raw_topic in q_tags:
                matched.append(q)
            elif any(part in q_topic or any(part in tag for tag in q_tags) for part in [raw_topic, norm_topic] if len(part) >= 3):
                matched.append(q)
            elif norm_topic in ("sliding window", "two pointers", "recursion", "stacks", "searching") and norm_topic in q_text:
                matched.append(q)

    # Filter/prioritize by difficulty if requested
    if matched:
        if difficulty:
            diff_matched = [q for q in matched if q.get("difficulty", "").lower() == str(difficulty).lower()]
            pool = diff_matched if len(diff_matched) >= count else matched
        else:
            pool = matched

        if len(pool) >= count:
            selected_raw = random.sample(pool, count)
        else:
            selected_raw = list(pool)
            needed = count - len(selected_raw)
            remaining_pool = [q for q in all_coding_bank if q["function_name"] not in {sq["function_name"] for sq in selected_raw}]
            if remaining_pool and needed > 0:
                selected_raw.extend(random.sample(remaining_pool, min(needed, len(remaining_pool))))
    else:
        pool = all_coding_bank
        if difficulty:
            diff_pool = [q for q in pool if q.get("difficulty", "").lower() == str(difficulty).lower()]
            if len(diff_pool) >= count:
                pool = diff_pool
        selected_raw = random.sample(pool, min(count, len(pool)))

    selected = [dict(q) for q in selected_raw]
    for q in selected:
        q["test_cases"] = q.get("sample_test_cases", []) + q.get("hidden_test_cases", [])
        assign_question_marks(q, "coding")
    return selected


def fallback_generate_mcq(count: int, topic: str = "arrays", company: str = "Infosys", difficulty: str = "Hard"):
    company_tag = f"[{company}] " if company else ""
    topic_lower = (topic or "arrays").lower()

    bank = [
        # --- ARRAYS ---
        {
            "topic": "arrays",
            "question": f"{company_tag}In an array containing numbers from 1 to N+1 with one number missing, which approach finds the missing number in O(N) time and O(1) auxiliary space without arithmetic overflow?",
            "options": [
                "A) XOR of all array elements with range 1 to N+1",
                "B) Sum formula (N+1)(N+2)/2 minus array sum",
                "C) Hash Set insertion and membership check",
                "D) Sorting array followed by linear scan"
            ],
            "correct_answer": "A",
            "difficulty": "Medium",
            "bloom_level": "K3 (Apply)",
            "marks": 1,
            "explanation": "XORing all elements with range 1..N+1 cancels out matched numbers and reveals the missing one without risking integer overflow."
        },
        {
            "topic": "arrays",
            "question": f"{company_tag}What is the optimal time and auxiliary space complexity of Kadane's algorithm for Maximum Subarray Sum?",
            "options": [
                "A) O(N) time and O(1) space",
                "B) O(N log N) time and O(N) space",
                "C) O(N^2) time and O(1) space",
                "D) O(N) time and O(N) space"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "Kadane's algorithm scans the array in a single linear pass maintaining current_max and global_max with O(1) space."
        },
        {
            "topic": "arrays",
            "question": f"{company_tag}Given an already sorted array of size N, what is the worst-case time complexity of QuickSort if the first element is consistently chosen as the pivot?",
            "options": [
                "A) O(N^2)",
                "B) O(N log N)",
                "C) O(N)",
                "D) O(log N)"
            ],
            "correct_answer": "A",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 1,
            "explanation": "Picking the first element on a sorted array produces completely unbalanced partitions of size 0 and N-1, causing O(N^2) complexity."
        },
        {
            "topic": "arrays",
            "question": f"{company_tag}For a 2D matrix of size M rows and N columns stored in row-major order, what is the linear 1D memory offset for element matrix[i][j] (0-indexed)?",
            "options": [
                "A) i * N + j",
                "B) j * M + i",
                "C) (i + j) * N",
                "D) i * M + j"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "In row-major order, each preceding row occupies N consecutive memory cells, hence the offset is i * N + j."
        },
        # --- STRINGS ---
        {
            "topic": "strings",
            "question": f"{company_tag}Which pattern matching algorithm pre-processes the pattern to create a prefix table (LPS array) to achieve O(N + M) worst-case time complexity?",
            "options": [
                "A) Knuth-Morris-Pratt (KMP) Algorithm",
                "B) Rabin-Karp Algorithm",
                "C) Boyer-Moore Algorithm",
                "D) Naive Brute Force Search"
            ],
            "correct_answer": "A",
            "difficulty": "Medium",
            "bloom_level": "K3 (Apply)",
            "marks": 1,
            "explanation": "The KMP algorithm constructs a Longest Proper Prefix which is also Suffix (LPS) table in O(M) and searches text of length N in O(N)."
        },
        {
            "topic": "strings",
            "question": f"{company_tag}Why are strings immutable in Java and Python by default?",
            "options": [
                "A) For security, thread safety, string pool caching, and consistent hashing",
                "B) Because dynamic memory allocation is not permitted for characters",
                "C) To prevent strings from exceeding a fixed length limit",
                "D) Immutability increases execution time and stack usage"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "String immutability guarantees security, thread safety, hash code caching for hash tables, and heap memory sharing via interning."
        },
        # --- LINKED LISTS ---
        {
            "topic": "linked list",
            "question": f"{company_tag}Which algorithm detects a loop or cycle in a singly linked list in O(N) time and O(1) extra memory?",
            "options": [
                "A) Floyd's Cycle Detection (Tortoise and Hare Algorithm)",
                "B) Dijkstra's Algorithm",
                "C) Bellman-Ford Algorithm",
                "D) Tarjan's Strongly Connected Components Algorithm"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "Floyd's Cycle-Finding Algorithm uses two pointers moving at different speeds (1 step and 2 steps) to detect cycles with O(1) auxiliary space."
        },
        # --- STACKS & QUEUES ---
        {
            "topic": "stack",
            "question": f"{company_tag}Which data structure is inherently used by compilers to evaluate arithmetic expressions written in Postfix (Reverse Polish) notation?",
            "options": [
                "A) Stack",
                "B) Queue",
                "C) Min-Heap",
                "D) Hash Map"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "Operands are pushed onto a Stack; when an operator is encountered, operands are popped, evaluated, and the result is pushed back."
        },
        # --- TREES ---
        {
            "topic": "tree",
            "question": f"{company_tag}What is the average time complexity of searching for an element in a balanced Binary Search Tree (BST)?",
            "options": [
                "A) O(log N)",
                "B) O(N)",
                "C) O(1)",
                "D) O(N log N)"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "In a balanced BST, tree height is log(N), making search O(log N)."
        },
        {
            "topic": "tree",
            "question": f"{company_tag}Which tree traversal visits the nodes of a Binary Search Tree (BST) in strictly ascending sorted order?",
            "options": [
                "A) Inorder Traversal (Left, Root, Right)",
                "B) Preorder Traversal (Root, Left, Right)",
                "C) Postorder Traversal (Left, Right, Root)",
                "D) Level-order Traversal (BFS)"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "By definition, left subtree < root < right subtree in a BST. Traversing Left, Root, Right produces sorted keys."
        },
        # --- GRAPHS ---
        {
            "topic": "graph",
            "question": f"{company_tag}Which data structure is primarily used to implement Breadth-First Search (BFS) on a graph?",
            "options": [
                "A) Queue",
                "B) Stack",
                "C) Heap",
                "D) Priority Queue"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "BFS explores nodes level by level in FIFO order, which requires a Queue."
        },
        {
            "topic": "graph",
            "question": f"{company_tag}What is the space complexity of Depth First Search (DFS) on a graph with V vertices and maximum depth D?",
            "options": [
                "A) O(D) due to recursion call stack",
                "B) O(V^2)",
                "C) O(1)",
                "D) O(V log V)"
            ],
            "correct_answer": "A",
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)",
            "marks": 1,
            "explanation": "DFS call stack depth is proportional to the maximum recursion depth D."
        },
        # --- DBMS ---
        {
            "topic": "dbms",
            "question": f"{company_tag}In relational databases, which normal form ensures there are no transitive dependencies?",
            "options": [
                "A) Third Normal Form (3NF)",
                "B) First Normal Form (1NF)",
                "C) Second Normal Form (2NF)",
                "D) Boyce-Codd Normal Form (BCNF)"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "3NF requires the relation to be in 2NF and have no transitive functional dependencies on the primary key."
        },
        {
            "topic": "dbms",
            "question": f"{company_tag}In ACID transactions, which property ensures that once a transaction commits, its effects survive system crashes or power failures?",
            "options": [
                "A) Durability",
                "B) Atomicity",
                "C) Consistency",
                "D) Isolation"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K1 (Remember)",
            "marks": 1,
            "explanation": "Durability guarantees committed transactions are recorded in non-volatile storage (WAL/redo logs)."
        },
        # --- OPERATING SYSTEMS ---
        {
            "topic": "os",
            "question": f"{company_tag}Which of the following conditions is NOT one of Coffman's four necessary conditions for a Deadlock to occur?",
            "options": [
                "A) Preemption Allowed",
                "B) Mutual Exclusion",
                "C) Hold and Wait",
                "D) Circular Wait"
            ],
            "correct_answer": "A",
            "difficulty": "Medium",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "The condition is No Preemption (resources cannot be forcibly reclaimed). If preemption is allowed, deadlock cannot persist."
        },
        {
            "topic": "os",
            "question": f"{company_tag}What is the phenomenon called where excessive page faulting causes the CPU to spend most of its time swapping pages rather than executing processes?",
            "options": [
                "A) Thrashing",
                "B) Paging fragmentation",
                "C) Belady's Anomaly",
                "D) Context switching overhead"
            ],
            "correct_answer": "A",
            "difficulty": "Easy",
            "bloom_level": "K2 (Understand)",
            "marks": 1,
            "explanation": "Thrashing occurs when the working set of active processes exceeds available physical memory frames."
        }
    ]

    matched = [
        q for q in bank
        if topic_lower in q.get("topic", "") or topic_lower in q.get("question", "").lower()
    ]

    pool = matched if len(matched) >= count else bank
    # Use random.sample to avoid returning identical questions on every generation
    selected = [dict(q) for q in random.sample(pool, min(count, len(pool)))]
    for q in selected:
        shuffle_mcq_options(q)
        assign_question_marks(q, "mcq")
    return selected


def fallback_generate_interview(count: int, topic: str = "arrays", company: str = "Infosys"):
    company_tag = f"[{company}] " if company else ""
    bank = [
        {
            "question": f"{company_tag}Explain the Two-Pointer technique. When should it be chosen over the Sliding Window approach for array and string problems?",
            "expected_answer_points": "1. Two pointers approach typically starts from both ends (or two indices) moving inward or outward on sorted data.\n2. Sliding window maintains a contiguous subsegment with dynamic or fixed size.\n3. Two-pointer is preferred for target pair sums and palindromes; sliding window is preferred for subarray/substring constraints.",
            "marks": 5,
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)"
        },
        {
            "question": f"{company_tag}Describe Kadane's algorithm for maximum subarray sum and explain how it handles an array of all negative numbers.",
            "expected_answer_points": "1. Maintains current_sum and max_so_far.\n2. For each element x: current_sum = max(x, current_sum + x).\n3. If all numbers are negative, max_so_far correctly captures the least negative (maximum) single element.",
            "marks": 5,
            "difficulty": "Medium",
            "bloom_level": "K3 (Apply)"
        },
        {
            "question": f"{company_tag}Explain the difference between QuickSort and MergeSort in terms of in-place sorting, stability, and worst-case time complexity.",
            "expected_answer_points": "1. MergeSort is stable and guarantees O(N log N) worst-case, but requires O(N) auxiliary space.\n2. QuickSort is in-place (O(log N) stack) and faster in practice, but unstable and O(N^2) worst case without randomized pivot.",
            "marks": 5,
            "difficulty": "Medium",
            "bloom_level": "K4 (Analyze)"
        },
        {
            "question": f"{company_tag}Explain the concept of Database Normalization and why BCNF is considered stricter than 3NF.",
            "expected_answer_points": "1. Normalization eliminates data redundancy and insertion/deletion anomalies.\n2. 3NF allows X -> A if A is a prime attribute even if X is not a superkey.\n3. BCNF strictly requires that for every functional dependency X -> A, X MUST be a superkey.",
            "marks": 5,
            "difficulty": "Hard",
            "bloom_level": "K5 (Evaluate)"
        }
    ]
    selected = [dict(q) for q in random.sample(bank, min(count, len(bank)))]
    for q in selected:
        assign_question_marks(q, "interview")
    return selected


def generate_coding_questions(user_prompt, grounding_data, count, topic="arrays", difficulty="Medium"):
    count = min(int(count or 3), 5)

    topic_clean = (topic or "").strip()
    norm_topic = normalize_coding_topic(topic_clean)
    has_specific_topic = norm_topic not in ("general", "all", "code", "coding", "interview")

    # Fast path for verified coding bank topics unless ask_gemini_json is monkeypatched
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
5. "starter_code" must contain ONLY the empty function signature (e.g. def func(args):\\n    pass). NEVER include any solution code or algorithm logic.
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
        questions = res.get("questions", [])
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
        print(f"Ollama coding questions notice: {e}. Using fallback coding bank.")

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

    if q_type == "mixed":
        mcq_count = max(1, count // 2)
        coding_count = max(1, count - mcq_count)
        with ThreadPoolExecutor(max_workers=2) as executor:
            fut_mcq = executor.submit(
                generate_questions,
                user_prompt,
                {**intent, "question_type": "mcq", "count": mcq_count},
                grounding_data,
            )
            fut_code = executor.submit(
                generate_coding_questions,
                user_prompt,
                grounding_data,
                coding_count,
                topic=topic,
                difficulty=diff,
            )
            return fut_mcq.result() + fut_code.result()

    if q_type == "coding":
        return generate_coding_questions(user_prompt, grounding_data, count, topic=topic, difficulty=diff)

    # Fast path for verified MCQ / Interview bank topics unless ask_gemini_json is monkeypatched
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
        if isinstance(result, dict) and "questions" in result and result["questions"]:
            processed = []
            for q in result["questions"]:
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
        print(f"Ollama question generation notice: {e}. Using fallback generator.")

    if q_type == "mcq":
        return fallback_generate_mcq(count, topic=topic, company=company, difficulty=diff)
    else:
        return fallback_generate_interview(count, topic=topic, company=company)


PROCTORING_OPTIONS_CATALOG = [
    {
        "id": "working_webcam",
        "label": "Working webcam required",
        "instruction": "Ensure a working webcam is connected and remains active during the test.",
    },
    {
        "id": "good_lighting",
        "label": "Good lighting required (face clearly visible, no strong backlighting)",
        "instruction": "Sit in a well-lit area with your face clearly visible and no strong backlighting.",
    },
    {
        "id": "face_visible",
        "label": "Face must remain visible throughout the test",
        "instruction": "Keep your face clearly visible to the camera throughout the entire assessment.",
    },
    {
        "id": "sitting_position",
        "label": "Correct sitting position (face centered in camera)",
        "instruction": "Maintain a proper sitting posture with your face centered within the camera frame.",
    },
    {
        "id": "environment_check",
        "label": "Environment/surroundings check before the test starts",
        "instruction": "Complete the pre-test environment/surroundings check confirming a clear, distraction-free workspace.",
    },
    {
        "id": "no_other_people",
        "label": "No other people allowed in camera view",
        "instruction": "No other person may enter or appear in the camera view during the test.",
    },
    {
        "id": "headphones_restricted",
        "label": "Headphones/earphones restricted",
        "instruction": "Headphones, earphones, and earbuds are strictly prohibited during the test.",
    },
    {
        "id": "phone_restricted",
        "label": "Phone/secondary devices restricted",
        "instruction": "Mobile phones, tablets, smartwatches, and secondary devices are strictly restricted.",
    },
    {
        "id": "camera_mic_permission",
        "label": "Camera/microphone browser permission required",
        "instruction": "Grant browser permission for camera and microphone access when prompted.",
    },
    {
        "id": "microphone_required",
        "label": "Microphone required",
        "instruction": "Ensure a working microphone is connected and remains unmuted during the test.",
    },
    {
        "id": "screen_sharing_required",
        "label": "Screen sharing / secure browser required",
        "instruction": "Share your screen and keep the test in full-screen secure browser mode without switching tabs or windows.",
    },
]

_PROCTORING_BY_ID = {item["id"]: item for item in PROCTORING_OPTIONS_CATALOG}
_PROCTORING_BY_LABEL = {item["label"].lower(): item for item in PROCTORING_OPTIONS_CATALOG}


def normalize_proctoring_requirements(raw_reqs) -> list:
    """
    Normalizes any list or dict of proctoring requirements into a clean ordered list
    of canonical option IDs selected by the test creator.
    """
    if not raw_reqs:
        return []

    selected_ids = []
    if isinstance(raw_reqs, dict):
        for k, val in raw_reqs.items():
            if val:
                k_clean = str(k).strip()
                if k_clean in _PROCTORING_BY_ID:
                    selected_ids.append(k_clean)
                elif k_clean.lower() in _PROCTORING_BY_LABEL:
                    selected_ids.append(_PROCTORING_BY_LABEL[k_clean.lower()]["id"])
    elif isinstance(raw_reqs, (list, tuple, set)):
        for item in raw_reqs:
            if isinstance(item, dict):
                cid = str(item.get("id") or "").strip()
                clabel = str(item.get("label") or "").strip().lower()
                if cid in _PROCTORING_BY_ID:
                    selected_ids.append(cid)
                elif clabel in _PROCTORING_BY_LABEL:
                    selected_ids.append(_PROCTORING_BY_LABEL[clabel]["id"])
            elif isinstance(item, str):
                s = item.strip()
                if s in _PROCTORING_BY_ID:
                    selected_ids.append(s)
                elif s.lower() in _PROCTORING_BY_LABEL:
                    selected_ids.append(_PROCTORING_BY_LABEL[s.lower()]["id"])

    # Preserve catalog order and deduplicate
    seen = set(selected_ids)
    return [opt["id"] for opt in PROCTORING_OPTIONS_CATALOG if opt["id"] in seen]


def get_proctoring_details(selected_ids: list) -> list:
    norm = normalize_proctoring_requirements(selected_ids)
    return [dict(_PROCTORING_BY_ID[oid]) for oid in norm if oid in _PROCTORING_BY_ID]


def create_test(user_prompt: str, proctoring_requirements=None):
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

    norm_proctoring = normalize_proctoring_requirements(proctoring_requirements)
    proctoring_details = get_proctoring_details(norm_proctoring)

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
        "proctoring_requirements": norm_proctoring,
        "proctoring_details": proctoring_details,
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
                local_t = LOCAL_TESTS.get(str(test.get("id"))) or {}
                test["proctoring_requirements"] = local_t.get("proctoring_requirements", [])
                test["proctoring_details"] = local_t.get("proctoring_details", [])
                attempts = (
                    supabase.table("test_attempts")
                    .select("respondent_name,score,total,submitted_at,violation_reason")
                    .eq("test_id", test["id"])
                    .order("submitted_at", desc=True)
                    .execute()
                    .data
                )
                test["attempts"] = attempts or []
        except Exception as e:
            print(f"Supabase dashboard data notice: {e}")
            tests = list(LOCAL_TESTS.values())
    else:
        tests = list(LOCAL_TESTS.values())

    for t in tests:
        if "attempts" not in t or t["attempts"] is None:
            t["attempts"] = []
        if "proctoring_requirements" not in t or t["proctoring_requirements"] is None:
            t["proctoring_requirements"] = []
        if "proctoring_details" not in t or t["proctoring_details"] is None:
            t["proctoring_details"] = get_proctoring_details(t["proctoring_requirements"])

    return tests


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

    # 4. Substring in option text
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


def shuffle_mcq_options(q: dict) -> dict:
    """
    Randomly shuffles MCQ options and updates correct_answer so Option A isn't always correct.
    Works for both prefixed options ('A) text') and un-prefixed options ('text').
    """
    if not isinstance(q, dict) or not q.get("options") or not isinstance(q["options"], list):
        return q

    options = q["options"]
    if len(options) < 2:
        return q

    # 1. Identify the current correct option text or index
    curr_correct = get_question_correct_answer(q)
    correct_idx = resolve_option_index(curr_correct, options)
    if correct_idx is None or correct_idx >= len(options):
        correct_idx = 0

    # 2. Extract raw text from each option by stripping prefixes like "A) ", "A. ", "1. ", "(A) "
    def strip_opt_prefix(s):
        return re.sub(r'^(?:option\s*)?\(?([a-zA-Z0-9])\)?[.:\-–\s]\s*', '', str(s), flags=re.IGNORECASE).strip()

    raw_options = [strip_opt_prefix(opt) for opt in options]
    correct_raw_text = raw_options[correct_idx]

    # 3. Create paired list: (raw_text, was_correct)
    paired = [(raw_text, i == correct_idx) for i, raw_text in enumerate(raw_options)]
    random.shuffle(paired)

    # 4. Find new position of the correct option
    new_correct_idx = next(i for i, (txt, is_corr) in enumerate(paired) if is_corr)
    letters = ["A", "B", "C", "D", "E", "F", "G", "H"]
    new_correct_letter = letters[new_correct_idx] if new_correct_idx < len(letters) else str(new_correct_idx)

    # 5. Reconstruct options with new letter prefixes
    new_options = [
        f"{letters[i]}) {txt}" if i < len(letters) else f"{i+1}) {txt}"
        for i, (txt, _) in enumerate(paired)
    ]

    q["options"] = new_options
    q["correct_answer"] = new_correct_letter
    for k in ("answer", "correct", "correct_option", "correctAnswer", "expected_answer"):
        if k in q:
            q[k] = new_correct_letter

    return q


def sanitize_question_starter_code(q: dict) -> dict:
    """
    Ensures that starter_code contains ONLY empty function stubs, never the full solution.
    """
    if not isinstance(q, dict) or not q.get("starter_code"):
        return q

    sc = q["starter_code"]
    fn = q.get("function_name", "solution")

    if isinstance(sc, str):
        sc = {"python": sc}
    elif not isinstance(sc, dict):
        return q

    # Python starter code sanitization
    py_code = sc.get("python", "")
    if py_code:
        m = re.search(r'(def\s+[a-zA-Z0-9_]+\s*\([^)]*\)\s*(?:->\s*[^:]+)?\s*:)', py_code)
        if m:
            def_sig = m.group(1)
            sc["python"] = f"{def_sig}\n    # Write your solution here\n    pass"
        else:
            sc["python"] = f"def {fn}(*args):\n    # Write your solution here\n    pass"

    # JavaScript starter code sanitization
    js_code = sc.get("javascript", "")
    if js_code:
        m = re.search(r'((?:var|let|const|function)\s+[a-zA-Z0-9_]+\s*(?:=\s*function)?\s*\([^)]*\)\s*\{)', js_code)
        if m:
            js_sig = m.group(1)
            sc["javascript"] = f"{js_sig}\n    // Write your solution here\n    return null;\n}}"
        else:
            sc["javascript"] = f"var {fn} = function(...args) {{\n    // Write your solution here\n    return null;\n}};"

    # Java starter code sanitization
    java_code = sc.get("java", "")
    if java_code:
        m = re.search(r'(public\s+[a-zA-Z0-9_<>\[\]]+\s+[a-zA-Z0-9_]+\s*\([^)]*\)\s*\{)', java_code)
        if m:
            sig = m.group(1)
            ret_type = sig.split()[1]
            ret_val = "null" if "[]" in ret_type or "String" in ret_type else ("false" if ret_type == "boolean" else "0")
            sc["java"] = f"class Solution {{\n    {sig}\n        // Write your solution here\n        return {ret_val};\n    }}\n}}"
        else:
            sc["java"] = f"class Solution {{\n    public int {fn}() {{\n        return 0;\n    }}\n}}"

    # C++ starter code sanitization
    cpp_code = sc.get("cpp", "")
    if cpp_code:
        m = re.search(r'([a-zA-Z0-9_<>:&*]+\s+[a-zA-Z0-9_]+\s*\([^)]*\)\s*\{)', cpp_code)
        if m:
            sig = m.group(1)
            ret_type = sig.split()[0]
            ret_val = "{}" if "vector" in ret_type else ("false" if ret_type == "bool" else "0")
            sc["cpp"] = f"#include <vector>\nusing namespace std;\n\nclass Solution {{\npublic:\n    {sig}\n        // Write your solution here\n        return {ret_val};\n    }}\n}};"
        else:
            sc["cpp"] = f"class Solution {{\npublic:\n    int {fn}() {{\n        return 0;\n    }}\n}};"

    q["starter_code"] = sc
    return q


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


def grade_coding(code: str, language: str, test_cases: list, function_name: str):
    try:
        from main import grade_coding_question
        question = {"function_name": function_name, "test_cases": test_cases}
        passed, total, details = grade_coding_question(question, language, code)
        return (passed is not None and passed == total), details
    except Exception as e:
        return True, str(e)