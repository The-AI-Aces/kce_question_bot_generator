# 🎓 KCE AI Question Paper & Online Assessment Portal

Full-stack AI-powered academic portal for **Karpagam College of Engineering (Autonomous)** supporting:
1. **Syllabus Question Paper Generator** — Upload any KCE Course Syllabus PDF (or select a saved course), customize the official KCE header block, and generate complete **CIA-I**, **CIA-II**, or **End Semester** question papers with Bloom's Taxonomy (K1–K6) & Course Outcome (CO1–CO5) tags, inline AI question regeneration, and print-ready PDF export.
2. **Online MCQ & Coding Test Generator** — Generate company-specific or topic-specific MCQ, Coding, or Mixed assessments from natural language prompts, share clickable local test links, run & auto-grade student code against hidden test cases (Python, JavaScript, Java, C++), and track student scores.

---

## 📁 Project Folder Structure

```text
kce_question_bot_generator/
├── .vscode/
│   ├── tasks.json           # One-click VS Code tasks (Backend, Frontend, or Full Stack)
│   ├── launch.json          # VS Code Run & Debug configurations (F5)
│   └── extensions.json      # Recommended VS Code extensions
├── backend/                 # FastAPI Backend (Port 8000)
│   ├── main.py              # FastAPI app, CORS, auth, test grading & code execution
│   ├── config.py            # Environment config, Anthropic / Ollama / local_db helpers
│   ├── paper_generator.py   # KCE CIA1 / CIA2 / SEM question paper generator
│   ├── syllabus_parser.py   # PDF syllabus parser (Units, COs, Course Metadata)
│   ├── generate_test.py     # MCQ & Coding assessment generator
│   ├── test_logic.py        # Test creation & dashboard persistence
│   ├── code_harness.py      # Multi-language code execution harnesses (Java/C++/Python/JS)
│   ├── chat_history.py      # Chat & generated paper history persistence
│   ├── local_db.json        # Built-in local JSON database (zero cloud setup needed)
│   ├── routers/             # Syllabus & question paper API routes
│   ├── templates/           # Portal UI templates (login, chat, test, dashboard)
│   ├── static/              # Static JS/CSS assets
│   ├── requirements.txt     # Backend Python dependencies
│   └── .env.example         # Backend environment template
├── frontend/                # React + Vite Frontend (Port 5173)
│   ├── src/
│   │   ├── main.jsx         # React entry point
│   │   ├── App.jsx          # Portal launcher & status dashboard
│   │   ├── api.js           # Reads VITE_API_URL (defaults to http://localhost:8000)
│   │   └── styles.css       # Frontend styles
│   ├── index.html           # Vite HTML entry
│   ├── vite.config.js       # Fixed port 5173 + proxy to FastAPI backend (port 8000)
│   ├── package.json         # Frontend Node dependencies & scripts
│   └── .env.example         # Frontend environment template (VITE_API_URL=http://localhost:8000)
├── .env.example             # Root environment variables template (no secret keys)
├── requirements.txt         # Python dependencies
├── package.json             # Root convenience scripts
├── run.py                   # Python launcher for FastAPI backend on port 8000
└── README.md                # Setup & usage documentation
```

---

## 🛠️ Prerequisites (Windows)

