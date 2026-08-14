# 🎓 Karpagam College of Engineering (KCE) — Autonomous Question Paper Generator & Proctored Assessment Portal

[![Python](https://img.shields.io/badge/Python-3.9%2B-blue.svg?logo=python)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100%2B-009688.svg?logo=fastapi)](https://fastapi.tiangolo.com/)
[![Ollama](https://img.shields.io/badge/Ollama-Llama_3.2-black.svg)](https://ollama.ai/)
[![TensorFlow.js](https://img.shields.io/badge/TensorFlow.js-BlazeFace-FF6F00.svg?logo=tensorflow)](https://www.tensorflow.org/js)
[![Institution](https://img.shields.io/badge/Institution-Karpagam_College_of_Engineering-orange.svg)](https://kce.ac.in)

> **An AI-Powered Question Paper Generation & Online Proctored Assessment Suite** custom-engineered for **Karpagam College of Engineering (Autonomous), Coimbatore**. Built with high-speed local LLM execution via Ollama (Llama 3.2), automated Piston code execution sandboxing, and real-time AI webcam proctoring.

---

## 📌 Short Repository Summary (For GitHub About Section)

```
🎓 AI-powered Autonomous Question Paper Generator & Proctored Assessment Portal built for Karpagam College of Engineering (KCE). Features ultra-fast local Ollama Llama 3.2 syllabus parsing (~2s), official autonomous exam paper formatting, and real-time AI webcam proctoring with automated code execution via Piston.
```

---

## 🌟 Key Features

### 📄 1. Autonomous Syllabus Question Paper Generator
* **🚀 Ultra-Fast Ollama Llama 3.2 Generation**: Parallelized unit processing (`ThreadPoolExecutor`) generates complete 100-mark question papers in **~2–3 seconds**.
* **📚 PDF Syllabus Extraction**: Drag & drop syllabus PDF parsing into structured units and topics.
* **🎯 CIA 1 & CIA 2 Unit 3 Topic Boundary Selector**: Interactively choose the exact topic where CIA 1 ends or CIA 2 begins.
* **✍️ 100% Official KCE Autonomous Formatting**: Replicates physical exam papers with:
  * Register Number line & Question Paper Code
  * Institutional KCE Emblem Letterhead
  * **PART-A**: 10 Short Questions (2 Marks Each = 20 Marks)
  * **PART-B**: 5 Either/Or Choice Long Questions (16 Marks Each = 80 Marks) with subparts (`a) i)`, `b) i)`) and right-aligned mark brackets (`(8)`, `(12)`).
* **✏️ Interactive Inline AI Editor**: Modify question text directly or use AI prompts (e.g., *"make it harder"*, *"focus on real-world application"*) to regenerate individual questions.

### 🧪 2. Proctored Coding Assessment Platform
* **🧪 Sample & Hidden Test Cases**:
  * Displays visible **Sample Test Case 1** and **Sample Test Case 2** with input & expected output comparison.
  * **`▶ Run Code` Action Button**: Sandboxed execution against Piston API (`/api/run-sample-tests`) returning instant pass/fail badges (`✅ Passed` / `❌ Failed`).
  * **🔒 Hidden Test Cases**: Evaluated automatically upon final test submission.
* **🔒 Strict AI Proctoring Engine**:
  * **Webcam Proctoring**: Powered by TensorFlow BlazeFace & Coco-SSD.
  * **Automated Violation Flags**: Auto-submits exam upon multiple person detection, phone/device detection, screenshot attempts, or tab switching.

### 🎨 3. Official Institution UI Design System
* Customized matching **Karpagam College of Engineering (`https://kce.ac.in`)** and DigiiCampus portal (`kce.digiicampus.com`):
  * **Primary Palette**: Terracotta Orange (`#C1652E`) for CTAs, active tabs, and table headers.
  * **Secondary Palette**: Deep Teal Navy (`#1B3B4B`) for headings and institutional text.
  * **Section Background**: Warm Off-White (`#EFEDE5`) & Light Gray (`#F1F1F1`) navbar.
  * **Authentic Branding**: Full-screen KCE sunny campus hero image and official high-resolution KCE logo emblem.

---

## 🛠️ Tech Stack & Architecture

| Layer | Technologies Used |
| :--- | :--- |
| **Backend Framework** | FastAPI, Uvicorn, Python 3.10 |
| **AI LLM Engine** | Ollama (Local `llama3.2:3b` with parallel ThreadPoolExecutor) |
| **Code Execution Sandbox** | Piston API Engine (Python, JS, Java, C++, C) |
| **Computer Vision Proctoring** | TensorFlow.js, BlazeFace, Coco-SSD |
| **Frontend & UI** | Jinja2 Templates, Vanilla CSS Design System, Monaco Editor |
| **PDF Processing** | PyPDF |

---

## 📂 Project Architecture

```
kce_questionpaper_generator_v3/
├── README.md                           # Documentation & GitHub Guide
├── run.py                              # One-click Server Launcher Script
├── requirements.txt                    # Project Dependencies
└── app/
    ├── main.py                         # FastAPI Web App & Endpoints
    ├── config.py                       # Ollama LLM High-Speed Parameters
    ├── paper_generator.py              # Parallel Unit Section Paper Generator
    ├── syllabus_parser.py              # PDF Syllabus Extractor
    ├── generate_test.py                # Coding Test Generator
    ├── code_harness.py                 # Piston Sandbox Execution Harness
    ├── chat_history.py                 # Session History Manager
    │
    ├── routers/
    │   ├── syllabus.py                 # Syllabus Upload API Router
    │   └── test_taking.py              # Proctored Test Taking Router
    │
    ├── templates/
    │   ├── chat.html                   # Main KCE Portal & Question Paper Workspace
    │   ├── login.html                  # DigiiCampus Portal Sign-In Page
    │   └── test.html                   # Proctored Candidate Assessment Page
    │
    └── static/
        ├── images/
        │   ├── kce_logo.png            # Official KCE Logo Banner (PNG)
        │   ├── kce_logo.svg            # Official KCE Logo Banner (Vector SVG)
        │   └── kce_campus_bg.jpg       # Official KCE Sunny Campus Background
        └── js/
            └── history_tab.js          # History Tab Controller
```

---

## 🚀 Quick Start Guide

### 1. Prerequisites
- [Python 3.9+](https://www.python.org/)
- [Ollama](https://ollama.ai/) running locally:
  ```bash
  ollama run llama3.2:3b
  ```

### 2. Installation
Clone the repository and install dependencies:
```bash
git clone https://github.com/YOUR_USERNAME/kce-questionpaper-generator.git
cd kce-questionpaper-generator
python -m venv venv
.\venv\Scripts\activate      # Windows
pip install -r requirements.txt
```

### 3. Running the Portal
Run the one-click server script:
```bash
python run.py
```

### 4. Access URLs
* 🏠 **Main Portal**: `http://localhost:8000/chat`
* 🔑 **Login Portal**: `http://localhost:8000/login`

---

## 📄 License & Attribution
Designed & Developed for **Karpagam College of Engineering (Autonomous)**.  
Built for academic assessment automation and proctored coding evaluation.
