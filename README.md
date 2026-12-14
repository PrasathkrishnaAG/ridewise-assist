# RideWise Assist

A production-oriented conversational AI assistant for **RideWise Mobility Pvt. Ltd.** (Bengaluru two-wheeler & EV rentals), serving **Customers** and **Support Agents** over RideWise's operational SQLite database (`data/ridewise.db`) and five policy documents (`RW-POL-01` through `RW-POL-05`).

---

## Architecture Overview

```mermaid
flowchart LR
    U["User (Customer / Support Agent)"] --> UI["Login & Chat Web UI<br/>(static/index.html, app.js)"]
    UI --> API["FastAPI Server + HMAC Cookie Auth<br/>(app.py, src/auth.py)"]
    API --> AG["Role-Scoped Tool Agent<br/>(src/agent.py • gpt-6-luna)"]
    AG --> POL["Structured Policy Store & BM25 Retriever<br/>(src/policies.py • policies/docs/*.md)"]
    AG --> DB["RBAC Read-Only SQLite Layer<br/>(src/db.py • mode=ro)"]
    DB --> CALC["Deterministic Policy & Math Engine<br/>(src/calculator.py)"]
    DB --> SQLITE[("data/ridewise.db<br/>(Unmodified)")]
```

### Key Components
- **`app.py` & `src/auth.py`**: FastAPI server with HMAC-signed `HttpOnly` session cookies (`rw_session`). Enforces role identity (`customer` scoped to `customer_id`, or `support_agent`) and conversation isolation.
- **`src/agent.py`**: OpenAI-compatible orchestrator targeting NeoStats `gpt-6-luna` (`extra_body={"reasoning_effort": "none"}`, `max_completion_tokens`, exponential-backoff retries, and local policy fallback if rate-limited). Returns auditable tool-call & citation traces.
- **`src/db.py`**: Opens `data/ridewise.db` strictly read-only (`?mode=ro` + `PRAGMA query_only = ON`). Enforces customer ownership in Python & SQL for every customer-scoped query, blocks non-`SELECT` SQL, and restricts operational SQL/anomaly tools to `support_agent` sessions.
- **`src/calculator.py`**: Deterministic Python implementation of UTC→IST conversion, rental pricing with 24h daily cap, v1 vs. v2 cancellation cutoff (`2026-06-30 18:30:00 UTC` / `1 July 2026 00:00 IST` by `booked_at`), GOLD 30-min grace period, EV `<10%` low-battery fee, damage claim filtering, and 18% GST.
- **`src/policies.py` & `policies/docs/*.md`**: Section-indexed policy Markdown files (including transcriptions of scanned-image Annexures and Figure rules from the PDFs) indexed with an in-memory BM25 retriever and persisted to `policies/policy_chunks.json`.
- **`static/`**: Clean, accessible Login + Chat Web UI with role switching, `+ New Conversation` reset, sample prompts, and a collapsible **Sources & Verification** panel under every assistant response.

---

## Local Setup & Run (< 5 Minutes)

### 1. Prerequisites
- Python **3.10+** (verified on Python 3.13)
- NeoStats-hosted LLM credentials (`OPENAI_API_KEY`, `OPENAI_MODEL=gpt-6-luna`)

### 2. Install Dependencies
```bash
pip install -r requirements.txt
```

### 3. Configure Environment Variables
Copy `.env.example` to `.env` and fill in the NeoStats LLM credentials:
```bash
cp .env.example .env
```
Edit `.env`:
```env
OPENAI_API_KEY=<your_neostats_api_key>
OPENAI_MODEL=gpt-6-luna
RIDEWISE_DB_PATH=data/ridewise.db
POLICY_STORE_PATH=policies/policy_chunks.json
SESSION_SECRET=replace_with_random_secret
AGENT_DEMO_PASSCODE=ridewise-ops
HOST=127.0.0.1
PORT=8000
```
> **Security Note:** `.env` is gitignored. Never commit API keys or secrets.

### 4. Start the Application
```bash
python3 app.py
```
Open **`http://127.0.0.1:8000`** in your browser.

### 5. Signing In (Evaluator Guide)
- **Customer session**: Select the **Customer** tab and enter any valid `customer_id` (e.g., `CUST0001`). Leave the optional phone last-4 field blank for quick evaluator access.
- **Support Agent session**: Select the **Support Agent** tab and enter passcode `ridewise-ops` (or click **Auto-fill evaluator Support Agent passcode**).
- Click **+ New Conversation** in the top bar at any time to reset conversation state, or **Switch Role / Sign Out** to change roles.

---

## Verification & Tests
Run the automated unit, RBAC, and FastAPI integration test suite:
```bash
python3 -m unittest -v tests/test_ridewise.py
```

---

## Repository Layout
```text
├── app.py                     # FastAPI web server & auth/chat APIs
├── requirements.txt           # Python dependencies
├── .env.example               # Environment variable template
├── data/                      # Unmodified RideWise database, dictionary & 5 PDFs
├── policies/
│   ├── docs/                  # Section-indexed Markdown policy documents
│   └── policy_chunks.json     # Auto-generated policy section index
├── src/
│   ├── agent.py               # Tool-using LLM agent with retry & guardrails
│   ├── auth.py                # HMAC-SHA256 signed session tokens
│   ├── calculator.py          # Deterministic pricing, refund, penalty & GST engine
│   ├── db.py                  # Read-only RBAC-enforced SQLite layer
│   └── policies.py            # BM25 policy retriever with clause citations
├── static/                    # Accessible HTML/CSS/JS Login & Chat UI
└── tests/
    └── test_ridewise.py       # Unit, RBAC, boundary & API tests
```
