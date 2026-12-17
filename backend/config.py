import os
import re
import json
import requests
from pathlib import Path
from dotenv import load_dotenv

env_path = Path(__file__).resolve().parent / ".env"
root_env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(env_path)
load_dotenv(root_env_path)

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:1b")
ANTHROPIC_API_KEY = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-3-5-haiku-latest")

_HTTP_SESSION = requests.Session()
_SUPABASE_REACHABLE = None


def get_supabase_client():
    """
    Safely initializes the Supabase client only when valid SUPABASE_URL and SUPABASE_KEY
    are configured. Returns None when empty or using local_db.json storage.
    """
    sb_url = (os.getenv("SUPABASE_URL") or "").strip()
    sb_key = (os.getenv("SUPABASE_KEY") or "").strip()
    if (
        not sb_url
        or not sb_key
        or not sb_url.startswith("http")
        or "your_" in sb_url.lower()
        or "your_" in sb_key.lower()
    ):
        return None
    try:
        from supabase import create_client
        return create_client(sb_url, sb_key)
    except Exception:
        return None


def is_supabase_available(supabase_client=None) -> bool:
    """
    Fast circuit-breaker for Supabase calls. Avoids repeated 1.5s–3s Cloudflare/401
    network round-trips when SUPABASE_KEY is unregistered or the endpoint is unreachable.
    """
    global _SUPABASE_REACHABLE
    if _SUPABASE_REACHABLE is not None:
        return _SUPABASE_REACHABLE

    sb_url = (os.getenv("SUPABASE_URL") or "").strip()
    sb_key = (os.getenv("SUPABASE_KEY") or "").strip()
    if (
        supabase_client is None
        or not sb_url
        or not sb_key
        or sb_key.startswith("sb_secret_")
        or "your_" in sb_url.lower()
        or "your_" in sb_key.lower()
    ):
        _SUPABASE_REACHABLE = False
        return False

    try:
        supabase_client.table("departments").select("id").limit(1).execute()
        _SUPABASE_REACHABLE = True
        return True
    except Exception:
        _SUPABASE_REACHABLE = False
        return False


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


DEFAULT_MAX_TOKENS = int(os.getenv("MAX_TOKENS", "8192"))


def call_ollama_chat(prompt_or_messages, response_json: bool = True, timeout: int = 25, max_tokens: int = 1536):
    """
    Calls Anthropic Messages API (when ANTHROPIC_API_KEY is configured) or Ollama /api/chat endpoint:
    - Uses persistent HTTP session for keep-alive connection pooling.
    - Uses right-sized num_predict / max_tokens (default 1536) so responses never truncate mid-sentence.
    - Uses fixed num_ctx (2048) and num_thread (8) so Ollama never reloads KV cache between calls.
    """
    if isinstance(prompt_or_messages, str):
        messages = [{"role": "user", "content": prompt_or_messages}]
    else:
        messages = prompt_or_messages

    safe_max_tokens = max(int(max_tokens or 1536), 128)
    api_key = (os.getenv("ANTHROPIC_API_KEY") or ANTHROPIC_API_KEY or "").strip()
    if api_key and api_key.startswith("sk-ant-") and "your_" not in api_key.lower():
        try:
            sys_msgs = [m.get("content", "") for m in messages if m.get("role") == "system"]
            chat_msgs = [
                {"role": ("assistant" if m.get("role") == "assistant" else "user"), "content": m.get("content", "")}
                for m in messages if m.get("role") != "system"
            ]
            if not chat_msgs:
                chat_msgs = [{"role": "user", "content": "Respond in JSON."}]
            anth_payload = {
                "model": os.getenv("ANTHROPIC_MODEL", ANTHROPIC_MODEL),
                "max_tokens": max(safe_max_tokens, 2048),
                "temperature": 0.2,
                "messages": chat_msgs,
            }
            if sys_msgs:
                anth_payload["system"] = "\n".join(sys_msgs)
            anth_headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            anth_resp = _HTTP_SESSION.post(
                "https://api.anthropic.com/v1/messages",
                json=anth_payload,
                headers=anth_headers,
                timeout=timeout,
            )
            if anth_resp.status_code == 200:
                anth_data = anth_resp.json()
                blocks = anth_data.get("content") or []
                text_out = "".join(b.get("text", "") for b in blocks if isinstance(b, dict)).strip()
                if text_out:
                    return repair_and_parse_json(text_out) if response_json else text_out
        except Exception:
            pass

    url = f"{OLLAMA_URL.rstrip('/')}/api/chat"
    payload = {
        "model": OLLAMA_MODEL,
        "messages": messages,
        "stream": False,
        "keep_alive": "30m",
        "options": {
            "temperature": 0.2,
            "top_p": 0.9,
            "num_ctx": 2048,
            "num_predict": safe_max_tokens,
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
        resp = _HTTP_SESSION.post(url, json=payload, headers=headers, timeout=timeout)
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
