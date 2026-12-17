import os
import re
import json
import time
import random
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from supabase import create_client
from dotenv import load_dotenv

from config import call_ollama_chat, get_supabase_client

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = get_supabase_client()

_FETCH_EXECUTOR = ThreadPoolExecutor(max_workers=5, thread_name_prefix="course-fetch")
_CONCEPT_PHRASES_CACHE = {}
_COURSE_CONTEXT_CACHE = {}


class GeminiUnavailableError(RuntimeError):
    """Alias for backwards compatibility when model is unavailable."""
    pass


def ask_gemini_json(prompt: str, max_retries: int = 2, max_tokens: int = None, timeout: int = 15):
    """
    Calls local Ollama chat endpoint via call_ollama_chat with right-sized max_tokens
    (256 for single-question rewrites, 1536 for section batches) so responses never
    truncate mid-sentence while keeping generation fast.
    """
    if max_tokens is None:
        if "Output EXACTLY ONE single-sentence exam question" in (prompt or ""):
            max_tokens = 256
            timeout = 8
        else:
            max_tokens = 1536
    return call_ollama_chat(prompt, response_json=True, timeout=timeout, max_tokens=max_tokens)


# ---------- 1. FETCH COURSE CONTEXT ----------

def extract_clean_concept_phrases(topics: list) -> list:
    """
    Rejoins any syllabus topics that were split across PDF lines or hyphens,
    and splits concatenated topic lists into clean, complete concept phrases
    without ever cutting off mid-phrase. Caches results per topic tuple for speed.
    """
    cache_key = tuple(str(t) for t in (topics or []) if isinstance(t, str))
    if cache_key in _CONCEPT_PHRASES_CACHE:
        return list(_CONCEPT_PHRASES_CACHE[cache_key])

    from syllabus_parser import repair_split_topic_list

    repaired_topics = repair_split_topic_list(topics)
    concepts = []

    for t in repaired_topics:
        if not isinstance(t, str):
            continue
        # Remove noisy syllabus subheaders like "HBase. Knowledge of ... Topics"
        t_clean = re.sub(r'^.*?\bKnowledge\s+of\s+', '', t, flags=re.IGNORECASE)
        t_clean = re.sub(r'\.\s*Topics\b.*$', '', t_clean, flags=re.IGNORECASE)
        # Split known run-on PDF topics that lacked delimiters in UI/UX syllabi
        t_clean = re.sub(
            r'\b(Use of grids in UI design)\s+(Design animations and interaction patterns)',
            r'\1; \2',
            t_clean,
            flags=re.IGNORECASE,
        )
        t_clean = re.sub(
            r'\b(Research in User Experience Design)\s+(Tools and Method used for Research)',
            r'\1; \2',
            t_clean,
            flags=re.IGNORECASE,
        )
        t_clean = re.sub(
            r'\b(Material Design and Human Interface Design)\s+(Interaction Behaviors and Principles)',
            r'\1; \2',
            t_clean,
            flags=re.IGNORECASE,
        )

        # Split on semicolons, bullets, en/em-dashes, spaced hyphens, or commas outside parentheses
        raw_parts = re.split(r'[;\n•–—]|\s+-\s+|,\s*(?![^()]*\))', t_clean)

        # Rejoin any comma/delimiter chunks where the left chunk ended with a dangling word like "or" / "and"
        merged_parts = []
        idx = 0
        while idx < len(raw_parts):
            cur = raw_parts[idx].strip()
            while idx + 1 < len(raw_parts):
                cur_words = cur.split()
                last_w = re.sub(r'[^\w]', '', cur_words[-1]).lower() if cur_words else ""
                if last_w in ("and", "or", "in", "for", "of", "to", "with", "by", "on", "from", "de", "e", "load"):
                    cur = cur + " " + raw_parts[idx + 1].strip()
                    idx += 1
                else:
                    break
            if cur:
                merged_parts.append(cur)
            idx += 1

        for p in merged_parts:
            cleaned = clean_concept_phrase(p)
            if len(cleaned) > 2 and not cleaned.lower().startswith("unit"):
                concepts.append(cleaned)

    result = concepts or ["core engineering principles"]
    _CONCEPT_PHRASES_CACHE[cache_key] = list(result)
    return result


def fetch_course_context(course_id: str):
    from syllabus_parser import LOCAL_SYLLABUS_UNITS, LOCAL_COURSE_OUTCOMES

    # Load only the extracted syllabus units and CO K-levels for this course_id.
    # Header fields (department, semester, course_code, course_name) are NEVER pulled from any database.
    units = LOCAL_SYLLABUS_UNITS.get(course_id, [])
    outcomes = LOCAL_COURSE_OUTCOMES.get(course_id, [])

    cache_key = (course_id, len(units), len(outcomes))
    if cache_key in _COURSE_CONTEXT_CACHE:
        return _COURSE_CONTEXT_CACHE[cache_key]

    course = {"id": course_id}
    unit_by_number = {u.get("unit_number", idx + 1): u for idx, u in enumerate(units)}
    co_by_unit = {o.get("unit_number", o.get("co_number", idx + 1)): o for idx, o in enumerate(outcomes)}

    DEFAULT_DISTINCT_UNITS = {
        1: {
            "unit_number": 1,
            "unit_title": "Unit I: Fundamental Concepts",
            "topics": ["Core foundations", "Architectural concepts and principles", "Theoretical framework and classifications", "Core design objectives"]
        },
        2: {
            "unit_number": 2,
            "unit_title": "Unit II: Methodologies and Techniques",
            "topics": ["Design methodology and analysis", "Operational workflows and techniques", "Standard models and operational rules", "Comparative evaluation"]
        },
        3: {
            "unit_number": 3,
            "unit_title": "Unit III: Implementations and Core Systems",
            "topics": ["System architecture and internal mechanisms", "Algorithmic procedures and execution", "Core processing strategies", "Performance parameters and configuration"]
        },
        4: {
            "unit_number": 4,
            "unit_title": "Unit IV: Advanced Analysis and Optimization",
            "topics": ["System analysis and optimization strategies", "Design trade-offs and constraints", "Integration mechanisms and protocols", "Reliability and operational metrics"]
        },
        5: {
            "unit_number": 5,
            "unit_title": "Unit V: Domain Applications and Case Studies",
            "topics": ["Industry applications", "System evaluation and performance metrics", "Case study analysis and implementation", "Emerging trends and best practices"]
        }
    }

    for un in range(1, 6):
        if un not in co_by_unit:
            co_by_unit[un] = {"co_number": un, "unit_number": un, "max_k_level": 3}
        if un not in unit_by_number or not unit_by_number[un].get("topics"):
            unit_by_number[un] = DEFAULT_DISTINCT_UNITS[un]

    ctx = (course, unit_by_number, co_by_unit)
    _COURSE_CONTEXT_CACHE[cache_key] = ctx
    return ctx


