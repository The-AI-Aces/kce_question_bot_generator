import os
import re
import subprocess
import csv
from pathlib import Path
from supabase import create_client
from dotenv import load_dotenv

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(env_path)

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
print("KEY length:", len(SUPABASE_KEY))
print("KEY ends with:", SUPABASE_KEY[-10:])
supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

REPOS = [
    "https://github.com/liquidslr/leetcode-company-wise-problems.git",
    "https://github.com/snehasishroy/leetcode-companywise-interview-questions.git",
    "https://github.com/PrepVerse/The-Complete-FAANG-Preparation.git",
    "https://github.com/farneet24/Leetcode-Company-Wise-Questions-Website.git",
    "https://github.com/ombharatiya/FAANG-Coding-Interview-Questions.git",
]

BASE_DIR = Path(__file__).resolve().parent / "repos"
BASE_DIR.mkdir(exist_ok=True)

batch = []
BATCH_SIZE = 500
total_inserted = 0

def flush():
    global batch, total_inserted
    if batch:
        supabase.table("questions").insert(batch).execute()
        total_inserted += len(batch)
        print(f"Inserted {total_inserted} rows so far...")
        batch = []

def clone(repo_url):
    name = repo_url.rstrip(".git").split("/")[-1]
    dest = BASE_DIR / name
    if not dest.exists():
        subprocess.run(["git", "clone", "--depth", "1", repo_url, str(dest)])
    return dest, name

def ingest_csv_folders(repo_path, source_repo):
    """Format: company_folder/timeperiod.csv (liquidslr, snehasishroy style)"""
    found_any = False
    for company in os.listdir(repo_path):
        company_path = repo_path / company
        if not company_path.is_dir():
            continue
        for file in os.listdir(company_path):
            if file.endswith(".csv"):
                found_any = True
                time_period = file.replace(".csv", "")
                with open(company_path / file, encoding="utf-8", errors="ignore") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        if not row.get("Title"):
                            continue
                        batch.append({
                            "company": company,
                            "title": row.get("Title"),
                            "difficulty": row.get("Difficulty"),
                            "frequency": row.get("Frequency") or None,
                            "acceptance_rate": row.get("Acceptance Rate") or None,
                            "link": row.get("Link"),
                            "time_period": time_period,
                            "source_repo": source_repo,
                        })
                        if len(batch) >= BATCH_SIZE:
                            flush()
    return found_any

def ingest_markdown_lists(repo_path, source_repo):
    """Format: README.md with markdown tables or bullet lists of questions"""
    found_any = False
    for md_file in repo_path.rglob("*.md"):
        with open(md_file, encoding="utf-8", errors="ignore") as f:
            content = f.read()
        # crude markdown table row match: | Title | ... | link |
        rows = re.findall(r"\|\s*\[?([^\|\[\]]+)\]?\(?(https?://leetcode\.com/[^\)\s\|]*)?\)?\s*\|", content)
        for title, link in rows:
            title = title.strip()
            if len(title) < 3 or title.lower() in ("title", "problem", "#", "---"):
                continue
            found_any = True
            batch.append({
                "company": None,
                "title": title,
                "difficulty": None,
                "frequency": None,
                "acceptance_rate": None,
                "link": link or None,
                "time_period": None,
                "source_repo": source_repo,
            })
            if len(batch) >= BATCH_SIZE:
                flush()
    return found_any

for repo_url in REPOS:
    repo_path, name = clone(repo_url)
    print(f"\nProcessing {name}...")
    got_csv = ingest_csv_folders(repo_path, name)
    if not got_csv:
        got_md = ingest_markdown_lists(repo_path, name)
        if not got_md:
            print(f"  Could not find recognizable data format in {name}, skipping.")

flush()
print(f"\nDone. Total rows uploaded: {total_inserted}")