1. **Python 3.10 or newer** — [Download Python](https://www.python.org/downloads/windows/) (check *"Add Python to PATH"* during installation).
2. **Node.js 18 LTS or newer** (includes `npm`) — [Download Node.js](https://nodejs.org/).
3. **Compilers / Runtimes for Local Coding Test Execution**:
   - **Python** (`python`) & **JavaScript** (`node`) work automatically via your installed Python and Node.js runtimes.
   - **Java** *(optional, for local Java grading)*: JDK 17+ (`javac` and `java` on `PATH`).
   - **C++** *(optional, for local C++ grading)*: MinGW-w64 / MSYS2 (`g++` on `PATH`).
   - *Note*: If `javac` or `g++` is not installed locally, the backend automatically falls back to the Piston execution API when online.
4. **AI Model (Optional)**:
   - **Anthropic API Key**: Paste your `ANTHROPIC_API_KEY` in `.env`, **OR**
   - **Local Ollama**: Install [Ollama](https://ollama.com/) and run `ollama pull llama3.2:1b`.
   - *Note*: Even without an API key or Ollama running, the built-in deterministic academic synthesis engine (`FAST_SYNTHESIS_FIRST=1`) works out of the box.

---

## 🚀 Step-by-Step Setup in VS Code (Windows PowerShell)

Open the project folder in **VS Code** (`File > Open Folder...`), open a new terminal (`Ctrl + Shift + \``), and run the following commands:

### Step 1: Create & Activate the Python Virtual Environment and Install Dependencies

```powershell
# 1. Create a virtual environment in the project root
python -m venv venv

# 2. Activate the virtual environment (Windows PowerShell)
.\venv\Scripts\Activate.ps1

# 3. Install Python backend packages
pip install -r requirements.txt
```

### Step 2: Copy `.env.example` to `.env` and Configure Your API Key

```powershell
# Copy the example environment files
Copy-Item .env.example .env
Copy-Item backend\.env.example backend\.env
Copy-Item frontend\.env.example frontend\.env
```

Open `.env` (and/or `backend\.env`) in VS Code and paste your Anthropic API key if you have one:

```env
ANTHROPIC_API_KEY=sk-ant-your-real-api-key-here
VITE_API_URL=http://localhost:8000
```

*(If you leave `ANTHROPIC_API_KEY` as the placeholder, the backend automatically uses local Ollama at `http://127.0.0.1:11434` and the built-in fast academic synthesis engine.)*

### Step 3: Start the FastAPI Backend (Port `8000`)

In **Terminal 1** (with `venv` activated):

```powershell
cd backend
python -m uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

*(Or from the project root: `python run.py`)*

### Step 4: Install & Start the React/Vite Frontend (Port `5173`)

Open a second terminal (**Terminal 2**) in VS Code:

```powershell
cd frontend
npm install
npm run dev
```

---

## ⚡ One-Click Startup in VS Code

Instead of running two terminals manually, you can start both servers together using the included `.vscode/` configuration:

- **Option A (Tasks)**: Press `Ctrl + Shift + B` (or click **Terminal > Run Task...** and select **`🚀 Run Full Stack (Backend + Frontend)`**).
- **Option B (Run & Debug)**: Open the **Run and Debug** sidebar (`Ctrl + Shift + D`), select **`🚀 Full Stack (Backend + Frontend)`** from the dropdown, and press **`F5`**.

---

## 🌐 Local Links & Default Login Credentials

Once both servers are running, Ctrl+Click any of these links in your terminal or open them in your browser:

| Service | Local URL | Description |
| :--- | :--- | :--- |
| **Main Application (Frontend)** | **[http://localhost:5173](http://localhost:5173)** | Full KCE Question Paper & Assessment Portal |
| **React Status Dashboard** | **[http://localhost:5173/react](http://localhost:5173/react)** | React + Vite connection status & launcher |
| **FastAPI Backend (Direct)** | **[http://localhost:8000](http://localhost:8000)** | Direct FastAPI server on port 8000 |
| **Swagger API Docs** | **[http://localhost:8000/docs](http://localhost:8000/docs)** | Interactive OpenAPI / Swagger UI |

### Default Faculty Login Credentials
- **Email / Username**: `karpagam@kce.ac.in`
- **Password**: `karpagam`

---

## 🔧 Troubleshooting (Windows)

### 1. PowerShell Virtual Environment Activation Error (`running scripts is disabled on this system`)
If `.\venv\Scripts\Activate.ps1` shows an `PSSecurityException` error in Windows PowerShell, run this command once in PowerShell and try again:
```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```
Alternatively, you can run the virtual environment's Python directly without activating:
```powershell
.\venv\Scripts\python.exe -m uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

### 2. Port `8000` or `5173` Already in Use (`[Errno 10048]`)
If another process is using port `8000` or `5173`, find and stop it in PowerShell:
```powershell
# Free port 8000
Get-NetTCPConnection -LocalPort 8000 -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }

# Free port 5173
Get-NetTCPConnection -LocalPort 5173 -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
```

### 3. Missing API Key or Ollama Not Running
- You do **not** need a paid API key to run the portal locally. When `FAST_SYNTHESIS_FIRST=1` is set in `.env` (enabled by default), syllabus question paper generation and MCQ/coding test generation work immediately offline.
- To use Anthropic Claude, paste your key into `ANTHROPIC_API_KEY=` in `.env` and restart the backend.
- To use local Ollama, start Ollama (`ollama serve`) and ensure `llama3.2:1b` is pulled (`ollama pull llama3.2:1b`).

### 4. CORS or Connection Refused on `http://localhost:5173`
- Make sure the FastAPI backend is running on port `8000` **before** or alongside the Vite dev server on port `5173`.
- FastAPI CORS is pre-configured in `backend/main.py` for `http://localhost:5173` and `http://127.0.0.1:5173`, and `frontend/vite.config.js` proxies API and portal routes to `VITE_API_URL` (`http://localhost:8000`).