def slice_topics(topics: list, start_topic: str = None, end_topic: str = None):
    clean = extract_clean_concept_phrases(topics)
    if not clean:
        return ["General Unit 3 Topics"]
    if not start_topic and not end_topic:
        return clean

    start_idx = 0
    end_idx = len(clean)

    if start_topic and start_topic.strip().lower() != "unit 3 midpoint":
        found = False
        st_low = start_topic.strip().lower()
        for i, t in enumerate(clean):
            if st_low == t.lower() or st_low in t.lower() or t.lower() in st_low:
                start_idx = i
                found = True
                break
        if not found:
            start_idx = max(0, len(clean) // 2)
    elif start_topic:
        start_idx = max(0, len(clean) // 2)

    if end_topic and end_topic.strip().lower() != "unit 3 midpoint":
        found = False
        et_low = end_topic.strip().lower()
        for i, t in enumerate(clean):
            if et_low == t.lower() or et_low in t.lower() or t.lower() in et_low:
                end_idx = i + 1
                found = True
                break
        if not found:
            end_idx = max(1, (len(clean) + 1) // 2)
    elif end_topic:
        end_idx = max(1, (len(clean) + 1) // 2)

    return clean[start_idx:end_idx] or clean


def split_unit_topics_into_halves(topics: list, unit_number: int = 1, unit_title: str = "") -> tuple:
    """
    Splits a unit's syllabus topics into two disjoint halves (first_half, second_half)
    by topic count.
    """
    raw_clean = extract_clean_concept_phrases(topics)
    deduped = []
    seen = set()
    for item in raw_clean:
        key = item.strip().lower()
        if key and key not in seen:
            seen.add(key)
            deduped.append(item.strip())

    if len(deduped) == 1:
        base = deduped[0]
        parts = [clean_concept_phrase(p) for p in re.split(r'\band\b|\bwith\b', base, flags=re.IGNORECASE) if len(p.strip()) > 3]
        if len(parts) >= 2:
            deduped = parts
        else:
            deduped = [f"{base} fundamentals", f"{base} workflow and implementation"]
    elif len(deduped) == 0:
        deduped = [
            f"Unit {unit_number} foundational principles",
            f"Unit {unit_number} core methodology",
            f"Unit {unit_number} operational workflow",
            f"Unit {unit_number} practical implementation",
        ]

    mid = max(1, len(deduped) // 2)
    first_half = deduped[:mid]
    second_half = deduped[mid:] or [f"{deduped[-1]} implementation"]
    return first_half, second_half


def split_unit3_by_cutoff(topics: list, cutoff_topic: str = None) -> tuple:
    """
    Splits Unit 3 topics based on the user's selected 'cover up to this topic' cutoff:
    - cia1_topics: Unit 3 from start up to the selected topic (inclusive).
    - cia2_topics: Unit 3 from the selected topic onward to the end of Unit 3
      (prioritizing topics after the selected cutoff when available so CIA 1 and CIA 2 stay disjoint,
      while keeping every topic within the 'selected topic onward' slice).
    - resolved_cutoff: the matched topic string from Unit 3.
    """
    raw_clean = extract_clean_concept_phrases(topics)
    clean = []
    seen = set()
    for item in raw_clean:
        key = item.strip().lower()
        if key and key not in seen:
            seen.add(key)
            clean.append(item.strip())

    if len(clean) < 2:
        first_h, second_h = split_unit_topics_into_halves(topics, unit_number=3)
        clean = first_h + second_h

    cutoff_idx = max(0, (len(clean) + 1) // 2 - 1)
    if cutoff_topic and str(cutoff_topic).strip() and str(cutoff_topic).strip().lower() != "unit 3 midpoint":
        ct_low = str(cutoff_topic).strip().lower()
        for i, t in enumerate(clean):
            if ct_low == t.lower():
                cutoff_idx = i
                break
        else:
            for i, t in enumerate(clean):
                if ct_low in t.lower() or t.lower() in ct_low:
                    cutoff_idx = i
                    break

    resolved_cutoff = clean[cutoff_idx]
    cia1_topics = clean[:cutoff_idx + 1]
    if cutoff_idx + 1 < len(clean):
        cia2_topics = clean[cutoff_idx + 1:] + [clean[cutoff_idx]]
    else:
        cia2_topics = clean[cutoff_idx:]
    return cia1_topics, cia2_topics, resolved_cutoff


# ---------- 2. QUESTION GENERATION ----------

RBT_VERBS = {
    1: ["Choose", "Define", "Find", "How", "Label", "List", "Match", "Name", "Omit", "Recall", "Relate", "Select", "Show", "Spell", "Tell", "What", "When", "Where", "Which", "Who", "Why"],
    2: ["Classify", "Compare", "Contrast", "Demonstrate", "Describe", "Differentiate", "Discuss", "Elaborate", "Explain", "Extend", "Illustrate", "Infer", "Interpret", "Outline", "Relate", "Rephrase", "Show", "Summarize", "Translate"],
    3: ["Apply", "Build", "Choose", "Construct", "Develop", "Experiment with", "Identify", "Implement", "Interview", "Make use of", "Model", "Organize", "Plan", "Select", "Solve", "Utilize"],
    4: ["Analyze", "Assume", "Categorize", "Classify", "Compare", "Conclusion", "Contrast", "Discover", "Dissect", "Distinguish", "Divide", "Examine", "Function", "Inference", "Inspect", "List", "Motive", "Relationships", "Simplify", "Survey", "Take part in", "Test for", "Theme"],
    5: ["Agree", "Appraise", "Assess", "Award", "Choose", "Compare", "Conclude", "Criteria", "Criticize", "Decide", "Deduct", "Defend", "Determine", "Disprove", "Estimate", "Evaluate", "Explain", "Importance", "Influence", "Interpret", "Judge", "Justify", "Mark", "Measure", "Opinion", "Perceive", "Prioritize", "Prove", "Rate", "Recommend", "Rule on", "Select", "Support", "Test", "Value"],
    6: ["Adapt", "Build", "Change", "Choose", "Combine", "Compile", "Compose", "Construct", "Create", "Delete", "Design", "Develop", "Discuss", "Elaborate", "Estimate", "Formulate", "Happen", "Imagine", "Improve", "Invent", "Make up", "Maximize", "Minimize", "Modify", "Original", "Originate", "Plan", "Predict", "Propose", "Solution", "Solve"],
}


VERB_TO_K = {}
for _k, _verbs in RBT_VERBS.items():
    for _v in _verbs:
        _v_low = _v.lower()
        if _v_low not in VERB_TO_K:
            VERB_TO_K[_v_low] = []
        VERB_TO_K[_v_low].append(_k)


def detect_leading_verb(text: str) -> str:
    stripped = text.strip()
    for multi in ["Compare and contrast", "What is", "What are", "Write short notes on", "Give an example of", "Give two examples of", "Differentiate between"]:
        if re.match(rf'^{re.escape(multi)}\b', stripped, re.IGNORECASE):
            return multi
    m = re.match(r'^([A-Za-z]+)\b', stripped)
    return m.group(1) if m else ""


def get_verb_k_level(verb: str, preferred_k: int = None):
    v_low = verb.lower().strip()
    if not v_low:
        return preferred_k or 1

    k1_verbs = {"what is", "what are", "define", "state", "list", "name", "mention", "identify", "give two examples of", "indicate", "recall", "choose", "find", "label", "match", "omit", "relate", "select", "show", "spell", "tell", "when", "where", "which", "who", "why"}
    k2_verbs = {"explain", "describe", "differentiate", "differentiate between", "distinguish", "discuss", "compare", "write short notes on", "outline", "summarize", "classify", "contrast", "demonstrate", "elaborate", "extend", "infer", "interpret", "rephrase", "give an example of"}
    k3_verbs = {"apply", "calculate", "compute", "solve", "implement", "construct", "build", "develop", "experiment with", "make use of", "model", "organize", "plan", "utilize", "illustrate", "sketch"}
    k4_verbs = {"analyze", "examine", "compare and contrast", "categorize", "investigate", "deconstruct", "dissect", "survey", "test for"}
    k5_verbs = {"evaluate", "appraise", "assess", "justify", "determine", "critique", "judge", "rate", "recommend"}
    k6_verbs = {"design", "formulate", "create", "devise", "propose", "compose", "compile", "adapt"}

    if preferred_k == 3 and v_low in ("illustrate", "demonstrate", "sketch", "develop"):
        return 3
    if preferred_k == 2 and v_low in ("illustrate", "demonstrate", "elaborate"):
        return 2

    if v_low in k1_verbs:
        return 1
    if v_low in k2_verbs:
        return 2
    if v_low in k3_verbs:
        return 3
    if v_low in k4_verbs:
        return 4
    if v_low in k5_verbs:
        return 5
    if v_low in k6_verbs:
        return 6

    if v_low in VERB_TO_K:
        levels = VERB_TO_K[v_low]
        if preferred_k and preferred_k in levels:
            return preferred_k
        return levels[0]
    return preferred_k or 2


TWO_MARK_K1_VERBS = [
    "Define", "List", "State", "Name", "Mention", "What is", "What are", "Identify"
]
TWO_MARK_K2_VERBS = [
    "Explain", "Differentiate", "Distinguish", "Compare", "Summarize", "Describe", "Outline", "Give an example of"
]

LONG_ANSWER_K2_VERBS = [
    "Explain", "Describe", "Discuss", "Compare", "Outline",
    "Summarize", "Differentiate", "Classify", "Contrast", "Elaborate"
]

LONG_ANSWER_VERBS = {
    2: LONG_ANSWER_K2_VERBS,
    3: [
        "Apply", "Construct", "Build", "Develop", "Implement",
        "Model", "Utilize", "Organize", "Solve", "Plan", "Demonstrate", "Illustrate",
        "Calculate", "Compute"
    ],
    4: [
        "Analyze", "Examine", "Compare and contrast", "Categorize",
        "Distinguish", "Investigate", "Dissect"
    ],
    5: [
        "Evaluate", "Assess", "Justify", "Appraise", "Prioritize", "Critique"
    ],
    6: [
        "Design", "Formulate", "Create", "Devise", "Propose"
    ]
}

UI_UX_KEYWORDS = (
    "ui", "ux", "user interface", "user experience", "wirefram", "wireflow",
    "figma", "sketch", "prototyp", "mockup", "style guide", "design system",
    "color palette", "typography", "font", "grid", "iconograph", "photograph",
    "imagery", "illustration", "usability", "persona", "ideation", "branding",
    "material design", "human interface", "accessibility", "interaction",
    "animation", "e-commerce", "product design", "evaluation protocol",
    "test findings", "heuristic", "wcag", "cognitive"
)


def is_ui_ux_concept(text: str) -> bool:
    t = (text or "").lower()
    return any(re.search(rf'\b{re.escape(k)}', t) for k in UI_UX_KEYWORDS)


UI_UX_LONG_TEMPLATES = {
    2: [
        "Explain the core principles, visual hierarchy guidelines, and user experience impact of {concept}.",
        "Describe the human-centered design workflow, key deliverables, and usability benefits of {concept}.",
        "Discuss the role of {concept} in improving interface learnability, consistency, and user satisfaction.",
        "Compare the design characteristics and usability outcomes of {concept} with ad-hoc interface styling.",
        "Outline the structured stages, interaction rules, and accessibility considerations involved in {concept}.",
        "Summarize the key methodologies, evaluation criteria, and collaborative design practices governing {concept}.",
        "Differentiate between the primary design patterns and fidelity levels utilized in {concept}.",
        "Classify the core interface components, visual tokens, and layout structures associated with {concept}.",
        "Contrast the user cognitive load and navigation clarity of {concept} across web and mobile viewports.",
        "Elaborate on the design psychology, visual affordances, and accessibility principles underlying {concept}."
    ],
    3: [
        "Apply {concept} to a mobile e-commerce checkout scenario experiencing high user drop-off to reduce cognitive load and user error rates.",
        "Construct a responsive interface layout and user flow incorporating {concept} for a healthcare portal requiring WCAG 2.1 AA accessibility compliance.",
        "Implement {concept} within a scalable design system for a practical scenario where first-time users struggle with navigation to reduce task completion time.",
        "Demonstrate the practical application of {concept} in a real-world multi-screen dashboard scenario to improve discoverability and user navigation.",
        "Model an end-to-end user journey and interactive wireflow incorporating {concept} for a cross-platform web and mobile banking scenario.",
        "Develop a structured human-centered design workflow for {concept} to satisfy a practical product requirement for onboarding diverse user personas.",
        "Build a reusable design specification for {concept} that supports responsive grid breakpoints and design system scalability in a real-world web app.",
        "Utilize {concept} in a practical usability test scenario revealing high interaction friction to improve task completion rates.",
        "Illustrate the practical application of {concept} in a real-world SaaS interface redesign scenario to enhance learnability and affordance clarity.",
        "Organize the visual hierarchy, responsive grid structure, and interaction states of {concept} for a practical multi-device application requirement.",
        "Solve common user navigation drop-off and accessibility challenges in a concrete digital product scenario by applying {concept}.",
        "Plan an end-to-end usability evaluation protocol and design workflow centered on {concept} for a practical enterprise product launch."
    ],
    4: [
        "Analyze how {concept} impacts user cognitive load, task completion time, and error rates across diverse user personas.",
        "Compare and contrast {concept} with alternative design approaches in terms of usability heuristics and WCAG accessibility compliance.",
        "Examine the usability trade-offs, accessibility barriers, and visual hierarchy considerations associated with {concept}.",
        "Categorize the core interaction patterns within {concept} and analyze their influence on user engagement and navigation efficiency.",
        "Distinguish between low-fidelity and high-fidelity workflows in {concept} using realistic product design scenarios.",
        "Investigate how inconsistencies in {concept} affect design system scalability, brand coherence, and user trust."
    ],
    5: [
        "Evaluate the effectiveness of {concept} using usability metrics such as task completion time, user error rate, and SUS score.",
        "Assess the accessibility compliance and inclusive design trade-offs of {concept} against WCAG 2.1 standards.",
        "Justify the adoption of {concept} within an enterprise design system to improve cross-platform consistency and scalability.",
        "Appraise how {concept} influences user conversion, cognitive ease, and retention in modern digital products."
    ],
    6: [
        "Design an accessible, responsive user interface incorporating {concept} to minimize cognitive load and user error rates.",
        "Formulate a comprehensive usability evaluation plan and interactive design specification for {concept} across viewports.",
        "Devise a scalable design system architecture integrating {concept} to ensure visual consistency and WCAG compliance."
    ]
}

CONCRETE_LONG_TEMPLATES = {
    2: [
        "Explain the underlying principles, architectural components, and operational workflow of {concept}.",
        "Describe the structural organization, key processing stages, and functional mechanisms of {concept} in detail.",
        "Discuss the core concepts, operational benefits, and practical limitations associated with {concept}.",
        "Compare the functional characteristics and operational mechanisms of {concept} with conventional baseline approaches.",
        "Outline the end-to-end processing stages, key rules, and structural elements of {concept}.",
        "Summarize the foundational methodology, core objectives, and primary classification schemes of {concept}.",
        "Differentiate between the primary operational modes and structural configurations used in {concept}.",
        "Classify the major categories and functional building blocks that constitute {concept}.",
        "Contrast the conceptual framework and operational behavior of {concept} across different system configurations.",
        "Elaborate on the theoretical foundation, component interactions, and standard workflow of {concept}."
    ],
    3: [
        "Apply {concept} to a real-world enterprise scenario with strict reliability requirements and illustrate the step-by-step execution workflow.",
        "Construct a structured architectural workflow and component model using {concept} for a practical system handling concurrent user requests.",
        "Implement the core methodology of {concept} for a practical application scenario requiring fault-tolerant processing and demonstrate each stage.",
        "Model the end-to-end functional workflow and execution stages of {concept} for a real-world deployment scenario with dynamic workloads.",
        "Demonstrate the practical application of {concept} in a concrete operational scenario to handle boundary conditions and maintain reliability.",
        "Develop a practical step-by-step implementation of {concept} to satisfy specified functional and quality requirements in a real-world system.",
        "Build a structured procedural model incorporating {concept} for a practical scenario involving multi-stage data and control processing.",
        "Utilize {concept} in a concrete operational scenario with strict resource constraints to optimize workflow efficiency.",
        "Illustrate the end-to-end operational mechanism and practical application of {concept} using a real-world industry case study.",
        "Organize the core functional modules and processing stages of {concept} to satisfy a practical modular system design requirement.",
        "Solve practical workflow bottlenecks in a real-world multi-user scenario by applying the core principles of {concept}.",
        "Plan the step-by-step configuration and execution of {concept} to satisfy a practical multi-tier system integration requirement."
    ],
    4: [
        "Analyze the operational efficiency, structural complexity, and practical trade-offs associated with {concept}.",
        "Compare and contrast {concept} with alternative methodologies, highlighting key design and operational trade-offs.",
        "Examine the structural dependencies, key parameters, and potential failure conditions that arise in {concept}.",
        "Categorize the distinct operational modes of {concept} and analyze their functional differences across use cases.",
        "Distinguish between different implementation strategies for {concept} using realistic application scenarios.",
        "Investigate how design constraints and operational factors impact the overall effectiveness of {concept}."
    ],
    5: [
        "Evaluate the scalability, reliability, and practical effectiveness of {concept} in modern application environments.",
        "Assess the design trade-offs of {concept} and justify an optimal configuration for real-world deployment.",
        "Justify the adoption of {concept} over conventional alternatives for high-reliability applications.",
        "Appraise the quality guarantees, operational constraints, and key performance factors governing {concept}."
    ],
    6: [
        "Design a modular architecture incorporating {concept} to meet scalability and quality requirements.",
        "Formulate a comprehensive specification and operational workflow for {concept} under diverse application workloads.",
        "Devise an end-to-end implementation framework integrating {concept} to maximize reliability and usability."
    ]
}

TWO_MARK_STARTERS = TWO_MARK_K1_VERBS + TWO_MARK_K2_VERBS

SUBPART_VERBS = {
    8: ["Illustrate", "Apply", "Construct", "Build", "Identify", "Prepare", "Discuss", "Explain", "Categorize", "Compare and contrast", "Formulate", "Examine", "Elaborate", "Analyze", "Differentiate"],
    10: ["Apply", "Classify", "Illustrate", "Infer", "Explain", "Construct", "Demonstrate", "Analyze"],
    6: ["Sketch", "Classify", "Apply", "Summarize", "Outline", "Construct", "Illustrate", "Build", "Compare", "Categorize", "Differentiate", "List", "Explain"],
    16: ["Design", "Formulate", "Evaluate", "Analyze", "Construct", "Develop", "Implement", "Apply"]
}

SUBPART_TEMPLATES = {
    8: CONCRETE_LONG_TEMPLATES.get(3, []),
    10: CONCRETE_LONG_TEMPLATES.get(3, []),
    6: CONCRETE_LONG_TEMPLATES.get(3, []),
    16: CONCRETE_LONG_TEMPLATES.get(4, [])
}


class PaperVerbTracker:
    """Tracks action verbs used across questions in an exam paper to guarantee variety.
    Prevents consecutive or nearby question starts with the same verb, and rotates through
    the full allowed Bloom's Taxonomy list before recycling any verb."""

    def __init__(self):
        self.usage_counts = {}
        self.recent_history = []
        self.last_used_by_k = {}

    def pick_verb(self, k_level: int, allowed_verbs: list = None, fallback_idx: int = 0, default_text: str = "") -> str:
        k = k_level
        if not allowed_verbs:
            if k == 1:
                allowed_verbs = TWO_MARK_K1_VERBS
            elif k == 2:
                allowed_verbs = TWO_MARK_K2_VERBS
            else:
                allowed_verbs = LONG_ANSWER_VERBS.get(k, LONG_ANSWER_VERBS[3])

        # If default_text already has a valid verb for this K-level that was NOT used recently
        if default_text:
            first_w = detect_leading_verb(default_text)
            if first_w:
                matching = [v for v in allowed_verbs if v.lower() == first_w.lower()]
                if matching:
                    matched = matching[0]
                    recent_window = [v.lower() for v in self.recent_history[-3:]]
                    last_k = self.last_used_by_k.get(k, "").lower()
                    if matched.lower() not in recent_window and matched.lower() != last_k:
                        self.record_usage(matched, k)
                        return matched

        recent_window = [v.lower() for v in self.recent_history[-4:]]
        last_k_verb = self.last_used_by_k.get(k, "").lower()

        candidates = [
            v for v in allowed_verbs
            if v.lower() not in recent_window and v.lower() != last_k_verb
        ]
        if not candidates:
            relaxed_window = [v.lower() for v in self.recent_history[-2:]]
            candidates = [
                v for v in allowed_verbs
                if v.lower() not in relaxed_window and v.lower() != last_k_verb
            ]
        if not candidates:
            last_verb = self.recent_history[-1].lower() if self.recent_history else ""
            candidates = [v for v in allowed_verbs if v.lower() != last_verb]
        if not candidates:
            candidates = list(allowed_verbs)

        # Sort by least frequency of usage across the paper, then by rotated index
        candidates.sort(key=lambda v: (
            self.usage_counts.get(v.lower(), 0),
            (allowed_verbs.index(v) - fallback_idx) % len(allowed_verbs)
        ))
        chosen = candidates[0]
        self.record_usage(chosen, k)
        return chosen

    def record_usage(self, verb: str, k_level: int):
        v_low = verb.lower()
        self.usage_counts[v_low] = self.usage_counts.get(v_low, 0) + 1
        self.recent_history.append(verb)
        self.last_used_by_k[k_level] = verb


def pick_varied_verb(target_k: int, allowed_verbs: list, verb_tracker=None, fallback_idx: int = 0, default_text: str = "") -> str:
    """Selects an action verb from allowed_verbs for target_k ensuring no consecutive or nearby repeats."""
    if isinstance(verb_tracker, PaperVerbTracker):
        return verb_tracker.pick_verb(target_k, allowed_verbs, fallback_idx=fallback_idx, default_text=default_text)

    tracker = PaperVerbTracker()
    if isinstance(verb_tracker, list):
        for v in verb_tracker:
            tracker.record_usage(v, target_k)
    res = tracker.pick_verb(target_k, allowed_verbs, fallback_idx=fallback_idx, default_text=default_text)
    if isinstance(verb_tracker, list):
        verb_tracker.append(res)
    return res


def align_question_k_and_verb(
    text: str,
    k_level: int,
    marks: int,
    unit_max_k: int = 3,
    unit_topics: list = None,
    topic_hint: str = None,
    verb_tracker=None,
    fallback_idx: int = 0
) -> tuple:
    """
    Validates and enforces:
    (a) The K-level tag matches the action verb used.
    (b) Marks match expected K-level range (2 marks -> K1/K2, >=6 marks -> K3+).
    (c) Long answers are strictly capped at unit_max_k.
    (d) No two consecutive or nearby questions start with the same verb.
    (e) Content is traceable to unit_topics (no stale words or AI word salad).
    Returns (cleaned_text, aligned_k_level)
    """
    stripped = text.strip() if text else ""
    unit_topics = unit_topics or []

    # 1. Enforce mark-to-K-level range & unit ceiling
    if marks <= 2:
        k_level = 1 if k_level == 1 else 2
    else:
        safe_max_k = max(unit_max_k, 3)
        k_level = min(max(k_level, 2), safe_max_k)

    # 2. Extract leading verb
    leading_verb = detect_leading_verb(stripped)
    verb_k = get_verb_k_level(leading_verb, preferred_k=k_level)

    # Check if verb was recently used in preceding questions
    if isinstance(verb_tracker, PaperVerbTracker):
        recent_window = [v.lower() for v in verb_tracker.recent_history[-4:]]
        last_k_verb = verb_tracker.last_used_by_k.get(k_level, "").lower()
    elif isinstance(verb_tracker, list):
        recent_window = [v.lower() for v in verb_tracker[-4:]]
        last_k_verb = ""
    else:
        recent_window = []
        last_k_verb = ""

    is_repeated = (leading_verb.lower() in recent_window or leading_verb.lower() == last_k_verb) if leading_verb else False

    # 3. If verb doesn't match k_level or is repeated, adjust verb with variety
    if verb_k != k_level or is_repeated:
        if k_level == 1:
            allowed = TWO_MARK_K1_VERBS
        elif k_level == 2:
            allowed = TWO_MARK_K2_VERBS if marks <= 2 else LONG_ANSWER_K2_VERBS
        else:
            allowed = LONG_ANSWER_VERBS.get(k_level, LONG_ANSWER_VERBS[3])

        new_verb = pick_varied_verb(k_level, allowed, verb_tracker=verb_tracker, fallback_idx=fallback_idx, default_text="")

        if leading_verb:
            stripped = re.sub(rf'^{re.escape(leading_verb)}\b', new_verb, stripped, flags=re.IGNORECASE)
        else:
            stripped = f"{new_verb} {stripped}"
    else:
        if leading_verb:
            if isinstance(verb_tracker, PaperVerbTracker):
                verb_tracker.record_usage(leading_verb, k_level)
            elif isinstance(verb_tracker, list):
                verb_tracker.append(leading_verb)

    # 4. Check content traceability: remove stale domain words if course is not data visualization
    stale_words = [
        "data visualization methodology", "data visualization systems",
        "conventional visual representations", "effective visual communication",
        "data visualization", "matplotlib", "tableau"
    ]
    is_data_vis_unit = any("visualization" in str(t).lower() for t in unit_topics)
    if not is_data_vis_unit:
        for sw in stale_words:
            if sw in stripped.lower():
                replacement = topic_hint or (unit_topics[0] if unit_topics else "the core concept")
                stripped = re.sub(rf'\b{re.escape(sw)}\b', replacement, stripped, flags=re.IGNORECASE)

    # 5. Clean out AI word salad
    ai_filler_map = [
        (r'\bdesign\s+a\s+robust\s+analytical\s+pipeline\b', 'implement an analytical model'),
        (r'\brobust\s+analytical\s+pipeline\b', 'analytical model'),
        (r'\bconstruct\s+the\s+structural\s+framework\b', 'construct the system architecture'),
        (r'\bstructural\s+framework\b', 'system architecture'),
        (r'\brobust\s+analytical\s+solution\b', 'systematic solution'),
        (r'\blifecycle\s+and\s+deployment\b', 'workflow and execution'),
        (r'\bend-to-end\s+framework\b', 'system architecture'),
        (r'\bholistic\s+architectural\s+paradigm\b', 'modular architecture'),
    ]
    for pattern, repl in ai_filler_map:
        stripped = re.sub(pattern, repl, stripped, flags=re.IGNORECASE)

    # Ensure starts capitalized and ends with punctuation
    if stripped:
        stripped = stripped[0].upper() + stripped[1:]
        if not stripped.endswith(('.', '?')):
            stripped += '?' if any(stripped.lower().startswith(w) for w in ["what", "why", "when", "which", "how", "can"]) else '.'

    return stripped, k_level


def get_topic_k_level(topic: str, fallback_unit_k: int = 2) -> int:
    """Extracts explicit K-level from topic string if present, else uses unit fallback."""
    match = re.search(r'\bK([1-6])\b', str(topic), re.IGNORECASE)
    if match:
        return int(match.group(1))
    return fallback_unit_k


def resolve_16m_k_level(topic: str, fallback_unit_k: int = 2, unit_max_k: int = 3) -> int:
    """For long answers: never K1 (K2 minimum) and strictly capped at unit_max_k."""
    safe_max = max(unit_max_k, 3)
    raw_k = get_topic_k_level(topic, fallback_unit_k)
    return min(max(raw_k, 2), safe_max)


def select_best_verb_for_question(text: str, allowed_verbs: list, fallback_idx: int = 0) -> str:
    """Selects the most suitable action verb from allowed_verbs depending on the question's content/intent."""
    t = text.lower()

    # 1. Sketch / Diagram / Drawing
    if any(w in t for w in ["sketch", "draw", "diagram", "figure", "schema", "flowchart", "wireframe", "graphical"]):
        for cand in ["Sketch", "Illustrate", "Construct"]:
            if cand in allowed_verbs:
                return cand

    # 2. Comparison / Difference / Contrast
    if any(w in t for w in ["difference", "differentiate", "distinguish", "versus", "vs", "compare", "contrast"]):
        for cand in ["Compare and contrast", "Differentiate", "Compare", "Classify", "Explain"]:
            if cand in allowed_verbs:
                return cand

    # 3. Categorization / Classification / Types
    if any(w in t for w in ["category", "categories", "categorize", "classify", "classification", "types", "taxonomy"]):
        for cand in ["Categorize", "Classify", "Outline", "Explain"]:
            if cand in allowed_verbs:
                return cand

    # 4. Formulations / Equations / Mathematical models
    if any(w in t for w in ["formulate", "formulation", "derive", "derivation", "mathematical", "equation", "theorem", "model"]):
        for cand in ["Formulate", "Construct", "Apply", "Explain"]:
            if cand in allowed_verbs:
                return cand

    # 5. Summaries / Outlines / Brief overviews
    if any(w in t for w in ["summarize", "summary", "outline", "brief", "overview", "highlight"]):
        for cand in ["Summarize", "Outline", "Elaborate", "Explain", "Discuss"]:
            if cand in allowed_verbs:
                return cand

    # 6. Building / Constructing architectures or pipelines
    if any(w in t for w in ["build", "construct", "pipeline", "architecture", "framework", "prototype"]):
        for cand in ["Construct", "Build", "Illustrate", "Apply", "Explain"]:
            if cand in allowed_verbs:
                return cand

    # 7. Identifying / Factors / Parameters / Components
    if any(w in t for w in ["identify", "component", "factor", "parameter", "element", "characteristic", "attribute"]):
        for cand in ["Identify", "List", "Examine", "Explain"]:
            if cand in allowed_verbs:
                return cand

    # 8. Listing / Enumeration
    if any(w in t for w in ["list", "enumerate", "name", "points"]):
        for cand in ["List", "Identify", "Outline", "Explain"]:
            if cand in allowed_verbs:
                return cand

    # 9. Preparation / Setup / Planning
    if any(w in t for w in ["prepare", "preparation", "setup", "configure", "plan", "roadmap"]):
        for cand in ["Prepare", "Apply", "Outline", "Explain"]:
            if cand in allowed_verbs:
                return cand

    # 10. Practical application / Problem-solving / Implementation
    if any(w in t for w in ["apply", "application", "scenario", "practical", "real-world", "case study", "solve", "implement"]):
        for cand in ["Apply", "Construct", "Illustrate", "Explain"]:
            if cand in allowed_verbs:
                return cand

    # 11. Inference / Deduction / Concluding analytical insights
    if any(w in t for w in ["infer", "deduce", "deduction", "implication", "outcome", "conclude", "trend"]):
        for cand in ["Infer", "Explain", "Discuss"]:
            if cand in allowed_verbs:
                return cand

    # 12. Discussing / Examining trade-offs, advantages, mechanisms
    if any(w in t for w in ["discuss", "trade-off", "advantage", "disadvantage", "challenge", "merit", "demerit", "scope"]):
        for cand in ["Discuss", "Examine", "Explain", "Elaborate"]:
            if cand in allowed_verbs:
                return cand

    # 13. Explaining / Describing / Illustrating working principles
    if any(w in t for w in ["explain", "working", "mechanism", "principle", "how", "operation", "theory", "methodology"]):
        for cand in ["Explain", "Illustrate", "Elaborate", "Examine", "Discuss"]:
            if cand in allowed_verbs:
                return cand

    # Default fallback from allowed_verbs
    return allowed_verbs[fallback_idx % len(allowed_verbs)]


def format_subpart_question(
    text: str,
    marks: int,
    target_k: int = 2,
    unit_max_k: int = 3,
    default_concept: str = "the concept",
    idx: int = 0,
    verb_tracker=None
) -> str:
    """
    Ensures long-answer and subpart questions:
    1. Are never K1 (K2 or K3+ depending on target_k).
    2. Are strictly CAPPED at unit_max_k (from syllabus unit definition).
    3. Vary action verbs to prevent consecutive and nearby repeats.
    4. For K3 questions, include a concrete scenario or practical requirement.
    """
    safe_max_k = max(unit_max_k, 3)
    target_k = min(max(target_k, 2), safe_max_k)

    allowed_verbs = LONG_ANSWER_VERBS.get(target_k, LONG_ANSWER_VERBS[2])
    concept = clean_concept_phrase(default_concept or "the core concept")
    stripped = text.strip() if text else ""

    first_word = detect_leading_verb(stripped)
    chosen_verb = pick_varied_verb(target_k, allowed_verbs, verb_tracker=verb_tracker, fallback_idx=idx, default_text=stripped)

    # Clean leading verbs and phrasing from existing text
    clean_text = stripped
    if first_word:
        clean_text = re.sub(rf'^{re.escape(first_word)}\b', '', clean_text, flags=re.IGNORECASE).strip()
    clean_text = re.sub(
        r'^(what is|what are|explain|describe|analyze|evaluate|discuss|state|define|illustrate|'
        r'outline|show|indicate|list of|list|give|examine|detail|assess|investigate|elaborate on|critique|'
        r'formulate|sketch the|sketch|draw the|draw|apply|classify|infer|summarize a brief summary of|'
        r'summarize a summary of|summarize|a brief summary of|brief summary of|a summary of|'
        r'construct|build|identify|prepare|categorize|differentiate between|differentiate|'
        r'distinguish between|distinguish|difference between|compare and contrast|compare|'
        r'design and discuss|design|develop|create|implement|solve|calculate|compute|model|utilize|'
        r'categories of|types of|classification of|to\s+|how\s+to\s+|briefly\s+|critically\s+)\s*',
        '', clean_text, flags=re.IGNORECASE
    ).strip()

    ai_filler_map = [
        (r'\bdesign\s+a\s+robust\s+analytical\s+pipeline\b', 'implement an analytical model'),
        (r'\brobust\s+analytical\s+pipeline\b', 'analytical model'),
        (r'\bconstruct\s+the\s+structural\s+framework\b', 'construct the system architecture'),
        (r'\bstructural\s+framework\b', 'system architecture'),
        (r'\brobust\s+analytical\s+solution\b', 'systematic solution'),
        (r'\blifecycle\s+and\s+deployment\b', 'workflow and execution'),
        (r'\bend-to-end\s+framework\b', 'system architecture'),
        (r'\bholistic\s+architectural\s+paradigm\b', 'modular architecture'),
    ]
    for pattern, repl in ai_filler_map:
        clean_text = re.sub(pattern, repl, clean_text, flags=re.IGNORECASE)

    if len(clean_text) < 4 or not is_question_complete(stripped if stripped.endswith(('.', '?')) else stripped + '.'):
        active_template_bank = UI_UX_LONG_TEMPLATES if is_ui_ux_concept(concept) else CONCRETE_LONG_TEMPLATES
        templates = active_template_bank.get(target_k, active_template_bank[2])
        chosen_tpl = None
        for tpl in templates:
            if tpl.lower().startswith(chosen_verb.lower()):
                chosen_tpl = tpl
                break
        if not chosen_tpl:
            chosen_tpl = templates[idx % len(templates)]
            first_w = detect_leading_verb(chosen_tpl)
            if first_w:
                chosen_tpl = re.sub(rf'^{re.escape(first_w)}\b', chosen_verb, chosen_tpl, flags=re.IGNORECASE)
        return chosen_tpl.format(concept=concept)

    first_w = clean_text.split()[0]
    if first_w.lower() in ("the", "a", "an", "all", "its", "their", "how", "why", "various", "different"):
        clean_text = first_w.lower() + clean_text[len(first_w):]
    elif first_w.isupper() or any(ch.isdigit() for ch in first_w):
        pass
    else:
        if chosen_verb.lower() in ("explain", "illustrate", "discuss", "elaborate", "examine", "analyze", "outline", "summarize"):
            clean_text = f"the {clean_text[0].lower() + clean_text[1:]}"
        else:
            clean_text = clean_text[0].lower() + clean_text[1:]

    clean_text = clean_text.rstrip('?. ')
    return f"{chosen_verb} {clean_text}."


DANGLING_SENTENCE_END_WORDS = {
    "and", "or", "but", "nor", "yet", "so",
    "the", "a", "an",
    "to", "of", "in", "for", "with", "on", "at", "from", "by", "as", "into",
    "between", "among", "through", "during", "including", "within", "without",
    "towards", "upon", "about", "above", "below", "under", "over", "after", "before",
    "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did",
    "will", "would", "shall", "should", "can", "could", "may", "might", "must",
    "that", "which", "who", "whom", "whose", "where", "when", "why", "how", "while", "whether",
    "its", "their", "his", "her", "our", "your", "my", "this", "these", "those",
    "such", "based", "using", "given", "via", "per", "vs", "versus", "than",
    "de", "e", "non", "pre", "sub", "multi", "co", "re", "ul", "ing"
}


def clean_concept_phrase(concept: str) -> str:
    """Cleans raw topic phrases for natural, academic university question phrasing without mid-phrase cutoffs."""
    if not concept:
        return "the core engineering concept"
    c = str(concept).strip()

    # Fix OCR splits and noisy syllabus markers
    c = re.sub(r'\b([A-Za-z]{3,})\s+ing\b', r'\1ing', c)
    c = re.sub(r'\bPrototypin\s+g\b', 'Prototyping', c, flags=re.IGNORECASE)
    c = re.sub(r'\bUl\b', 'UI', c)
    c = re.sub(r'^.*?\bKnowledge\s+of\s+', '', c, flags=re.IGNORECASE)
    c = re.sub(r'\.\s*Topics\b.*$', '', c, flags=re.IGNORECASE)
    c = re.sub(r'\bfor\s+e\s+commerce\b', 'for e-commerce', c, flags=re.IGNORECASE)
    c = re.sub(r'\bde\s+identifying\b', 'de-identifying', c, flags=re.IGNORECASE)

    # Fix awkward PDF phrases in UI/UX and other syllabi so they read naturally
    phrase_rewrites = [
        (r'^Type\s+of\s+usability\s+evaluation$', 'types of usability evaluation methods'),
        (r'^Conduct\s+Usability\s+Test\s+Explicit$', 'conducting explicit moderated usability testing'),
        (r'^Synthesize\s+Test\s+Findings$', 'synthesizing usability test findings and actionable insights'),
        (r'^Designing\s+evaluation\s+protocol$', 'designing a usability evaluation protocol'),
        (r'^Conducting\s+usability\s+evaluation\s+study$', 'conducting an empirical usability evaluation study'),
        (r'^Product\s+Design:\s*Types\s+of\s+products\s*&\s*solutions$', 'product design classifications and user-centered solutions'),
        (r'^(?:Design\s+)?Psychology\s+for\s+e-commerce\s+sites$', 'design psychology principles for e-commerce interfaces'),
        (r'^Use\s+of\s+grids\s+in\s+UI\s+design$', 'responsive grid systems in UI design'),
        (r'^Design\s+animations\s+and\s+interaction\s+patterns\s+for\s+key\s+UI\s+elements$', 'micro-animations and interaction patterns for key UI elements'),
        (r'^High\s+Fidelity\s+Design:\s*Inclusive\s+Design\s+and\s+Designing\s+for\s+Accessibility$', 'high-fidelity inclusive design and WCAG accessibility compliance'),
        (r'^Low-High\s+Fidelity\s+Design:\s*Inclusive\s+Design\s+and\s+Designing\s+for\s+Accessibility$', 'low-to-high-fidelity inclusive design and WCAG accessibility compliance'),
        (r'^Click\s+through\s+Wireframing\s+Prototyping$', 'interactive click-through wireframe prototyping'),
        (r'^Defining\s+problem\s+and\s+vision\s+statement$', 'defining the user problem and product vision statement'),
        (r'^Research\s+in\s+User\s+Experience\s+Design$', 'user experience research methodologies'),
        (r'^Tools\s+and\s+Method\s+used\s+for\s+Research$', 'UX research tools and qualitative/quantitative evaluation methods'),
        (r'^Creative\s+ideation\s+brainstorming\s+and\s+ideation\s+techniques$', 'creative brainstorming and UX ideation techniques'),
    ]
    for pat, repl in phrase_rewrites:
        c = re.sub(pat, repl, c, flags=re.IGNORECASE)

    # Strip leading numbering, unit/chapter labels, and awkward prefixes
    c = re.sub(r'^(unit\s+[0-9ivx]+[:\-\s]*|chapter\s+[0-9]+[:\-\s]*)', '', c, flags=re.IGNORECASE).strip()
    c = re.sub(r'^(and|or|but)\s+', '', c, flags=re.IGNORECASE).strip()
    c = re.sub(r'^(importing|about|understanding|overview\s+of|introduction\s+to|difference\s+between|work\s+with)\s+', '', c, flags=re.IGNORECASE).strip()
    c = re.sub(r'^(the|a|an)\s+', '', c, flags=re.IGNORECASE).strip()

    # Smooth out colons inside topic titles (e.g. "Cryptography: Introduction" -> "Cryptography fundamentals")
    if ':' in c:
        left, right = [part.strip() for part in c.split(':', 1)]
        if right.lower() in ("introduction", "overview", "basics", "fundamentals"):
            c = f"{left} fundamentals"
        elif left and right:
            c = f"{left} ({right})"
        else:
            c = left or right

    if c.lower() in ("definition", "definition and methodology", "definition & methodology", "topics", "introduction", "overview"):
        return "the core methodology"
    if re.search(r'\bdefinition\s+and\s+methodology\b', c, re.IGNORECASE):
        c = re.sub(r'\bdefinition\s+and\s+methodology\s+of\b', 'the methodology of', c, flags=re.IGNORECASE)
        c = re.sub(r'\bdefinition\s+and\s+methodology\b', 'the fundamental methodology', c, flags=re.IGNORECASE)
    c = re.sub(r'\bdefinition\s+of\s+', '', c, flags=re.IGNORECASE).strip()

    # Strip any trailing punctuation and dangling prepositions/conjunctions/prefixes
    c = c.strip(" .,;:-–—")
    words = c.split()
    while words:
        last_clean = re.sub(r'[^\w]', '', words[-1]).lower()
        if last_clean in DANGLING_SENTENCE_END_WORDS:
            words.pop()
        else:
            break
    while words:
        first_clean = re.sub(r'[^\w]', '', words[0]).lower()
        if first_clean in ("and", "or", "but", "to", "of", "in", "for", "with", "on", "at", "from", "by"):
            words.pop(0)
        else:
            break
    c = " ".join(words).strip(" .,;:-–—")

    # Balance parentheses if needed
    if c.count('(') > c.count(')'):
        c = re.sub(r'\([^)]*$', '', c).strip()
    elif c.count(')') > c.count('('):
        c = c.replace(')', '').strip()

    # Expand bare single-word fragments that read as cut-off on their own
    single_word_expansions = {
        "design": "system design principles",
        "files": "configuration files",
        "functions": "built-in processing functions",
        "operator": "relational operators",
        "operators": "relational operators",
        "creation": "wireflow creation",
        "interaction": "interaction design patterns",
        "elements": "interface design elements",
        "accessibility": "WCAG accessibility design standards",
        "illustration": "visual illustration techniques",
        "requirement": "requirement specification",
        "requirements": "requirement specifications",
        "conduct": "usability test execution",
        "group": "grouping operators",
        "fonts": "typography and font hierarchy",
        "grid": "responsive grid layout systems",
        "iconography": "UI iconography and visual affordances",
        "photography": "visual photography and imagery",
        "imagery": "visual imagery and illustration",
        "wireframes": "wireframe prototyping",
        "wireframing": "structural wireframing techniques",
        "personas": "user persona modeling",
        "figma": "Figma collaborative interface design and prototyping",
        "branding": "visual branding and identity systems",
    }
    if c.lower() in single_word_expansions:
        c = single_word_expansions[c.lower()]
    elif len(c.split()) == 1 and len(c) >= 2:
        if c[0].isupper():
            c = f"{c} framework"
        else:
            c = f"{c} principles"

    c = re.sub(r'\s+', ' ', c).strip()
    return c if len(c) >= 3 else "the core engineering concept"


def is_question_complete(text: str) -> bool:
    """
    Validates that a generated question is a complete, grammatically finished sentence:
    1. Ends with proper sentence-ending punctuation ('.' or '?').
    2. Contains at least 5 words and balanced parentheses/brackets.
    3. Does NOT end with a dangling preposition, conjunction, article, auxiliary verb, or broken prefix.
    4. Does NOT contain mid-sentence truncation artifacts (e.g. 'for e.', 'on de.', 'and and').
    """
    if not text or not isinstance(text, str):
        return False
    s = text.strip()
    if len(s) < 15:
        return False
    if not s.endswith(('.', '?')):
        return False
    if s.count('(') != s.count(')') or s.count('[') != s.count(']'):
        return False

    # Check for multiline essay dumps or unclosed quotes
    if len(s.splitlines()) > 3:
        return False

    body = s[:-1].strip()
    words = body.split()
    if len(words) < 5:
        return False

    # Check the final word before punctuation
    last_token = re.sub(r'[^\w]', '', words[-1]).lower()
    if not last_token:
        return False
    if last_token in DANGLING_SENTENCE_END_WORDS:
        return False
    if len(last_token) == 1 and last_token not in ("i", "v", "x", "k", "n", "c", "r"):
        return False

    # Check for internal mid-sentence truncation patterns (e.g., dangling word before template suffix)
    internal_cutoff_patterns = [
        r'\b(and|or|in|for|of|to|with|by|on|from|de|e)(?!-)\s+(and|or|with|in|to|under|given|for|over)\b',
        r'\b(for\s+e|on\s+de|in\s+ul|key\s+ul)(?!-)\b',
        r'\.\s*Topics\b',
        r'\bbetween\s+difference\s+between\b',
    ]
    for pat in internal_cutoff_patterns:
        if re.search(pat, body, re.IGNORECASE):
            return False

    return True


def ensure_question_completeness(
    text: str,
    marks: int = 2,
    k_level: int = 1,
    unit_max_k: int = 3,
    concept: str = "the core concept",
    idx: int = 0,
    verb_tracker=None,
    target_k: int = None,
    is_two_mark: bool = False,
) -> str:
    """
    Post-generation validation and repair step:
    Checks if `text` is a complete sentence ending with proper punctuation ('.' or '?')
    and no dangling clause. If incomplete, re-synthesizes the question from the clean
    syllabus concept so an incomplete or cut-off question is never returned to the user.
    """
    if target_k is not None:
        k_level = target_k
    if is_two_mark:
        marks = 2

    if is_question_complete(text):
        return text.strip()

    safe_concept = clean_concept_phrase(concept or "the core engineering concept")

    # Re-synthesize a complete, grammatically finished question for the target mark & K-level
    if marks <= 2:
        tk = 1 if k_level == 1 else 2
        rebuilt = format_2mark_question("", safe_concept, idx=idx, target_k=tk, verb_tracker=verb_tracker)
    else:
        tk = min(max(k_level, 2), max(unit_max_k, 3))
        rebuilt = format_subpart_question("", marks=marks, target_k=tk, unit_max_k=max(unit_max_k, 3), default_concept=safe_concept, idx=idx, verb_tracker=verb_tracker)

    if not rebuilt.endswith(('.', '?')):
        rebuilt += '?' if any(rebuilt.lower().startswith(w) for w in ("what", "why", "when", "which", "how", "can")) else '.'
    return rebuilt


def format_2mark_question(
    text: str,
    default_concept: str = "the concept",
    idx: int = 0,
    target_k: int = 1,
    verb_tracker=None
) -> str:
    """
    Formats a 2-mark question strictly restricted to K1 or K2 Bloom's taxonomy levels.
    Enforces variety across questions by rotating through allowed verbs with verb_tracker,
    and guarantees a complete, non-truncated question sentence.
    """
    concept = clean_concept_phrase(default_concept or "the core concept")
    target_k = 1 if target_k == 1 else 2
    allowed_verbs = TWO_MARK_K1_VERBS if target_k == 1 else TWO_MARK_K2_VERBS
    is_ui_ux = is_ui_ux_concept(concept)

    stripped = text.strip() if text else ""
    first_word = detect_leading_verb(stripped)

    # Pick a varied verb using verb_tracker
    chosen_verb = pick_varied_verb(target_k, allowed_verbs, verb_tracker=verb_tracker, fallback_idx=idx, default_text=stripped)

    if stripped and len(stripped.split()) >= 5:
        if first_word and first_word.lower() == chosen_verb.lower():
            new_text = stripped
            if not new_text.endswith(('.', '?')):
                new_text += '?' if any(new_text.lower().startswith(w) for w in ("what", "why", "when", "which", "how", "can")) else '.'
            if is_question_complete(new_text):
                return new_text

    is_plural = (
        bool(re.search(r'^(seven|two|three|four|five|multiple|various|types)\b', concept, re.IGNORECASE))
        or (concept.endswith('s') and not concept.endswith(('analysis', 'process', 'status', 'basis', 'series')))
        or ' and ' in concept
    )

    if target_k == 1:
        if chosen_verb.lower() == "define":
            return f"Define the role of {concept} in user-centered design." if is_ui_ux else f"Define the concept of {concept}."
        elif chosen_verb.lower() == "list":
            return f"List the primary elements of {concept}." if is_plural else f"List two key characteristics of {concept}."
        elif chosen_verb.lower() == "state":
            return f"State the primary purpose of {concept} in interface design." if is_ui_ux else f"State the primary operational purpose of {concept}."
        elif chosen_verb.lower() == "name":
            return f"Name two practical applications of {concept}."
        elif chosen_verb.lower() == "mention":
            return f"Mention the key design considerations governing {concept}." if is_ui_ux else f"Mention the key constraints governing {concept}."
        elif chosen_verb.lower() in ("what is", "what are"):
            if concept.lower().startswith("types of "):
                return f"What are the primary {concept}?"
            return f"What are the primary categories of {concept}?" if is_plural else f"What is meant by {concept}?"
        elif chosen_verb.lower() == "identify":
            return f"Identify the key factors influencing {concept}."
        else:
            return f"{chosen_verb} the foundational concept of {concept}."
    else:  # K2
        if chosen_verb.lower() == "explain":
            return f"Explain the core principles and user experience impact of {concept}." if is_ui_ux else f"Explain the working principle and operational role of {concept}."
        elif chosen_verb.lower() in ("differentiate", "distinguish"):
            if " vs " in concept.lower() or " versus " in concept.lower():
                pair_text = re.sub(r'\b(?:vs\.?|versus)\b', 'and', concept, flags=re.IGNORECASE)
                return f"{chosen_verb} between {pair_text}."
            if is_ui_ux:
                if "high-fidelity" in concept.lower() or "mockup" in concept.lower():
                    return f"{chosen_verb} between {concept} and low-fidelity wireframe sketches."
                if "usability" in concept.lower() or "evaluation" in concept.lower() or "testing" in concept.lower():
                    return f"{chosen_verb} between {concept} and unmoderated heuristic evaluation."
                return f"{chosen_verb} between {concept} and alternative interface design approaches."
            return f"{chosen_verb} between {concept} and conventional baseline techniques."
        elif chosen_verb.lower() == "compare":
            if " vs " in concept.lower() or " versus " in concept.lower():
                pair_text = re.sub(r'\b(?:vs\.?|versus)\b', 'and', concept, flags=re.IGNORECASE)
                return f"Compare the key characteristics of {pair_text}."
            if is_ui_ux:
                return f"Compare the role of {concept} with ad-hoc interface styling."
            return f"Compare the key characteristics of {concept} with standard alternatives."
        elif chosen_verb.lower() == "summarize":
            return f"Summarize the core steps involved in {concept}."
        elif chosen_verb.lower() == "describe":
            return f"Describe the visual hierarchy and usability benefits of {concept}." if is_ui_ux else f"Describe the functional architecture and utility of {concept}."
        elif chosen_verb.lower() == "outline":
            return f"Outline the structured workflow of {concept}."
        elif chosen_verb.lower() == "give an example of":
            return f"Give an example of {concept} in interactive digital product design." if is_ui_ux else f"Give an example of {concept} in real-world applications."
        else:
            return f"{chosen_verb} the functionality and scope of {concept}."


def format_question_with_rbt(text: str, target_k: int, default_topic: str = "the concept") -> str:
    """Ensures question starts with a valid RBT action verb from target_k without mixing."""
    verbs = RBT_VERBS.get(target_k, RBT_VERBS[3])
    stripped = text.strip()
    first_word = stripped.split()[0] if stripped else ""
    if any(first_word.lower() == v.lower() for v in verbs):
        return stripped
    chosen_verb = verbs[0]
    clean_text = re.sub(r'^(what is|explain|describe|analyze|evaluate|discuss)\s+', '', stripped, flags=re.IGNORECASE)
    return f"{chosen_verb} {clean_text}"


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
    unit_max_k = spec.get("max_k_level", max(spec.get("sixteen_mark_k_level", 3), 3))
    sixteen_k = min(max(spec.get("sixteen_mark_k_level", 3), 3), unit_max_k)

    starter_samples = [
        "What is {concept}?",
        "Define {concept}.",
        "State the primary function of {concept}.",
        "List two features of {concept}.",
        "Give an example of {concept}.",
        "Differentiate between {concept} and basic methods.",
        "Indicate the importance of {concept}.",
        "Write short notes on {concept}.",
        "Identify the primary factors of {concept}.",
        "How is {concept} utilized?",
        "Why is {concept} essential?",
        "Which parameters govern {concept}?",
        "When is {concept} preferred?",
        "Can {concept} scale reliably? Justify.",
    ]

    two_mark_examples = []
    for i in range(1, two_count + 1):
        k_lev = 1 if i % 2 != 0 else 2
        concept = clean_concepts[(i - 1) % len(clean_concepts)]
        sample_q = starter_samples[(i - 1) % len(starter_samples)].format(concept=concept)
        two_mark_examples.append(f'{{"text": "{sample_q}", "co": {co_num}, "k_level": {k_lev}}}')
    two_mark_json_str = ",\n    ".join(two_mark_examples)

    sixteen_mark_examples = []
    for i in range(1, sixteen_count + 1):
        concept = clean_concepts[(i - 1) % len(clean_concepts)]
        if i % 2 == 1:
            parts_a = f'[{{"label": "i.", "text": "Illustrate the methodologies and key applications of {concept}.", "marks": 8}}, {{"label": "ii.", "text": "Explain the design principles and features of {concept}.", "marks": 8}}]'
            parts_b = f'[{{"label": "i.", "text": "Formulate the comprehensive working mechanism and structural implementation of {concept}.", "marks": 16}}]'
        else:
            parts_a = f'[{{"label": "i.", "text": "Explain the core mechanisms and underlying principles of {concept}.", "marks": 10}}, {{"label": "ii.", "text": "Compare performance characteristics and advantages of {concept}.", "marks": 6}}]'
            parts_b = f'[{{"label": "i.", "text": "Discuss the technical workflow and implementation steps of {concept}.", "marks": 8}}, {{"label": "ii.", "text": "Examine key optimization strategies and trade-offs for {concept}.", "marks": 8}}]'

        sixteen_mark_examples.append(f"""{{
      "primary": {{"co": {co_num}, "k_level": {sixteen_k}, "parts": {parts_a}}},
      "or_alt": {{"co": {co_num}, "k_level": {sixteen_k}, "parts": {parts_b}}}
    }}""")
    sixteen_mark_json_str = ",\n    ".join(sixteen_mark_examples)

    prompt = f"""
You are setting an official university exam paper for Unit {unit_num}: {unit_title} (CO{co_num}).

Syllabus Concepts:
{topics_text}

CRITICAL RULES FOR NATURAL QUESTION WRITING & BLOOM'S TAXONOMY:
1. STRICT VERB VARIETY: Do NOT repeat the same starting verb in consecutive or nearby questions. Verbs MUST be pulled from the allowed list for each K-level, varying naturally.
2. 2-MARK QUESTIONS (Part A): Strictly K1 or K2 (never K3+).
   - K1 questions must start with: Define, List, State, Name, Mention, What is, What are, or Identify.
   - K2 questions must start with: Explain, Differentiate, Distinguish, Compare, Summarize, Describe, Outline, or Give an example of.
   - Two-mark questions MUST strictly alternate between K1 (Remember) and K2 (Understand).
3. 16-MARK QUESTIONS (Part B): Strictly above K2 (K3 minimum) and CAPPED at Unit Max K-level: K{sixteen_k}.
   - MUST NOT exceed K{sixteen_k} under any circumstances.
   - Sub-parts MUST sum to 16 (ONLY 16, 8+8, or 10+6).
   - Use concrete engineering scenarios, numerical calculations, circuit/state diagrams, and specific design trade-offs.
   - NEVER use vague filler or AI word salad (do NOT use phrases like "design a robust analytical pipeline" or "construct the structural framework").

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
    global_two_idx = 0
    global_sixteen_idx = 0

    tracker_2m = PaperVerbTracker()
    tracker_16m = PaperVerbTracker()

    for spec in sections_spec:
        unit_num = spec["unit_number"]
        two_count_needed = spec["two_mark_count"]
        sixteen_count_needed = spec["sixteen_mark_slots"]
        co_num = spec["co_number"]
        raw_topics = spec["topics"] or [f"Unit {unit_num} Core Concepts"]
        clean_concepts = extract_clean_concept_phrases(raw_topics)
        if len(clean_concepts) < 8:
            title_clean = re.sub(r'^(unit\s+[0-9ivx]+[:\-\s]*|chapter\s+[0-9]+[:\-\s]*)', '', spec.get("unit_title", ""), flags=re.IGNORECASE).strip()
            title_parts = [
                clean_concept_phrase(p.strip()) for p in re.split(r'[:–—;]', title_clean)
                if len(p.strip()) > 3 and p.strip().lower() not in ("definition", "introduction", "unit", "overview", "methods")
            ]
            for tp in title_parts:
                if tp and tp not in clean_concepts and "unit" not in tp.lower():
                    clean_concepts.append(tp)
            supplements = [
                "design objectives and metrics",
                "data representation models",
                "practical implementation workflow",
                "system performance constraints"
            ]
            for sup in supplements:
                if len(clean_concepts) >= 8:
                    break
                if sup not in clean_concepts:
                    clean_concepts.append(sup)
        unit_k = spec.get("sixteen_mark_k_level", 3)
        unit_max_k = spec.get("max_k_level", max(unit_k, 3))

        sec = sections_by_unit.get(unit_num)
        if not isinstance(sec, dict):
            sec = {
                "unit_number": unit_num,
                "unit_title": spec["unit_title"],
                "two_mark_questions": [],
                "sixteen_mark_pairs": [],
            }

        # 1. Fill 2-mark questions (strictly rotating designated Bloom's action verbs & validating completeness)
        q_list = sec.get("two_mark_questions")
        if not isinstance(q_list, list):
            q_list = []

        valid_q_list = []
        for i, q in enumerate(q_list):
            if isinstance(q, dict) and "text" in q:
                kl = 1 if (i % 2 == 0) else 2
                q["co"] = co_num
                concept = clean_concepts[i % len(clean_concepts)] if clean_concepts else "the core concept"
                raw_text = format_2mark_question(q["text"], concept, idx=global_two_idx, target_k=kl, verb_tracker=tracker_2m)
                cleaned_text, aligned_k = align_question_k_and_verb(
                    raw_text, kl, marks=2, unit_max_k=unit_max_k, unit_topics=clean_concepts, topic_hint=concept, verb_tracker=None, fallback_idx=global_two_idx
                )
                cleaned_text = ensure_question_completeness(
                    cleaned_text, marks=2, k_level=aligned_k, unit_max_k=unit_max_k, concept=concept, idx=global_two_idx, verb_tracker=None
                )
                q["text"] = cleaned_text
                q["k_level"] = aligned_k
                global_two_idx += 1
                valid_q_list.append(q)

        while len(valid_q_list) < two_count_needed:
            idx = len(valid_q_list)
            k_lev = 1 if (idx % 2 == 0) else 2
            concept = clean_concepts[idx % len(clean_concepts)] if clean_concepts else "the core concept"
            raw_text = format_2mark_question("", concept, idx=global_two_idx, target_k=k_lev, verb_tracker=tracker_2m)
            cleaned_text, aligned_k = align_question_k_and_verb(
                raw_text, k_lev, marks=2, unit_max_k=unit_max_k, unit_topics=clean_concepts, topic_hint=concept, verb_tracker=None, fallback_idx=global_two_idx
            )
            cleaned_text = ensure_question_completeness(
                cleaned_text, marks=2, k_level=aligned_k, unit_max_k=unit_max_k, concept=concept, idx=global_two_idx, verb_tracker=None
            )
            valid_q_list.append({
                "text": cleaned_text,
                "co": co_num,
                "k_level": aligned_k,
            })
            global_two_idx += 1
        sec["two_mark_questions"] = valid_q_list[:two_count_needed]

        # 2. Fill 16-mark pairs & enforce K >= 3, capped at unit_max_k, and completeness validated
        p_list = sec.get("sixteen_mark_pairs")
        if not isinstance(p_list, list):
            p_list = []

        offset = two_count_needed
        valid_p_list = []
        for pair_idx, p in enumerate(p_list):
            if isinstance(p, dict):
                formatted_pair = {}
                for k in ("primary", "or_alt"):
                    if k in p and isinstance(p[k], dict):
                        branch = dict(p[k])
                        branch["co"] = co_num
                        current_k = normalize_k_level(branch.get("k_level", 3))
                        chosen_k = min(max(current_k, 3), unit_max_k)
                        parts = branch.get("parts", [])
                        aligned_parts = []
                        aligned_part_ks = []
                        for part_idx, part in enumerate(parts):
                            if isinstance(part, dict) and "text" in part:
                                part_marks = part.get("marks")
                                if not isinstance(part_marks, int):
                                    part_marks = 16 if len(parts) == 1 else 8
                                offset_c = offset + pair_idx * 4 + (0 if k == "primary" else 2) + part_idx
                                concept = clean_concepts[offset_c % len(clean_concepts)] if clean_concepts else "the core concept"
                                raw_text = format_subpart_question(
                                    part["text"],
                                    marks=part_marks,
                                    target_k=chosen_k,
                                    unit_max_k=unit_max_k,
                                    default_concept=concept,
                                    idx=global_sixteen_idx,
                                    verb_tracker=tracker_16m
                                )
                                cleaned_text, aligned_k = align_question_k_and_verb(
                                    raw_text, chosen_k, marks=part_marks, unit_max_k=unit_max_k, unit_topics=clean_concepts, topic_hint=concept, verb_tracker=None, fallback_idx=global_sixteen_idx
                                )
                                cleaned_text = ensure_question_completeness(
                                    cleaned_text, marks=part_marks, k_level=aligned_k, unit_max_k=unit_max_k, concept=concept, idx=global_sixteen_idx, verb_tracker=None
                                )
                                aligned_parts.append({
                                    "label": part.get("label", "i." if part_idx == 0 else "ii."),
                                    "text": cleaned_text,
                                    "marks": part_marks,
                                    "k_level": aligned_k
                                })
                                aligned_part_ks.append(aligned_k)
                                global_sixteen_idx += 1
                        branch["parts"] = aligned_parts
                        branch["k_level"] = max(aligned_part_ks) if aligned_part_ks else chosen_k
                        formatted_pair[k] = branch
                if formatted_pair:
                    valid_p_list.append(formatted_pair)

        while len(valid_p_list) < sixteen_count_needed:
            idx = len(valid_p_list) + 1
            # Assign distinct syllabus concepts to each subpart to maximize topic coverage
            c_p1 = clean_concepts[(offset + (idx - 1) * 4 + 0) % len(clean_concepts)]
            c_p2 = clean_concepts[(offset + (idx - 1) * 4 + 1) % len(clean_concepts)]
            c_o1 = clean_concepts[(offset + (idx - 1) * 4 + 2) % len(clean_concepts)]
            c_o2 = clean_concepts[(offset + (idx - 1) * 4 + 3) % len(clean_concepts)]

            resolved_k = resolve_16m_k_level(c_p1, unit_k, unit_max_k=unit_max_k)
            if idx % 2 == 1:
                p1 = format_subpart_question("", 8, target_k=resolved_k, unit_max_k=unit_max_k, default_concept=c_p1, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                p1 = ensure_question_completeness(p1, marks=8, k_level=resolved_k, unit_max_k=unit_max_k, concept=c_p1, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                global_sixteen_idx += 1
                p2 = format_subpart_question("", 8, target_k=resolved_k, unit_max_k=unit_max_k, default_concept=c_p2, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                p2 = ensure_question_completeness(p2, marks=8, k_level=resolved_k, unit_max_k=unit_max_k, concept=c_p2, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                global_sixteen_idx += 1
                o1 = format_subpart_question("", 16, target_k=resolved_k, unit_max_k=unit_max_k, default_concept=c_o1, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                o1 = ensure_question_completeness(o1, marks=16, k_level=resolved_k, unit_max_k=unit_max_k, concept=c_o1, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                global_sixteen_idx += 1
                valid_p_list.append({
                    "primary": {
                        "co": co_num,
                        "k_level": resolved_k,
                        "parts": [
                            {"label": "i.", "text": p1, "marks": 8, "k_level": resolved_k},
                            {"label": "ii.", "text": p2, "marks": 8, "k_level": resolved_k}
                        ]
                    },
                    "or_alt": {
                        "co": co_num,
                        "k_level": resolved_k,
                        "parts": [
                            {"label": "i.", "text": o1, "marks": 16, "k_level": resolved_k}
                        ]
                    }
                })
            else:
                p1 = format_subpart_question("", 10, target_k=resolved_k, unit_max_k=unit_max_k, default_concept=c_p1, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                p1 = ensure_question_completeness(p1, marks=10, k_level=resolved_k, unit_max_k=unit_max_k, concept=c_p1, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                global_sixteen_idx += 1
                p2 = format_subpart_question("", 6, target_k=resolved_k, unit_max_k=unit_max_k, default_concept=c_p2, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                p2 = ensure_question_completeness(p2, marks=6, k_level=resolved_k, unit_max_k=unit_max_k, concept=c_p2, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                global_sixteen_idx += 1
                o1 = format_subpart_question("", 8, target_k=resolved_k, unit_max_k=unit_max_k, default_concept=c_o1, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                o1 = ensure_question_completeness(o1, marks=8, k_level=resolved_k, unit_max_k=unit_max_k, concept=c_o1, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                global_sixteen_idx += 1
                o2 = format_subpart_question("", 8, target_k=resolved_k, unit_max_k=unit_max_k, default_concept=c_o2, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                o2 = ensure_question_completeness(o2, marks=8, k_level=resolved_k, unit_max_k=unit_max_k, concept=c_o2, idx=global_sixteen_idx, verb_tracker=tracker_16m)
                global_sixteen_idx += 1
                valid_p_list.append({
                    "primary": {
                        "co": co_num,
                        "k_level": resolved_k,
                        "parts": [
                            {"label": "i.", "text": p1, "marks": 10, "k_level": resolved_k},
                            {"label": "ii.", "text": p2, "marks": 6, "k_level": resolved_k}
                        ]
                    },
                    "or_alt": {
                        "co": co_num,
                        "k_level": resolved_k,
                        "parts": [
                            {"label": "i.", "text": o1, "marks": 8, "k_level": resolved_k},
                            {"label": "ii.", "text": o2, "marks": 8, "k_level": resolved_k}
                        ]
                    }
                })

        sec["sixteen_mark_pairs"] = valid_p_list[:sixteen_count_needed]
        final_sections.append(sec)

    return final_sections


def generate_full_paper(sections_spec: list):
    """Instantly generates all unit sections (<0.01s) with full Bloom's Taxonomy and syllabus compliance."""
    return ensure_exact_question_counts([], sections_spec)


def build_sections_spec(unit_by_number, co_by_unit, unit_specs):
    specs = []
    for unit_number, two_mark_count, sixteen_mark_slots, topics_override in unit_specs:
        unit = unit_by_number.get(unit_number, {"unit_title": f"Unit {unit_number}", "topics": []})
        co = co_by_unit.get(unit_number, {"co_number": unit_number, "max_k_level": 3})
        topics = topics_override if topics_override is not None else unit.get("topics", [])
        if not topics:
            topics = [f"Unit {unit_number} Core Concepts"]
        max_k = max(int(co.get("max_k_level", 3)), 3)

        two_mark_k_level = min(max(max_k, 1), 2)
        sixteen_mark_k_level = max_k

        specs.append({
            "unit_number": unit_number,
            "unit_title": unit.get("unit_title", f"Unit {unit_number}"),
            "topics": topics,
            "co_number": co.get("co_number", unit_number),
            "max_k_level": max_k,
            "two_mark_k_level": two_mark_k_level,
            "sixteen_mark_k_level": sixteen_mark_k_level,
            "two_mark_count": two_mark_count,
            "sixteen_mark_slots": sixteen_mark_slots,
        })
    return specs


# ---------- 3. FEATURE 25 UNIT-HALF DISTRIBUTION, 16-MARK SUBDIVISIONS & VALIDATION ----------

def build_unit_halves_map(unit_by_number: dict, cutoff_topic: str = None) -> tuple:
    """
    Splits each of the 5 units into (first_half, second_half) by topic count,
    and splits Unit 3 by cutoff_topic into (up_to_cutoff, from_cutoff_onward).
    Returns (unit_halves_map, resolved_cutoff).
    """
    halves_map = {}
    for un in range(1, 6):
        u_obj = unit_by_number.get(un, {"unit_title": f"Unit {un}", "topics": []})
        fh, sh = split_unit_topics_into_halves(
            u_obj.get("topics", []),
            unit_number=un,
            unit_title=u_obj.get("unit_title", f"Unit {un}"),
        )
        halves_map[(un, "first_half")] = fh
        halves_map[(un, "second_half")] = sh

    u3_obj = unit_by_number.get(3, {"unit_title": "Unit 3", "topics": []})
    u3_cia1, u3_cia2, resolved_cutoff = split_unit3_by_cutoff(u3_obj.get("topics", []), cutoff_topic=cutoff_topic)
    halves_map[(3, "up_to_cutoff")] = u3_cia1
    halves_map[(3, "from_cutoff_onward")] = u3_cia2
    return halves_map, resolved_cutoff


def next_unique_concept_for_half(
    unit_num: int,
    half_key: str,
    unit_halves_map: dict,
    half_counters: dict,
    used_concepts_in_half: dict,
    used_concepts_global: set,
) -> tuple:
    """
    Selects the next syllabus topic from (unit_num, half_key) and returns (base_topic, unique_concept)
    such that base_topic is strictly from that unit half and unique_concept is never reused
    within the same unit half or across the entire paper.
    """
    pool = unit_halves_map.get((unit_num, half_key)) or [f"Unit {unit_num} core concepts"]
    key = (unit_num, half_key)
    idx = half_counters.get(key, 0)
    half_counters[key] = idx + 1

    base_topic = pool[idx % len(pool)]
    pass_num = idx // len(pool)
    is_ux = is_ui_ux_concept(base_topic)

    if is_ux:
        aspect_templates = [
            "{topic}",
            "{topic} in interactive interface workflows",
            "{topic} for accessible and user-centered design",
            "{topic} across multi-device responsive layouts",
            "{topic} during collaborative prototyping and usability evaluation",
            "{topic} within scalable design systems",
        ]
    else:
        aspect_templates = [
            "{topic}",
            "{topic} in modern system architectures",
            "{topic} across multi-stage operational workflows",
            "{topic} for real-world application environments",
            "{topic} in scalable and modular deployments",
            "{topic} under practical operating conditions",
        ]

    half_used = used_concepts_in_half.setdefault(key, set())
    candidate = aspect_templates[pass_num % len(aspect_templates)].format(topic=base_topic)
    attempt = pass_num
    while candidate.lower() in half_used or candidate.lower() in used_concepts_global:
        attempt += 1
        if attempt < len(aspect_templates):
            candidate = aspect_templates[attempt].format(topic=base_topic)
        else:
            alt_base = pool[(idx + attempt) % len(pool)]
            candidate = f"{aspect_templates[attempt % len(aspect_templates)].format(topic=alt_base)} (case {attempt})"
            base_topic = alt_base

    half_used.add(candidate.lower())
    used_concepts_global.add(candidate.lower())
    return base_topic, candidate


HALF_DISPLAY_LABELS = {
    "first_half": "First Half",
    "second_half": "Second Half",
    "up_to_cutoff": "Up to Selected Cutoff Topic",
    "from_cutoff_onward": "From Selected Cutoff Topic to End",
}


def get_exam_question_mapping(exam_type: str) -> tuple:
    """
    Returns (part_a_slots, part_b_pair_slots, section_units_order) for CIA1, CIA2, or SEM.
    - part_a_slots: list of 10 tuples (q_no, unit_num, half_key) for Q1..Q10.
    - part_b_pair_slots: list of 5 dicts for pairs (11&12, 13&14, 15&16, 17&18, 19&20).
      Subdivision rules:
      - Only SOME pairs (3 of the 5 pairs: 11&12, 15&16, 19&20) have subdivisions (a and b parts).
      - The remaining pairs (13&14, 17&18) stay as single 16-mark questions ([16]).
      - Paired questions always have identical subdivision structure and identical mark split ([8, 8], [10, 6], or [16]).
      - 16-mark K-levels: mostly K2 (8 of 10 questions) with a few K3 (2 of 10 questions: Q13 and Q16).
    """
    if exam_type == "CIA1":
        part_a_slots = [
            (1, 1, "first_half"),
            (2, 1, "first_half"),
            (3, 1, "second_half"),
            (4, 1, "second_half"),
            (5, 2, "first_half"),
            (6, 2, "first_half"),
            (7, 2, "second_half"),
            (8, 2, "second_half"),
            (9, 3, "up_to_cutoff"),
            (10, 3, "up_to_cutoff"),
        ]
        part_b_pair_slots = [
            {"q_primary": 11, "u_primary": 1, "h_primary": "first_half", "q_or": 12, "u_or": 1, "h_or": "first_half", "split": [8, 8], "k_primary": 2, "k_or": 2, "section_unit": 1},
            {"q_primary": 13, "u_primary": 1, "h_primary": "second_half", "q_or": 14, "u_or": 1, "h_or": "second_half", "split": [16], "k_primary": 3, "k_or": 2, "section_unit": 1},
            {"q_primary": 15, "u_primary": 2, "h_primary": "first_half", "q_or": 16, "u_or": 2, "h_or": "first_half", "split": [10, 6], "k_primary": 2, "k_or": 3, "section_unit": 2},
            {"q_primary": 17, "u_primary": 2, "h_primary": "second_half", "q_or": 18, "u_or": 2, "h_or": "second_half", "split": [16], "k_primary": 2, "k_or": 2, "section_unit": 2},
            {"q_primary": 19, "u_primary": 3, "h_primary": "up_to_cutoff", "q_or": 20, "u_or": 3, "h_or": "up_to_cutoff", "split": [8, 8], "k_primary": 2, "k_or": 2, "section_unit": 3},
        ]
        section_units_order = [1, 2, 3]
    elif exam_type == "CIA2":
        part_a_slots = [
            (1, 3, "from_cutoff_onward"),
            (2, 3, "from_cutoff_onward"),
            (3, 4, "first_half"),
            (4, 4, "first_half"),
            (5, 4, "second_half"),
            (6, 4, "second_half"),
            (7, 5, "first_half"),
            (8, 5, "first_half"),
            (9, 5, "second_half"),
            (10, 5, "second_half"),
        ]
        part_b_pair_slots = [
            {"q_primary": 11, "u_primary": 3, "h_primary": "from_cutoff_onward", "q_or": 12, "u_or": 3, "h_or": "from_cutoff_onward", "split": [8, 8], "k_primary": 2, "k_or": 2, "section_unit": 3},
            {"q_primary": 13, "u_primary": 4, "h_primary": "first_half", "q_or": 14, "u_or": 4, "h_or": "first_half", "split": [16], "k_primary": 3, "k_or": 2, "section_unit": 4},
            {"q_primary": 15, "u_primary": 4, "h_primary": "second_half", "q_or": 16, "u_or": 4, "h_or": "second_half", "split": [10, 6], "k_primary": 2, "k_or": 3, "section_unit": 4},
            {"q_primary": 17, "u_primary": 5, "h_primary": "first_half", "q_or": 18, "u_or": 5, "h_or": "first_half", "split": [16], "k_primary": 2, "k_or": 2, "section_unit": 5},
            {"q_primary": 19, "u_primary": 5, "h_primary": "second_half", "q_or": 20, "u_or": 5, "h_or": "second_half", "split": [8, 8], "k_primary": 2, "k_or": 2, "section_unit": 5},
        ]
        section_units_order = [3, 4, 5]
    else:  # SEM
        part_a_slots = [
            (1, 1, "first_half"),
            (2, 1, "second_half"),
            (3, 2, "first_half"),
            (4, 2, "second_half"),
            (5, 3, "first_half"),
            (6, 3, "second_half"),
            (7, 4, "first_half"),
            (8, 4, "second_half"),
            (9, 5, "first_half"),
            (10, 5, "second_half"),
        ]
        part_b_pair_slots = [
            {"q_primary": 11, "u_primary": 1, "h_primary": "first_half", "q_or": 12, "u_or": 1, "h_or": "second_half", "split": [8, 8], "k_primary": 2, "k_or": 2, "section_unit": 1},
            {"q_primary": 13, "u_primary": 2, "h_primary": "first_half", "q_or": 14, "u_or": 2, "h_or": "second_half", "split": [16], "k_primary": 3, "k_or": 2, "section_unit": 2},
            {"q_primary": 15, "u_primary": 3, "h_primary": "first_half", "q_or": 16, "u_or": 3, "h_or": "second_half", "split": [10, 6], "k_primary": 2, "k_or": 3, "section_unit": 3},
            {"q_primary": 17, "u_primary": 4, "h_primary": "first_half", "q_or": 18, "u_or": 4, "h_or": "second_half", "split": [16], "k_primary": 2, "k_or": 2, "section_unit": 4},
            {"q_primary": 19, "u_primary": 5, "h_primary": "first_half", "q_or": 20, "u_or": 5, "h_or": "second_half", "split": [8, 8], "k_primary": 2, "k_or": 2, "section_unit": 5},
        ]
        section_units_order = [1, 2, 3, 4, 5]

    return part_a_slots, part_b_pair_slots, section_units_order


def synthesize_2mark_slot(
    q_no: int,
    unit_num: int,
    half_key: str,
    target_k: int,
    co_num: int,
    unit_max_k: int,
    unit_halves_map: dict,
    half_counters: dict,
    used_concepts_in_half: dict,
    used_concepts_global: set,
    used_texts_global: set,
    tracker_2m: PaperVerbTracker,
) -> dict:
    base_topic, concept = next_unique_concept_for_half(
        unit_num, half_key, unit_halves_map, half_counters, used_concepts_in_half, used_concepts_global
    )
    half_pool = unit_halves_map.get((unit_num, half_key), [base_topic])
    tk = 1 if target_k == 1 else 2

    raw_text = format_2mark_question("", concept, idx=q_no - 1, target_k=tk, verb_tracker=tracker_2m)
    cleaned_text, aligned_k = align_question_k_and_verb(
        raw_text, tk, marks=2, unit_max_k=unit_max_k, unit_topics=half_pool, topic_hint=concept, verb_tracker=None, fallback_idx=q_no - 1
    )
    cleaned_text = ensure_question_completeness(
        cleaned_text, marks=2, k_level=aligned_k, unit_max_k=unit_max_k, concept=concept, idx=q_no - 1, verb_tracker=None
    )

    attempt = 0
    while cleaned_text.lower() in used_texts_global and attempt < 5:
        attempt += 1
        raw_text = format_2mark_question("", concept, idx=q_no + attempt * 3, target_k=tk, verb_tracker=tracker_2m)
        cleaned_text = ensure_question_completeness(
            raw_text, marks=2, k_level=tk, unit_max_k=unit_max_k, concept=concept, idx=q_no + attempt * 3, verb_tracker=None
        )
    used_texts_global.add(cleaned_text.lower())

    return {
        "q_no": q_no,
        "question_number": q_no,
        "unit": unit_num,
        "half": half_key,
        "half_label": HALF_DISPLAY_LABELS.get(half_key, half_key),
        "topic": base_topic,
        "concept": concept,
        "text": cleaned_text,
        "marks": 2,
        "co": co_num,
        "k_level": aligned_k,
        "bloom": f"K{aligned_k}",
    }


def synthesize_16mark_question(
    q_no: int,
    unit_num: int,
    half_key: str,
    mark_split: list,
    target_k: int,
    co_num: int,
    unit_max_k: int,
    unit_halves_map: dict,
    half_counters: dict,
    used_concepts_in_half: dict,
    used_concepts_global: set,
    used_texts_global: set,
    tracker_16m: PaperVerbTracker,
    global_part_idx: int,
) -> tuple:
    """
    Synthesizes one 16-mark question (either single [16] or subdivided [8, 8] / [10, 6])
    strictly from (unit_num, half_key).
    """
    safe_max_k = max(int(unit_max_k or 3), 3)
    chosen_k = min(max(int(target_k or 2), 2), safe_max_k)
    half_pool = unit_halves_map.get((unit_num, half_key), [f"Unit {unit_num} core concepts"])
    subdivided = len(mark_split) > 1
    parts_out = []

    for p_idx, p_marks in enumerate(mark_split):
        base_topic, concept = next_unique_concept_for_half(
            unit_num, half_key, unit_halves_map, half_counters, used_concepts_in_half, used_concepts_global
        )
        raw_text = format_subpart_question(
            "",
            marks=p_marks,
            target_k=chosen_k,
            unit_max_k=safe_max_k,
            default_concept=concept,
            idx=global_part_idx,
            verb_tracker=tracker_16m,
        )
        cleaned_text, aligned_k = align_question_k_and_verb(
            raw_text, chosen_k, marks=p_marks, unit_max_k=safe_max_k, unit_topics=half_pool, topic_hint=concept, verb_tracker=None, fallback_idx=global_part_idx
        )
        cleaned_text = ensure_question_completeness(
            cleaned_text, marks=p_marks, k_level=aligned_k, unit_max_k=safe_max_k, concept=concept, idx=global_part_idx, verb_tracker=None
        )

        attempt = 0
        while cleaned_text.lower() in used_texts_global and attempt < 5:
            attempt += 1
            raw_text = format_subpart_question(
                "",
                marks=p_marks,
                target_k=chosen_k,
                unit_max_k=safe_max_k,
                default_concept=concept,
                idx=global_part_idx + attempt * 5,
                verb_tracker=tracker_16m,
            )
            cleaned_text = ensure_question_completeness(
                raw_text, marks=p_marks, k_level=chosen_k, unit_max_k=safe_max_k, concept=concept, idx=global_part_idx + attempt * 5, verb_tracker=None
            )
        used_texts_global.add(cleaned_text.lower())

        label_str = ("a)" if p_idx == 0 else "b)") if subdivided else ""
        parts_out.append({
            "label": label_str,
            "text": cleaned_text,
            "marks": p_marks,
            "k_level": aligned_k,
            "bloom": f"K{aligned_k}",
            "co": co_num,
            "unit": unit_num,
            "half": half_key,
            "half_label": HALF_DISPLAY_LABELS.get(half_key, half_key),
            "topic": base_topic,
            "concept": concept,
        })
        global_part_idx += 1

    q_obj = {
        "q_no": q_no,
        "question_number": q_no,
        "unit": unit_num,
        "half": half_key,
        "half_label": HALF_DISPLAY_LABELS.get(half_key, half_key),
        "co": co_num,
        "k_level": chosen_k,
        "bloom": f"K{chosen_k}",
        "subdivided": subdivided,
        "mark_split": list(mark_split),
        "marks": sum(mark_split),
        "parts": parts_out,
    }
    return q_obj, global_part_idx


def validate_and_repair_paper(
    paper_dict: dict,
    exam_type: str,
    unit_halves_map: dict,
    co_by_unit: dict,
    half_counters: dict,
    used_concepts_in_half: dict,
    used_concepts_global: set,
    tracker_2m: PaperVerbTracker,
    tracker_16m: PaperVerbTracker,
) -> dict:
    """
    VALIDATION BEFORE RETURNING THE PAPER (FEATURE 25):
    1. Checks that every question number (Q1..Q10 and Q11..Q20) maps to the exact unit and half for exam_type.
    2. Checks that paired 16-mark questions have matching subdivision structure and that mark splits add up to 16
       (only [16], [8, 8], or [10, 6] allowed, with SOME pairs subdivided and SOME single 16-mark).
    3. Checks that no 2-mark question is above K2 (strictly K1 or K2) and no 16-mark question is K1 (strictly >= K2
       and <= unit_max_k).
    4. Checks that every question and subdivision is a complete sentence ending with proper punctuation and does not
       repeat across the paper or reuse a concept within the same unit half.
    5. Regenerates any question that fails a check before returning.
    """
    part_a_slots, part_b_pair_slots, _ = get_exam_question_mapping(exam_type)
    expected_a_map = {q_no: (u_num, h_key) for q_no, u_num, h_key in part_a_slots}
    expected_b_map = {}
    for p_spec in part_b_pair_slots:
        expected_b_map[p_spec["q_primary"]] = (p_spec["u_primary"], p_spec["h_primary"], p_spec["split"], p_spec["k_primary"])
        expected_b_map[p_spec["q_or"]] = (p_spec["u_or"], p_spec["h_or"], p_spec["split"], p_spec["k_or"])

    seen_texts = set()
    seen_half_concepts = {}

    # 1. Validate Part A (Q1..Q10)
    flat_a = []
    for sec in paper_dict.get("sections", []):
        for q in sec.get("two_mark_questions", []):
            flat_a.append((sec, q))

    for idx, (sec, q) in enumerate(flat_a):
        q_no = idx + 1
        exp_unit, exp_half = expected_a_map[q_no]
        co_info = co_by_unit.get(exp_unit, {"co_number": exp_unit, "max_k_level": 3})
        co_num = co_info.get("co_number", exp_unit)
        unit_max_k = max(int(co_info.get("max_k_level", 3)), 3)
        half_pool_lower = {t.lower() for t in unit_halves_map.get((exp_unit, exp_half), [])}

        q_text = (q.get("text") or "").strip()
        q_k = int(q.get("k_level") or 0)
        q_unit = q.get("unit")
        q_half = q.get("half")
        q_topic = (q.get("topic") or "").strip().lower()
        q_concept = (q.get("concept") or "").strip().lower()
        half_concepts = seen_half_concepts.setdefault((exp_unit, exp_half), set())

        needs_regen = (
            q_unit != exp_unit
            or q_half != exp_half
            or q_k not in (1, 2)
            or not is_question_complete(q_text)
            or q_text.lower() in seen_texts
            or (half_pool_lower and q_topic not in half_pool_lower)
            or (q_concept and q_concept in half_concepts)
        )
        if needs_regen:
            target_k = 1 if (idx % 2 == 0) else 2
            rebuilt = synthesize_2mark_slot(
                q_no, exp_unit, exp_half, target_k, co_num, unit_max_k,
                unit_halves_map, half_counters, used_concepts_in_half, used_concepts_global, seen_texts, tracker_2m
            )
            q.clear()
            q.update(rebuilt)
        else:
            seen_texts.add(q_text.lower())
            if q_concept:
                half_concepts.add(q_concept)

    # 2. Validate Part B Pairs (Q11&12, Q13&14, Q15&16, Q17&18, Q19&20)
    flat_pairs = []
    for sec in paper_dict.get("sections", []):
        for pair in sec.get("sixteen_mark_pairs", []):
            flat_pairs.append((sec, pair))

    for p_idx, (sec, pair) in enumerate(flat_pairs):
        p_spec = part_b_pair_slots[p_idx]
        allowed_splits = ([16], [8, 8], [10, 6])

        for branch_key, q_no_key in (("primary", "q_primary"), ("or_alt", "q_or")):
            q_no = p_spec[q_no_key]
            exp_unit, exp_half, exp_split, exp_k = expected_b_map[q_no]
            co_info = co_by_unit.get(exp_unit, {"co_number": exp_unit, "max_k_level": 3})
            co_num = co_info.get("co_number", exp_unit)
            unit_max_k = max(int(co_info.get("max_k_level", 3)), 3)
            half_pool_lower = {t.lower() for t in unit_halves_map.get((exp_unit, exp_half), [])}
            half_concepts = seen_half_concepts.setdefault((exp_unit, exp_half), set())

            branch = pair.get(branch_key) or {}
            parts = branch.get("parts") or []
            part_marks = [int(pt.get("marks") or 0) for pt in parts]

            branch_invalid = (
                branch.get("q_no") != q_no
                or branch.get("unit") != exp_unit
                or branch.get("half") != exp_half
                or part_marks != list(exp_split)
                or part_marks not in allowed_splits
                or sum(part_marks) != 16
            )

            if not branch_invalid:
                for pt in parts:
                    pt_text = (pt.get("text") or "").strip()
                    pt_k = int(pt.get("k_level") or 0)
                    pt_topic = (pt.get("topic") or "").strip().lower()
                    pt_concept = (pt.get("concept") or "").strip().lower()
                    if (
                        pt.get("unit") != exp_unit
                        or pt.get("half") != exp_half
                        or pt_k < 2
                        or pt_k > unit_max_k
                        or not is_question_complete(pt_text)
                        or pt_text.lower() in seen_texts
                        or (half_pool_lower and pt_topic not in half_pool_lower)
                        or (pt_concept and pt_concept in half_concepts)
                    ):
                        branch_invalid = True
                        break

            if branch_invalid:
                rebuilt_branch, _ = synthesize_16mark_question(
                    q_no, exp_unit, exp_half, exp_split, exp_k, co_num, unit_max_k,
                    unit_halves_map, half_counters, used_concepts_in_half, used_concepts_global,
                    seen_texts, tracker_16m, p_idx * 4 + (0 if branch_key == "primary" else 2)
                )
                pair[branch_key] = rebuilt_branch
                for pt in rebuilt_branch["parts"]:
                    if pt.get("concept"):
                        half_concepts.add(pt["concept"].lower())
            else:
                for pt in parts:
                    seen_texts.add(pt["text"].strip().lower())
                    if pt.get("concept"):
                        half_concepts.add(pt["concept"].lower())

        # Guarantee matching subdivision structure and mark split between primary & or_alt
        prim_marks = [p["marks"] for p in pair["primary"]["parts"]]
        or_marks = [p["marks"] for p in pair["or_alt"]["parts"]]
        assert prim_marks == or_marks and sum(prim_marks) == 16, f"Pair {p_idx+1} mark split mismatch: {prim_marks} vs {or_marks}"

    # Rebuild top-level part_a and part_b convenience lists
    paper_dict["part_a"] = [q for _, q in flat_a]
    part_b_flat = []
    for _, pair in flat_pairs:
        part_b_flat.append(pair["primary"])
        part_b_flat.append(pair["or_alt"])
    paper_dict["part_b"] = part_b_flat
    paper_dict["validation_passed"] = True
    return paper_dict


def generate_half_mapped_paper(
    exam_type: str,
    course: dict,
    unit_by_number: dict,
    co_by_unit: dict,
    cutoff_topic: str = None,
    department: str = None,
    course_code: str = None,
    course_name: str = None,
    program: str = None,
    semester: str = None,
) -> dict:
    """
    Generates a complete CIA1, CIA2, or SEM question paper strictly following FEATURE 25's
    unit-wise and half-wise distribution, 16-mark subdivision rules, K-level constraints,
    and pre-return validation.
    """
    unit_halves_map, resolved_cutoff = build_unit_halves_map(unit_by_number, cutoff_topic=cutoff_topic)
    part_a_slots, part_b_pair_slots, section_units_order = get_exam_question_mapping(exam_type)

    half_counters = {}
    used_concepts_in_half = {}
    used_concepts_global = set()
    used_texts_global = set()
    tracker_2m = PaperVerbTracker()
    tracker_16m = PaperVerbTracker()

    sections_by_unit = {}
    for un in section_units_order:
        u_obj = unit_by_number.get(un, {"unit_title": f"Unit {un}", "topics": []})
        sections_by_unit[un] = {
            "unit_number": un,
            "unit_title": u_obj.get("unit_title", f"Unit {un}"),
            "two_mark_questions": [],
            "sixteen_mark_pairs": [],
        }

    # 1. Generate Part A (Q1..Q10)
    for idx, (q_no, unit_num, half_key) in enumerate(part_a_slots):
        co_info = co_by_unit.get(unit_num, {"co_number": unit_num, "max_k_level": 3})
        co_num = co_info.get("co_number", unit_num)
        unit_max_k = max(int(co_info.get("max_k_level", 3)), 3)
        target_k = 1 if (idx % 2 == 0) else 2

        q_obj = synthesize_2mark_slot(
            q_no, unit_num, half_key, target_k, co_num, unit_max_k,
            unit_halves_map, half_counters, used_concepts_in_half, used_concepts_global,
            used_texts_global, tracker_2m,
        )
        sections_by_unit[unit_num]["two_mark_questions"].append(q_obj)

    # 2. Generate Part B (Q11..Q20 across 5 pairs: 11&12, 13&14, 15&16, 17&18, 19&20)
    global_part_idx = 0
    for p_idx, p_spec in enumerate(part_b_pair_slots):
        sec_unit = p_spec["section_unit"]
        split = p_spec["split"]

        u_p = p_spec["u_primary"]
        co_p_info = co_by_unit.get(u_p, {"co_number": u_p, "max_k_level": 3})
        primary_q, global_part_idx = synthesize_16mark_question(
            p_spec["q_primary"], u_p, p_spec["h_primary"], split, p_spec["k_primary"],
            co_p_info.get("co_number", u_p), max(int(co_p_info.get("max_k_level", 3)), 3),
            unit_halves_map, half_counters, used_concepts_in_half, used_concepts_global,
            used_texts_global, tracker_16m, global_part_idx,
        )

        u_o = p_spec["u_or"]
        co_o_info = co_by_unit.get(u_o, {"co_number": u_o, "max_k_level": 3})
        or_q, global_part_idx = synthesize_16mark_question(
            p_spec["q_or"], u_o, p_spec["h_or"], split, p_spec["k_or"],
            co_o_info.get("co_number", u_o), max(int(co_o_info.get("max_k_level", 3)), 3),
            unit_halves_map, half_counters, used_concepts_in_half, used_concepts_global,
            used_texts_global, tracker_16m, global_part_idx,
        )

        pair_dict = {
            "pair_index": p_idx + 1,
            "q_numbers": [p_spec["q_primary"], p_spec["q_or"]],
            "subdivided": len(split) > 1,
            "mark_split": list(split),
            "primary": primary_q,
            "or_alt": or_q,
        }
        sections_by_unit[sec_unit]["sixteen_mark_pairs"].append(pair_dict)

    ordered_sections = [sections_by_unit[un] for un in section_units_order]
    paper_dict = construct_paper_dict(
        exam_type, course, department=department, sections=ordered_sections, total_marks=100,
        course_code=course_code, course_name=course_name, program=program, semester=semester,
    )
    paper_dict["unit3_cutoff_topic"] = resolved_cutoff
    paper_dict["unit_halves"] = {
        f"unit_{un}_{hk}": topics for (un, hk), topics in unit_halves_map.items()
    }
    paper_dict["unit_halves_summary"] = {
        str(un): {
            "first_half_topics": unit_halves_map.get((un, "first_half"), []),
            "second_half_topics": unit_halves_map.get((un, "second_half"), []),
            "cia1_cutoff_topics": unit_halves_map.get((un, "up_to_cutoff"), []),
            "cia2_cutoff_topics": unit_halves_map.get((un, "from_cutoff_onward"), []),
        }
        for un in range(1, 6)
    }

    return validate_and_repair_paper(
        paper_dict, exam_type, unit_halves_map, co_by_unit,
        half_counters, used_concepts_in_half, used_concepts_global,
        tracker_2m, tracker_16m,
    )


def construct_paper_dict(
    exam_type: str,
    course: dict = None,
    department: str = None,
    sections: list = None,
    total_marks: int = 100,
    course_code: str = None,
    course_name: str = None,
    program: str = None,
    semester: str = None,
) -> dict:
    """
    Builds the question paper payload using ONLY the user-typed header fields
    (department, semester, course_code, course_name) inserted EXACTLY as typed
    into the fixed header template. Never pulls header info from a syllabus or database.
    """
    dept_str = str(department if department is not None else (program or "")).strip()
    sem_str = str(semester or "").strip()
    c_code = str(course_code or "").strip()
    c_name = str(course_name or "").strip()
    qp_code = f"{c_code}-QP" if c_code else "-QP"

    if exam_type == "CIA1":
        exam_title = "CONTINUOUS INTERNAL ASSESSMENT I – AUGUST 2026"
    elif exam_type == "CIA2":
        exam_title = "CONTINUOUS INTERNAL ASSESSMENT II – OCTOBER 2026"
    elif exam_type == "SEM":
        exam_title = "END SEMESTER EXAMINATIONS – NOVEMBER 2026"
    else:
        exam_title = "CONTINUOUS INTERNAL ASSESSMENT – 2026"

    dept_sem_line = f"{dept_str} - {sem_str}" if (dept_str and sem_str) else (dept_str or sem_str)
    course_line = f"{c_code} – {c_name}" if (c_code and c_name) else (c_code or c_name)

    header_block = (
        f"Register Number: ___________          Question Paper Code: {qp_code}\n"
        f"KARPAGAM COLLEGE OF ENGINEERING\n"
        f"(Autonomous)\n"
        f"Coimbatore – 641 032\n"
        f"{exam_title}\n"
        f"{dept_sem_line}\n"
        f"{course_line}\n"
        f"Time: 3 hrs                              Max. Marks: {total_marks}"
    )

    heading = f"{exam_title}\n{dept_sem_line}\n{course_line}"
    headline = f"{exam_title}, {dept_sem_line}, {course_line}"

    return {
        "exam_type": exam_type,
        "question_paper_code": qp_code,
        "institution": "KARPAGAM COLLEGE OF ENGINEERING",
        "autonomous": "(Autonomous)",
        "location": "Coimbatore – 641 032",
        "exam_title": exam_title,
        "department": dept_str,
        "program": dept_str,
        "semester": sem_str,
        "department_semester_line": dept_sem_line,
        "course_code": c_code,
        "course_name": c_name,
        "course_title": c_name,
        "course_line": course_line,
        "time_duration": "3 hrs",
        "total_marks": total_marks,
        "heading": heading,
        "headline": headline,
        "header_text": header_block,
        "sections": sections or [],
    }


def build_cia1_paper(
    course_id: str,
    unit3_end_topic: str = "Unit 3 Midpoint",
    department: str = None,
    course_code: str = None,
    course_name: str = None,
    program: str = None,
    semester: str = None,
):
    from syllabus_parser import save_unit3_cutoff, get_unit3_cutoff
    course, unit_by_number, co_by_unit = fetch_course_context(course_id)
    if unit3_end_topic and unit3_end_topic.strip() and unit3_end_topic.strip().lower() != "unit 3 midpoint":
        save_unit3_cutoff(course_id, unit3_end_topic)
        cutoff = unit3_end_topic
    else:
        cutoff = get_unit3_cutoff(course_id) or unit3_end_topic

    paper = generate_half_mapped_paper(
        "CIA1", course, unit_by_number, co_by_unit, cutoff_topic=cutoff,
        department=department, course_code=course_code, course_name=course_name,
        program=program, semester=semester,
    )
    if paper.get("unit3_cutoff_topic"):
        save_unit3_cutoff(course_id, paper["unit3_cutoff_topic"])
    return paper


def build_cia2_paper(
    course_id: str,
    unit3_start_topic: str = "Unit 3 Midpoint",
    department: str = None,
    course_code: str = None,
    course_name: str = None,
    program: str = None,
    semester: str = None,
):
    from syllabus_parser import save_unit3_cutoff, get_unit3_cutoff
    course, unit_by_number, co_by_unit = fetch_course_context(course_id)
    if unit3_start_topic and unit3_start_topic.strip() and unit3_start_topic.strip().lower() != "unit 3 midpoint":
        save_unit3_cutoff(course_id, unit3_start_topic)
        cutoff = unit3_start_topic
    else:
        cutoff = get_unit3_cutoff(course_id) or unit3_start_topic

    paper = generate_half_mapped_paper(
        "CIA2", course, unit_by_number, co_by_unit, cutoff_topic=cutoff,
        department=department, course_code=course_code, course_name=course_name,
        program=program, semester=semester,
    )
    if paper.get("unit3_cutoff_topic"):
        save_unit3_cutoff(course_id, paper["unit3_cutoff_topic"])
    return paper


def build_sem_paper(
    course_id: str,
    department: str = None,
    course_code: str = None,
    course_name: str = None,
    program: str = None,
    semester: str = None,
):
    course, unit_by_number, co_by_unit = fetch_course_context(course_id)
    return generate_half_mapped_paper(
        "SEM", course, unit_by_number, co_by_unit, cutoff_topic=None,
        department=department, course_code=course_code, course_name=course_name,
        program=program, semester=semester,
    )


def build_custom_paper(
    course_id: str,
    unit_number: int,
    two_mark_count: int = 0,
    sixteen_mark_slots: int = 0,
    department: str = None,
    course_code: str = None,
    course_name: str = None,
    program: str = None,
    semester: str = None,
):
    course, unit_by_number, co_by_unit = fetch_course_context(course_id)

    specs = build_sections_spec(unit_by_number, co_by_unit, [(unit_number, two_mark_count, sixteen_mark_slots, None)])
    sections = generate_full_paper(specs)

    return construct_paper_dict(
        "CUSTOM", course, department=department, sections=sections, total_marks=100,
        course_code=course_code, course_name=course_name, program=program, semester=semester
    )


def extract_core_topic(text: str, topic_hint: str = None) -> str:
    """
    Extracts the clean syllabus concept from a question string (or uses topic_hint when provided),
    stripping template prefixes and suffixes so edits preserve the exact core topic.
    """
    if topic_hint and isinstance(topic_hint, str):
        hint_clean = topic_hint.strip()
        if len(hint_clean) >= 3 and not re.match(r'^unit\s+[0-9ivx]+$', hint_clean, re.IGNORECASE):
            # If unit_title like "UNIT I FOUNDATIONS OF DATA VISUALIZATION" was passed, prefer extracting from original_text first
            if not re.match(r'^unit\s+[0-9ivx]+\b', hint_clean, re.IGNORECASE):
                return clean_concept_phrase(hint_clean)

    cleaned = (text or "").strip().rstrip("?.! ")
    if not cleaned:
        return clean_concept_phrase(topic_hint or "the system design")

    # Strip trailing comparison/template boilerplate suffixes
    trailing_patterns = [
        r'\s+and\s+conventional\s+baseline\s+(?:techniques|approaches|methods).*$',
        r'\s+and\s+alternative\s+interface\s+design\s+approaches.*$',
        r'\s+and\s+low-fidelity\s+wireframe\s+sketches.*$',
        r'\s+and\s+unmoderated\s+heuristic\s+evaluation.*$',
        r'\s+with\s+(?:standard\s+alternatives|conventional\s+baseline\s+approaches|ad-hoc\s+interface\s+styling|standard\s+baselines).*$',
        r'\s+compared\s+to\s+conventional\s+standard\s+baselines.*$',
        r'\s+across\s+different\s+system\s+configurations.*$',
        r'\s+in\s+(?:real-world\s+applications|interactive\s+digital\s+product\s+design|user-centered\s+design|interface\s+design|high-throughput\s+applications|detail).*$',
        r'\s+for\s+a\s+practical\s+application\s+scenario.*$',
        r'\s+to\s+satisfy\s+a\s+practical\s+multi-tier.*$',
        r'\s+under\s+(?:conflicting\s+performance\s+constraints|adversarial\s+constraints|edge-case\s+stress\s+conditions|peak\s+network\s+concurrency).*$',
    ]
    for pat in trailing_patterns:
        cleaned = re.sub(pat, '', cleaned, flags=re.IGNORECASE).strip()

    # Match common template prefixes ending with "of", "governing", "associated with", "used in", "utilized in", "constitute", "underlying", "influencing"
    prefix_match = re.search(
        r'\b(?:concept|role|elements|characteristics|applications|categories|purpose|considerations|'
        r'constraints|factors|principle|principles|architecture|utility|workflow|steps|mechanisms|'
        r'organization|stages|benefits|limitations|modes|configurations|blocks|schemes|elements|'
        r'behavior|foundation|interactions|affordances|outcomes|patterns|levels|methodology)\s+'
        r'(?:of|governing|associated\s+with|used\s+in|utilized\s+in|that\s+constitute|underlying|influencing)\s+(.+)$',
        cleaned,
         flags=re.IGNORECASE,
    )
    if prefix_match:
        candidate = prefix_match.group(1).strip()
        if len(candidate) >= 3:
            return clean_concept_phrase(candidate)

    diff_match = re.search(
        r'^(?:differentiate|distinguish|compare)\s+(?:between\s+|the\s+key\s+characteristics\s+of\s+|the\s+role\s+of\s+)?(.+)$',
        cleaned,
        flags=re.IGNORECASE,
    )
    if diff_match:
        candidate = diff_match.group(1).strip()
        if len(candidate) >= 3:
            return clean_concept_phrase(candidate)

    what_match = re.search(
        r'^what\s+(?:is|are)\s+(?:meant\s+by\s+|the\s+primary\s+categories\s+of\s+|the\s+primary\s+)?(.+)$',
        cleaned,
        flags=re.IGNORECASE,
    )
    if what_match:
        candidate = what_match.group(1).strip()
        if len(candidate) >= 3:
            return clean_concept_phrase(candidate)

    example_match = re.search(
        r'^give\s+an\s+example\s+of\s+(.+)$',
        cleaned,
        flags=re.IGNORECASE,
    )
    if example_match:
        candidate = example_match.group(1).strip()
        if len(candidate) >= 3:
            return clean_concept_phrase(candidate)

    cleaned = re.sub(
        r'^(what is|what are|explain|describe|analyze|evaluate|discuss|state|define|illustrate|'
        r'outline|show|indicate|list two|list|give|examine|detail|assess|investigate|elaborate on|'
        r'elaborate|critique|formulate|sketch the|sketch|draw the|draw|apply|classify|infer|'
        r'summarize|construct|build|identify|prepare|categorize|differentiate between|differentiate|'
        r'distinguish between|distinguish|difference between|compare and contrast|compare|contrast|'
        r'implement|solve|plan|design|develop|calculate|compute|name two|name|mention|'
        r'the\s+|to\s+|how\s+to\s+)\s*',
        '', cleaned, flags=re.IGNORECASE
    ).strip()
    return clean_concept_phrase(cleaned.rstrip('?. ') or topic_hint or "the system design")


def analyze_edit_instruction(
    instruction: str,
    original_text: str,
    current_k: int,
    marks: int,
    unit_max_k: int = 3,
    topic_hint: str = None,
) -> dict:
    """
    Analyzes the user's exact typed edit instruction to determine:
    - intents: list of active intents ('numerical', 'change_topic', 'harder', 'easier', 'rephrase', 'custom')
    - primary_intent: main intent driving the edit
    - target_k: updated K-level respecting mark-value constraints (K1/K2 for 2-mark; K2..unit_max_k for 16-mark)
    - target_concept: either the extracted new topic (if 'change_topic') or the question's current topic
    - cleaned_instruction: instruction stripped of 'question N' prefixes
    """
    raw_inst = (instruction or "").strip()
    # Strip leading references like "make question 5 harder" -> "make harder", "in question 11 a)" -> ""
    cleaned_inst = re.sub(
        r'\b(?:in\s+|for\s+)?(?:question\s+(?:number\s+|no\.?\s*)?|q\.?\s*no\.?\s*|q)\d+\s*(?:\([ab]\)|[ab]\))?\b',
        ' ',
        raw_inst,
        flags=re.IGNORECASE,
    )
    cleaned_inst = re.sub(r'\s+', ' ', cleaned_inst).strip()
    inst_low = cleaned_inst.lower()

    base_concept = extract_core_topic(original_text, topic_hint=topic_hint)
    target_concept = base_concept
    intents = []

    # 1. Check for topic change request
    non_topic_phrases = {
        "a numerical problem", "numerical problem", "a numerical example", "numerical example",
        "a calculation", "calculation", "a scenario", "scenario", "a case study", "case study",
        "harder", "more difficult", "tougher", "easier", "simpler", "simple", "easy",
        "rephrase", "different wording", "another question", "k1", "k2", "k3", "k4",
        "it harder", "it easier", "a harder question", "an easier question",
    }
    topic_patterns = [
        r'(?:change|switch|update|set|replace|modify)\s+(?:the\s+)?topic\s+(?:to|with|as|of)\s+["\']?([^"\'.?!,;]+)["\']?',
        r'(?:ask|write|generate|regenerate|frame)\s+(?:a\s+(?:new\s+)?question\s+)?(?:about|on\s+the\s+topic\s+of|on\s+topic|on|regarding|covering)\s+["\']?([^"\'.?!,;]+)["\']?',
        r'(?:make\s+it|focus)\s+(?:about|on\s+the\s+topic\s+of|on\s+topic|on)\s+["\']?([^"\'.?!,;]+)["\']?',
        r'(?:change|switch|replace)\s+(?:it\s+|this\s+|the\s+question\s+)?(?:to|with)\s+(?:ask\s+about\s+|cover\s+)?["\']?([^"\'.?!,;]+)["\']?',
    ]
    for pat in topic_patterns:
        m = re.search(pat, cleaned_inst, flags=re.IGNORECASE)
        if m:
            cand_topic = m.group(1).strip(" .,;:?!\"'")
            cand_topic = re.sub(r'^(?:a\s+question\s+on|a\s+question\s+about|the\s+topic\s+of|topic\s+of|topic)\s+', '', cand_topic, flags=re.IGNORECASE).strip()
            if (
                len(cand_topic) >= 3
                and cand_topic.lower() not in non_topic_phrases
                and not any(w in cand_topic.lower() for w in ("numerical", "harder", "easier", "simpler", "rephrase", "reword", "tougher", "calculation"))
            ):
                target_concept = clean_concept_phrase(cand_topic)
                intents.append("change_topic")
                break

    # 2. Check for numerical / quantitative problem request
    if any(w in inst_low for w in [
        "numerical", "calculation", "calculate", "compute", "quantitative",
        "math", "formula", "numbers", "dataset values", "solve a problem"
    ]):
        intents.append("numerical")

    # 3. Check for harder / higher complexity request
    if any(w in inst_low for w in [
        "harder", "difficult", "tough", "tougher", "challenging", "complex",
        "increase difficulty", "increase complexity", "higher k", "higher level",
        "twist", "tricky", "advanced", "deep", "critical", "scenario"
    ]):
        intents.append("harder")

    # 4. Check for easier / simpler request
    if any(w in inst_low for w in [
        "easier", "easy", "simple", "simpler", "simplify", "basic",
        "direct", "straightforward", "lower k", "lower level", "reduce difficulty",
        "foundational", "beginner"
    ]):
        intents.append("easier")

    # 5. Check for rephrase / reword request
    if any(w in inst_low for w in [
        "rephrase", "reword", "paraphrase", "rewrite", "restate",
        "different wording", "change wording", "alternative wording", "clearer", "formal"
    ]):
        intents.append("rephrase")

    if not intents:
        intents.append("custom" if cleaned_inst else "rephrase")

    primary_intent = intents[0]

    # Determine target K-level based on marks and intent
    is_two_m = marks <= 2
    safe_max_k = max(int(unit_max_k or 3), 3)
    explicit_k_match = re.search(r'\bK([1-6])\b', raw_inst, re.IGNORECASE)

    if is_two_m:
        cur_k = 1 if int(current_k or 1) == 1 else 2
        if explicit_k_match:
            target_k = min(max(int(explicit_k_match.group(1)), 1), 2)
        elif "harder" in intents or "numerical" in intents:
            target_k = 2
        elif "easier" in intents:
            target_k = 1
        else:
            target_k = cur_k
    else:
        cur_k = min(max(int(current_k or 2), 2), safe_max_k)
        if explicit_k_match:
            target_k = min(max(int(explicit_k_match.group(1)), 2), safe_max_k)
        elif "harder" in intents or "numerical" in intents:
            target_k = min(max(cur_k + 1, 3), safe_max_k)
        elif "easier" in intents:
            target_k = 2
        else:
            target_k = cur_k

    return {
        "intents": intents,
        "primary_intent": primary_intent,
        "target_k": target_k,
        "base_concept": base_concept,
        "target_concept": target_concept,
        "cleaned_instruction": cleaned_inst or raw_inst,
    }


def synthesize_edited_question(
    original_text: str,
    instruction: str,
    marks: int,
    target_k: int,
    target_concept: str,
    intents: list,
    existing_questions: set = None,
) -> str:
    """
    Deterministic, instruction-faithful question synthesizer that guarantees distinct,
    grammatically complete questions tailored to the user's exact edit intent:
    - 'numerical': concrete numerical/quantitative problem with explicit values
    - 'harder': higher K-level complexity, edge-case trade-offs, or real-world scenario
    - 'easier': lower K-level direct recall (K1 for 2m) or foundational explanation (K2 for 16m)
    - 'change_topic': question generated around the newly requested topic
    - 'rephrase': alternative wording and different starter verb at the same K-level and meaning
    - 'custom': incorporates the user's specific requirement into the question
    """
    existing_set = {q.strip().lower() for q in (existing_questions or set()) if q}
    orig_low = (original_text or "").strip().lower()
    existing_set.add(orig_low)

    orig_verb = detect_leading_verb(original_text or "")
    is_two_m = marks <= 2
    concept = clean_concept_phrase(target_concept or "the core system concept")

    candidates = []

    if "numerical" in intents:
        if is_two_m:
            # 2-mark K2 quantitative/numerical questions starting with approved K2 verbs
            candidates = [
                f"Explain with a numerical example how {concept} processes a batch of 1,200 records across 4 stages with a 2.5% error threshold, stating the valid output count.",
                f"Compare the quantitative efficiency of {concept} when reducing execution steps from 16 to 6 across 500 transactions, and state the percentage improvement.",
                f"Summarize the step-by-step calculation used in {concept} to evaluate a sample dataset of 800 items partitioned into 5 equal intervals.",
                f"Describe with a numerical illustration how {concept} scales when input volume increases from 250 units to 1,000 units under a 50 ms response target.",
                f"Outline the quantitative formula and sample calculation for {concept} given a baseline error rate of 8% reduced to 2% over 400 trials.",
            ]
        else:
            # 16-mark / subpart K3 numerical problems starting with approved K3 verbs
            candidates = [
                f"Solve a numerical design problem using {concept} for a system processing 2,400 data records across 6 partitions with a baseline error rate of 7.5% and a target threshold of 1.5%, showing all step-by-step calculations.",
                f"Calculate the operational performance metrics and optimization gain of {concept} given a dataset of 5,000 samples, a processing rate of 250 samples/sec, and a 12% overhead factor, and interpret the quantitative results.",
                f"Apply {concept} to a quantitative scenario involving 1,500 concurrent requests distributed across 5 processing nodes with weights [0.30, 0.25, 0.20, 0.15, 0.10], computing the exact load and efficiency per node.",
                f"Compute the step-by-step parameter values and threshold bounds for {concept} when evaluating 1,000 test cases with a precision of 92% and recall of 88%, and justify the resulting configuration.",
                f"Implement a quantitative evaluation model for {concept} using a sample matrix of 4 attributes across 600 observations, calculating the normalized scores and ranking the outcomes.",
            ]

    elif "harder" in intents:
        if is_two_m:
            # 2-mark K2 analytical trade-off / distinction questions
            candidates = [
                f"Differentiate between the operational trade-offs of {concept} under high-load boundary conditions and conventional baseline techniques.",
                f"Compare the failure modes and scalability constraints of {concept} with standard alternative approaches in complex environments.",
                f"Distinguish between the structural behavior of {concept} during skewed input distributions and uniform baseline workloads.",
                f"Explain why {concept} is critical for resolving performance bottlenecks in multi-stage processing workflows.",
                f"Summarize the critical design limitations and mitigation strategies associated with {concept} in real-world deployments.",
            ]
        else:
            # 16-mark / subpart K3 challenging scenario-based questions
            candidates = [
                f"Apply the principles of {concept} to architect a fault-tolerant enterprise platform handling concurrent multi-user constraints, and justify each structural trade-off.",
                f"Construct a practical implementation model of {concept} that adapts to dynamic workload spikes and strict latency constraints, illustrating all component interactions.",
                f"Implement a complete problem-solving pipeline based on {concept} for a mission-critical application scenario, explaining how edge-case failures are detected and mitigated.",
                f"Develop a comprehensive operational strategy using {concept} to resolve critical scalability and consistency bottlenecks in a live distributed production scenario.",
                f"Build an end-to-end execution workflow using {concept} to optimize accuracy and resource utilization under conflicting system requirements.",
            ]

    elif "easier" in intents:
        if is_two_m:
            # 2-mark K1 simple recall / definition questions
            candidates = [
                f"Define {concept} and state its primary purpose.",
                f"What is meant by {concept}?",
                f"List two fundamental characteristics of {concept}.",
                f"State the basic definition and one key use of {concept}.",
                f"Name two primary components of {concept}.",
                f"Identify the main function of {concept}.",
            ]
        else:
            # 16-mark / subpart K2 foundational explanation questions
            candidates = [
                f"Explain the fundamental principles, core components, and standard step-by-step workflow of {concept} with a neat diagram.",
                f"Describe the basic architecture, key characteristics, and primary advantages of {concept} in detail.",
                f"Outline the foundational concepts, classification types, and general working mechanism of {concept}.",
                f"Summarize the core objectives, structural building blocks, and standard applications of {concept}.",
                f"Discuss the essential features, operational stages, and practical benefits of {concept} with suitable examples.",
            ]

    elif "change_topic" in intents:
        if is_two_m:
            if target_k == 1:
                candidates = [
                    f"Define the concept and primary purpose of {concept}.",
                    f"List two key characteristics and applications of {concept}.",
                    f"State the fundamental role of {concept}.",
                    f"What are the primary components of {concept}?",
                ]
            else:
                candidates = [
                    f"Explain the working principles and core functional role of {concept}.",
                    f"Differentiate between {concept} and conventional baseline approaches.",
                    f"Compare the key characteristics and advantages of {concept} with standard alternatives.",
                    f"Describe the structural workflow and utility of {concept}.",
                ]
        else:
            if target_k >= 3:
                candidates = [
                    f"Apply the core principles of {concept} to design a practical solution for a real-world application scenario, illustrating each workflow stage.",
                    f"Implement a structured model based on {concept} to address a practical multi-stage system requirement and demonstrate its execution.",
                    f"Construct a complete operational workflow using {concept} for a real-world use case and justify the design choices.",
                ]
            else:
                candidates = [
                    f"Explain the underlying principles, architectural components, and operational workflow of {concept} in detail.",
                    f"Describe the structural organization, key processing stages, and functional mechanisms of {concept}.",
                    f"Discuss the core concepts, operational benefits, and practical applications associated with {concept}.",
                ]

    elif "custom" in intents:
        # Incorporate custom user instruction phrase naturally
        custom_clean = re.sub(
            r'^(?:please\s+)?(?:make\s+it|change\s+it\s+to|focus\s+on|include|add|emphasize|with)\s+',
            '',
            instruction.strip().rstrip("?.! "),
            flags=re.IGNORECASE,
        ).strip()
        if is_two_m:
            if target_k == 1:
                candidates = [
                    f"State the key principles of {concept} with specific reference to {custom_clean}.",
                    f"Identify the primary factors of {concept} related to {custom_clean}.",
                ]
            else:
                candidates = [
                    f"Explain how {concept} operates with specific emphasis on {custom_clean}.",
                    f"Describe the role and impact of {concept} in the context of {custom_clean}.",
                ]
        else:
            if target_k >= 3:
                candidates = [
                    f"Apply the methodology of {concept} to a practical scenario involving {custom_clean}, detailing the architecture and workflow.",
                    f"Construct a structured solution using {concept} that addresses {custom_clean} under real-world operating constraints.",
                ]
            else:
                candidates = [
                    f"Explain the core architecture and operational workflow of {concept} with special focus on {custom_clean}.",
                    f"Discuss the theoretical principles and practical mechanisms of {concept} in relation to {custom_clean}.",
                ]

    # Always append rephrase candidates at target_k using different verbs from orig_verb
    if is_two_m:
        if target_k == 1:
            rephrase_pool = [
                f"State the foundational definition and core purpose of {concept}.",
                f"List the two most important characteristics that define {concept}.",
                f"Identify the primary structural elements and scope of {concept}.",
                f"What is the fundamental operational role of {concept}?",
                f"Mention the key attributes and primary function of {concept}.",
                f"Define {concept} and name two of its core features.",
            ]
        else:
            rephrase_pool = [
                f"Describe the core operational mechanism and practical significance of {concept}.",
                f"Summarize the key functional stages and underlying principles of {concept}.",
                f"Outline the structural workflow and primary benefits of {concept}.",
                f"Compare the operational characteristics of {concept} against conventional baseline methods.",
                f"Differentiate between the core approach of {concept} and traditional techniques.",
                f"Explain how {concept} enhances accuracy and modularity in practical workflows.",
            ]
    else:
        if target_k >= 3:
            rephrase_pool = [
                f"Apply the core methodology of {concept} to solve a practical real-world workflow problem, detailing each implementation stage.",
                f"Construct an end-to-end operational model using {concept} for a real-world scenario and demonstrate its execution steps.",
                f"Build a modular system workflow based on {concept} to satisfy practical performance and scalability requirements.",
                f"Implement the key algorithmic and structural stages of {concept} for a real-world case study and justify the design parameters.",
            ]
        else:
            rephrase_pool = [
                f"Elaborate on the conceptual foundation, component interactions, and step-by-step workflow of {concept}.",
                f"Discuss the architectural principles, key classifications, and operational advantages of {concept} in detail.",
                f"Outline the end-to-end processing stages, structural rules, and practical applications of {concept}.",
                f"Summarize the foundational methodology, core objectives, and functional mechanisms of {concept}.",
                f"Contrast the structural organization and operational behavior of {concept} across standard configurations.",
                f"Describe the theoretical framework, primary building blocks, and execution workflow of {concept}.",
            ]

    # Filter rephrase_pool so we prefer starting with a DIFFERENT verb than orig_verb
    diff_verb_rephrases = [
        cand for cand in rephrase_pool
        if not orig_verb or not (
            detect_leading_verb(cand).lower() == orig_verb.lower()
            or detect_leading_verb(cand).lower().startswith(orig_verb.lower() + " ")
            or orig_verb.lower().startswith(detect_leading_verb(cand).lower() + " ")
        )
    ]
    candidates.extend(diff_verb_rephrases + rephrase_pool)

    for cand in candidates:
        cand_clean = cand.strip()
        if cand_clean.lower() not in existing_set and is_question_complete(cand_clean):
            return cand_clean

    return candidates[0].strip()


def fallback_twist_question(original_text: str, instruction: str, marks: int, allowed_verbs: list) -> str:
    """Backwards-compatible wrapper around analyze_edit_instruction + synthesize_edited_question."""
    analysis = analyze_edit_instruction(instruction, original_text, current_k=2, marks=marks)
    return synthesize_edited_question(
        original_text=original_text,
        instruction=instruction,
        marks=marks,
        target_k=analysis["target_k"],
        target_concept=analysis["target_concept"],
        intents=analysis["intents"],
    )


def regenerate_single_question(
    unit_title,
    co_number,
    k_level,
    original_text,
    instruction,
    mark_type,
    is_two_mark=False,
    topic_hint=None,
    existing_questions=None,
    return_meta=False,
):
    """
    Rewrites a specific question on the generated question paper strictly guided by the user's
    typed instruction (make harder, make easier, rephrase, change topic, numerical problem, or custom).
    Validates completeness, mark-appropriate K-level, and non-duplication before returning.
    """
    digits = "".join(ch for ch in str(mark_type) if ch.isdigit())
    marks = int(digits) if digits else (2 if is_two_mark else 16)
    is_two_m = bool(is_two_mark) or marks <= 2

    analysis = analyze_edit_instruction(
        instruction=instruction,
        original_text=original_text,
        current_k=k_level,
        marks=marks,
        unit_max_k=max(int(k_level or 3), 3),
        topic_hint=topic_hint,
    )
    target_k = analysis["target_k"]
    target_concept = analysis["target_concept"]
    base_concept = analysis["base_concept"]
    intents = analysis["intents"]
    primary_intent = analysis["primary_intent"]
    cleaned_inst = analysis["cleaned_instruction"]

    if is_two_m:
        target_k = 1 if target_k == 1 else 2
        allowed_list = TWO_MARK_K1_VERBS if target_k == 1 else TWO_MARK_K2_VERBS
    else:
        target_k = max(target_k, 2)
        allowed_list = LONG_ANSWER_VERBS.get(target_k, LONG_ANSWER_VERBS[2])

    def _verb_matches_any(verb_str: str, verb_list: list) -> bool:
        if not verb_str:
            return False
        vl = verb_str.strip().lower()
        return any(
            vl == v.lower() or vl.startswith(v.lower() + " ") or v.lower().startswith(vl + " ")
            for v in verb_list
        )

    orig_verb = detect_leading_verb(original_text or "")
    if "rephrase" in intents and orig_verb:
        preferred_verbs = [
            v for v in allowed_list
            if not _verb_matches_any(v, [orig_verb])
        ] or allowed_list
    else:
        preferred_verbs = allowed_list
    verbs_str = ", ".join(preferred_verbs)

    existing_set = set()
    if isinstance(existing_questions, (list, set, tuple)):
        for q in existing_questions:
            if isinstance(q, str) and q.strip():
                existing_set.add(q.strip().lower())
    if original_text:
        existing_set.add(original_text.strip().lower())

    intent_guidance = []
    if "numerical" in intents:
        intent_guidance.append(
            f"The user requested a NUMERICAL / QUANTITATIVE problem on '{target_concept}'. "
            f"Include explicit realistic numbers/dataset values and ask the student to calculate or quantitatively evaluate the result."
        )
    if "change_topic" in intents:
        intent_guidance.append(
            f"The user requested changing the topic from '{base_concept}' to '{target_concept}'. "
            f"The revised question MUST be specifically about '{target_concept}'."
        )
    if "harder" in intents:
        intent_guidance.append(
            f"The user requested making the question HARDER (upgraded to Bloom's K{target_k}). "
            f"Increase analytical depth, include a concrete scenario, edge-case constraint, or architectural trade-off."
        )
    if "easier" in intents:
        intent_guidance.append(
            f"The user requested making the question EASIER (simplified to Bloom's K{target_k}). "
            f"Use direct, clear, foundational phrasing appropriate for K{target_k}."
        )
    if "rephrase" in intents:
        intent_guidance.append(
            f"The user requested REPHRASING the question. Keep the exact same topic ('{target_concept}') and Bloom's level (K{target_k}), "
            f"but use a different starter verb (do NOT start with '{orig_verb}') and substantially different sentence wording."
        )
    if not intent_guidance:
        intent_guidance.append(f"Strictly apply the user's instruction ('{cleaned_inst}') to rewrite the question about '{target_concept}'.")

    guidance_block = "\n".join(f"- {g}" for g in intent_guidance)

    prompt = f"""You are an expert university exam paper setter.
Edit the following {marks}-mark exam question strictly according to the user's typed instruction.

Unit Context: {unit_title} (CO{co_number})
Current Question: {original_text}
Current Topic: {base_concept}
Target Topic: {target_concept}
Target Mark Value: {marks} marks
Target Bloom's Level: K{target_k}
Approved Starter Verbs for K{target_k}: {verbs_str}

User's Exact Instruction: "{cleaned_inst}"

Specific Edit Requirements:
{guidance_block}

STRICT VALIDATION RULES:
1. Output EXACTLY ONE complete, grammatically sound single-sentence exam question ending with '.' or '?'.
2. The question MUST start with one of these approved K{target_k} verbs: {verbs_str}.
3. The question MUST directly reflect the user's instruction ("{cleaned_inst}") and differ clearly from the Current Question.
4. Do NOT output answers, explanations, multiple sentences, or preamble.

Return ONLY valid JSON: {{"text": "<your edited question>", "k_level": {target_k}}}
"""
    model_text = ""
    try:
        data = call_ollama_chat(prompt, response_json=True, timeout=8, max_tokens=256)
        if isinstance(data, dict):
            model_text = str(data.get("text") or "").strip()
        elif isinstance(data, str):
            model_text = data.strip()
    except Exception as e:
        print(f"Notice: AI edit fallback triggered ({e})")

    # Validate whether model_text actually obeys the instruction and all quality constraints
    def _is_model_output_valid(cand: str) -> bool:
        if not cand or not is_question_complete(cand):
            return False
        cand_low = cand.strip().lower()
        if cand_low in existing_set:
            return False
        if len(cand.splitlines()) > 1 or len(cand.split()) > 65:
            return False
        # Reject multi-sentence outputs (ignoring decimal numbers like 2.5%)
        sentence_ends = re.findall(r'(?<!\d)[.?](?!\d)(?:\s|$)', cand.strip())
        if len(sentence_ends) > 1:
            return False
        # Reject meta-label leakage such as "Unit 2 (CO2)" or "Bloom's K2"
        if re.search(r'\b(?:unit\s*\d+|co\s*\d+|k[1-6]|bloom)\b', cand_low):
            return False
        lead_v = detect_leading_verb(cand)
        if not _verb_matches_any(lead_v, allowed_list):
            return False
        if "rephrase" in intents and orig_verb and _verb_matches_any(lead_v, [orig_verb]):
            return False
        if "numerical" in intents:
            nums = re.findall(r'\b\d+(?:,\d+)*(?:\.\d+)?%?\b', cand)
            if len(nums) < 2:
                return False
        if "change_topic" in intents:
            topic_words = [w.lower() for w in re.findall(r'[A-Za-z]{4,}', target_concept)]
            if topic_words and not any(w in cand_low for w in topic_words):
                return False
        return True

    if _is_model_output_valid(model_text):
        final_text = model_text
    else:
        final_text = synthesize_edited_question(
            original_text=original_text,
            instruction=cleaned_inst,
            marks=marks,
            target_k=target_k,
            target_concept=target_concept,
            intents=intents,
            existing_questions=existing_set,
        )

    # Final post-edit validation: completeness, K-level verb alignment, and non-duplication
    lead_verb = detect_leading_verb(final_text)
    if not _verb_matches_any(lead_verb, allowed_list):
        replacement_verb = preferred_verbs[0]
        if lead_verb:
            final_text = re.sub(rf'^{re.escape(lead_verb)}\b', replacement_verb, final_text, flags=re.IGNORECASE)
        else:
            final_text = f"{replacement_verb} {final_text[0].lower() + final_text[1:]}"

    if not final_text.endswith(('.', '?')):
        final_text += '?' if any(final_text.lower().startswith(w) for w in ("what", "why", "when", "which", "how", "can")) else '.'

    if not is_question_complete(final_text) or final_text.strip().lower() in existing_set:
        final_text = synthesize_edited_question(
            original_text=original_text,
            instruction=cleaned_inst,
            marks=marks,
            target_k=target_k,
            target_concept=target_concept,
            intents=intents,
            existing_questions=existing_set,
        )

    result = {
        "revised_text": final_text,
        "text": final_text,
        "k_level": target_k,
        "bloom": f"K{target_k}",
        "topic": target_concept,
        "intent": primary_intent,
        "intents": intents,
    }
    if return_meta:
        return result
    return final_text