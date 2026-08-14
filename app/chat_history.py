import os
import json
import uuid
from pathlib import Path
from datetime import datetime, timezone
from supabase import create_client
from dotenv import load_dotenv

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

supabase = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY"))
DB_FILE = Path(__file__).resolve().parent / "local_db.json"


def load_local_chat_sessions():
    if DB_FILE.exists():
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("chat_sessions", {})
        except Exception:
            pass
    return {}


LOCAL_CHAT_SESSIONS = load_local_chat_sessions()


def save_local_chat_sessions():
    try:
        data = {}
        if DB_FILE.exists():
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        data["chat_sessions"] = LOCAL_CHAT_SESSIONS
        with open(DB_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"Notice: local_chat_sessions save warning ({e})")


def create_session(first_message: str, category: str = "test_gen") -> str:
    title = (first_message or "New chat").strip()[:60]
    session_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    try:
        result = supabase.table("chat_sessions").insert({
            "title": title,
            "category": category,
            "messages": [],
        }).execute()
        if result.data:
            session_id = result.data[0]["id"]
    except Exception as e:
        print(f"Supabase create_session notice: {e}")

    LOCAL_CHAT_SESSIONS[session_id] = {
        "id": session_id,
        "title": title,
        "category": category,
        "messages": [],
        "updated_at": now,
    }
    save_local_chat_sessions()
    return session_id


def save_session_messages(session_id: str, messages: list, category: str = None):
    now = datetime.now(timezone.utc).isoformat()
    try:
        update_data = {"messages": messages, "updated_at": now}
        if category:
            update_data["category"] = category
        supabase.table("chat_sessions").update(update_data).eq("id", session_id).execute()
    except Exception as e:
        print(f"Supabase save_session_messages notice: {e}")

    if session_id in LOCAL_CHAT_SESSIONS:
        LOCAL_CHAT_SESSIONS[session_id]["messages"] = messages
        LOCAL_CHAT_SESSIONS[session_id]["updated_at"] = now
        if category:
            LOCAL_CHAT_SESSIONS[session_id]["category"] = category
    else:
        LOCAL_CHAT_SESSIONS[session_id] = {
            "id": session_id,
            "title": "Saved Chat",
            "category": category or "test_gen",
            "messages": messages,
            "updated_at": now,
        }
    save_local_chat_sessions()


def list_sessions(category: str = None, limit: int = 50):
    try:
        query = supabase.table("chat_sessions").select("id,title,category,updated_at").order("updated_at", desc=True)
        if category:
            query = query.eq("category", category)
        res = query.limit(limit).execute()
        if res.data:
            return res.data
    except Exception as e:
        print(f"Supabase list_sessions notice: {e}")

    sessions = list(LOCAL_CHAT_SESSIONS.values())
    if category:
        sessions = [s for s in sessions if s.get("category", "test_gen") == category]

    sessions.sort(key=lambda s: s.get("updated_at", ""), reverse=True)
    return sessions[:limit]


def get_session(session_id: str):
    try:
        result = supabase.table("chat_sessions").select("*").eq("id", session_id).single().execute()
        if result.data:
            return result.data
    except Exception as e:
        print(f"Supabase get_session notice: {e}")

    return LOCAL_CHAT_SESSIONS.get(session_id)


def delete_session(session_id: str):
    try:
        supabase.table("chat_sessions").delete().eq("id", session_id).execute()
    except Exception as e:
        print(f"Supabase delete_session notice: {e}")

    if session_id in LOCAL_CHAT_SESSIONS:
        del LOCAL_CHAT_SESSIONS[session_id]
        save_local_chat_sessions()