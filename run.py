import os
import sys
from pathlib import Path
import uvicorn

if __name__ == "__main__":
    root_dir = Path(__file__).resolve().parent
    backend_dir = root_dir / "backend"
    if backend_dir.exists():
        sys.path.insert(0, str(backend_dir))
        os.chdir(str(backend_dir))
        app_target = "main:app"
    else:
        app_dir = root_dir / "app"
        sys.path.insert(0, str(app_dir))
        os.chdir(str(app_dir))
        app_target = "main:app"

    print("Starting Karpagam College of Engineering Backend on http://localhost:8000 ...")
    uvicorn.run(
        app_target,
        host="0.0.0.0",
        port=8000,
        reload=True,
        reload_includes=["*.py", "*.html", "*.js", "*.css"],
        reload_excludes=["*.json", "*.pdf", "*.txt", "*.log", "*.csv"],
    )
