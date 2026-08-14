import os
import re
import json
import requests
from pathlib import Path
from dotenv import load_dotenv

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b")


def repair_and_parse_json(raw: str):
    raw = raw.strip()
    if raw.startswith("```"):
        parts = raw.split("```")
        if len(parts) >= 2:
            raw = parts[1]
            if raw.lstrip().lower().startswith("json"):
                raw = raw.lstrip()[4:]
        raw = raw.strip()

    match = re.search(r'(\{[\s\S]*\}|\[[\s\S]*\])', raw)
    if match:
        raw = match.group(1)

    try:
        return json.loads(raw)
    except Exception:
        pass

    cleaned = re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', raw)
    cleaned = re.sub(r',(\s*[\}\]])', r'\1', cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        pass

    raise json.JSONDecodeError("Failed to parse JSON after repair", raw, 0)


def call_ollama_chat(prompt_or_messages, response_json: bool = True, timeout: int = 120, max_tokens: int = 1024):
    """
    Calls Ollama /api/chat endpoint with speed optimization options.
    Supports both local execution (127.0.0.1:11434) and tunneled Ollama URLs.
    """
    if isinstance(prompt_or_messages, str):
        messages = [{"role": "user", "content": prompt_or_messages}]
    else:
        messages = prompt_or_messages

    url = f"{OLLAMA_URL.rstrip('/')}/api/chat"
    payload = {
        "model": OLLAMA_MODEL,
        "messages": messages,
        "stream": False,
        "keep_alive": "30m",
        "options": {
            "temperature": 0.2,
            "top_p": 0.9,
            "num_predict": max_tokens,
            "num_thread": 8,
        }
    }
    if response_json:
        payload["format"] = "json"

    headers = {
        "ngrok-skip-browser-warning": "true",
        "User-Agent": "KCE-Portal-Client"
    }

    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
        resp.raise_for_status()
    except (requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout):
        raise RuntimeError(
            f"Ollama server is not reachable at {OLLAMA_URL}. "
            "If deployed, ensure your local Ollama tunnel (e.g. Ngrok) is running and OLLAMA_URL environment variable is set on Render."
        )
    except requests.exceptions.Timeout:
        raise RuntimeError(f"Ollama generation timed out after {timeout} seconds.")
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"Ollama request error: {e}")

    data = resp.json()
    content = data.get("message", {}).get("content", "")

    if not content:
        raise RuntimeError("Ollama returned an empty response.")

    if response_json:
        try:
            return repair_and_parse_json(content)
        except json.JSONDecodeError as e:
            preview = content[:500]
            raise RuntimeError(
                f"Ollama did not return valid JSON ({e}). Raw response started with: {preview!r}"
            ) from e

    return content
