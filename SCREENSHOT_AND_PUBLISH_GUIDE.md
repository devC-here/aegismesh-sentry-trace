# Sentry AI Agent Tracing Challenge — 5-Minute Screenshot & Publish Runbook

**Challenge:** DEV × Sentry AI Agent Tracing Challenge (`#sentrychallenge`)  
**Prize Pool:** `$3,000 USD` (`3 × $1,000 USD` cash + DEV++ membership + exclusive badge)  
**Hard Deadline:** **December 27, 2026, 23:59 PST** (`December 28, 2026, 13:29 IST`)  
**Winners Announced:** January 7, 2027  
**Target Post File:** [DEV_POST_SENTRY_CHALLENGE.md](file:///d:/PROJECT/BROWSER/BROWSER-AUTO/sentry-agent-challenge/DEV_POST_SENTRY_CHALLENGE.md)

> Zero secrets belong in Git or screenshots. Never commit `.env`, `SENTRY_DSN`, or any API key. Never show your browser address bar/tabs containing tokens when taking screenshots.

---

## Step 1 — Create Free Sentry Python Project & Copy `SENTRY_DSN` (~1 min)

1. Open [https://sentry.io](https://sentry.io) and sign up or log in for free via **GitHub SSO** (`devC-here`).
2. Create a new project:
   - Platform: **Python**
   - Project name: `aegismesh-sentry-trace` (or any clean name)
   - Alert frequency: default is fine
3. Copy the generated **`SENTRY_DSN`** (`https://<key>@<org>.ingest.<region>.sentry.io/<project_id>`).

---

## Step 2 — Choose Provider: Zero-Cost Replay vs. Optional Live Gemini (~30 sec)

- **Default (Recommended for instant `$0` reproducibility):** `--provider replay`
  - Uses deterministic local replay fixtures + real in-memory SQLite execution to emit **authentic OpenTelemetry `gen_ai.*` spans** directly to your Sentry project with **`$0` API spend**.
  - Matches the committed `trace_report.json` numbers verbatim.
- **Optional (Live LLM traces):** `--provider gemini`
  - Create a free-tier API key in [Google AI Studio](https://aistudio.google.com/apikey) (`GEMINI_API_KEY`).
  - If you run `--provider gemini`, **update the numbers table in `DEV_POST_SENTRY_CHALLENGE.md`** from `trace_report_gemini.json` and disclose live Gemini traces honestly.

---

## Step 3 — Configure `.env` & Send Real Traces to Sentry (~1 min)

Run these commands in **Windows PowerShell**:

```powershell
cd D:\PROJECT\BROWSER\BROWSER-AUTO\sentry-agent-challenge
Copy-Item .env.example .env
notepad .env
```

In `.env`, paste your DSN (and leave `GEMINI_API_KEY` blank unless running live Gemini):

```env
SENTRY_DSN=https://YOUR_KEY@YOUR_ORG.ingest.us.sentry.io/YOUR_PROJECT_ID
SENTRY_ENVIRONMENT=dev-challenge
# Optional only if running --provider gemini:
# GEMINI_API_KEY=your_key_here
```

Save `.env`, then send both the **`buggy`** and **`fixed`** 3-turn agent traces to Sentry:

```powershell
.venv\Scripts\python -m aegismesh_sentry.cli run --mode both --provider replay --out trace_report.json
```

*(Optional live Gemini run, only if you added `GEMINI_API_KEY`)*:

```powershell
.venv\Scripts\python -m aegismesh_sentry.cli run --mode both --provider gemini --out trace_report_gemini.json
```

Confirm the terminal output prints **both** conversation IDs (one for `buggy`, one for `fixed`), verifies SQLite net revenue **`$1,075.00`**, and flushes cleanly to Sentry. Wait ~15–30 seconds for Sentry ingestion to populate the UI.

*(Optional — run local tests to confirm everything is green)*:

```powershell
$env:OPENBLAS_NUM_THREADS="1"
.venv\Scripts\pytest -v
```

---

## Step 4 — Capture Exactly 4 Sentry UI Screenshots (~2 min)

Save images locally in a scratch folder (do **not** commit personal account screens; upload directly into DEV's editor). Crop cleanly to the Sentry content panel — **hide `.env`, DSN strings, or unrelated browser tabs**.

| # | Placeholder in Post | Sentry Navigation Path | What MUST Be Clearly Visible | Suggested Filename |
|---|---|---|---|---|
| **1** | `[INSERT SENTRY SCREENSHOT 1]` | **Dashboards → AI Agents** *(Overview / Models / Tools tabs — also reachable via `Explore → Agents`)* | Side-by-side / visible delta covering **both** `buggy` and `fixed` runs: total tokens, model usage split (flagship vs. lightweight tier), tool invocations/errors, latency, and estimated cost drop | `01-sentry-ai-agents-dashboard.png` |
| **2** | `[INSERT SENTRY SCREENSHOT 2]` | **Explore → Traces → AI Spans** (open the **`buggy`** run waterfall) | Full span tree (`gen_ai.invoke_agent` → `gen_ai.chat` & `gen_ai.execute_tool`) showing the **silent `{"ok": false}` broken tool-call retry loop**, raw table-dump token bloat, flagship tier model, and **duplicate uncached `inspect_schema` calls** across turns | `02-sentry-waterfall-buggy.png` |
| **3** | `[INSERT SENTRY SCREENSHOT 3]` | **Explore → Traces → AI Spans** (open the **`fixed`** run waterfall) | Clean span tree showing zero silent retry loops, compacted context token count, **single cached schema lookup** reused across turns, lightweight-tier routing on trivial turns, and the SQLite verification span confirming **`$1,075.00`** net revenue | `03-sentry-waterfall-fixed.png` |
| **4** | `[INSERT SENTRY SCREENSHOT 4]` | **Explore → Agents → Conversations** | All **3 conversation turns** (`triage` → `patch_and_verify` → `audit_signoff`) stitched into one session transcript via **`gen_ai.conversation.id`**, showing messages, tool calls, and final audited response | `04-sentry-conversations-thread.png` |

> **Tip for Screenshot #1:** Filter the Sentry time range to **`Last 1H`** so your `buggy` and `fixed` runs dominate the charts cleanly without clutter. If you want an extra visual punch for Screenshot #2, click one failed `execute_tool` span in the right-hand inspector drawer so the `{"ok": false, ...}` payload is readable right next to the waterfall!

---

## Step 5 — Push Clean Repo & Publish on `dev.to` (~1 min)

### 5a. Publish Source Repo (Optional but Recommended by DEV Template)
1. Double-check `.gitignore` excludes `.venv/`, `.env`, `__pycache__/`, `.pytest_cache/`.
2. Create a fresh public GitHub repo under `devC-here` (for example `aegismesh-sentry-trace`), verify `git status` shows **no `.env` file**, and push `sentry-agent-challenge/`.
3. *(Done)* `[GITHUB_REPO_URL]` in `DEV_POST_SENTRY_CHALLENGE.md` is already set to `https://github.com/devC-here/aegismesh-sentry-trace`.

### 5b. Pre-Publish DEV Community Checklist
Before clicking **Publish** at `https://dev.to/new`:

- [ ] Frontmatter / metadata has required tag **`sentrychallenge`** (plus `ai`, `observability`, `python`).
- [ ] All **4 Sentry UI screenshots** uploaded via DEV's image uploader, replacing `[INSERT SENTRY SCREENSHOT 1..4]` (no broken local paths!).
- [ ] **Working demo / video links live & tested in incognito:**
  - Live `AegisMesh` interactive demo: `https://devc-here.github.io/aegismesh/`
  - Walkthrough video: `https://youtu.be/4EKPwiW0f7k`
  - Source repository: `https://github.com/devC-here/aegismesh-sentry-trace` (public, live).
- [ ] **Honest telemetry disclosure checked:**
  - State clearly whether uploaded traces came from `--provider replay` (deterministic local execution emitting real `gen_ai.*` spans to Sentry with documented tier pricing estimates) **or** live `--provider gemini` API calls.
  - Never present estimated USD tier rates as an invoice/bill from an API provider.
- [ ] **Every metric matches `trace_report.json` verbatim** (if you re-ran with Gemini, update the tables & text to match `trace_report_gemini.json` verbatim).
- [ ] **All official submission template sections present:** What I Built, Demo, Code, How I Traced My Agent with Sentry, What the Traces Showed, Traces and Screenshots, and Bonus (Conversations, Broken Tool Calls & Wasted Tokens).
- [ ] **Secrets scan:** confirm zero DSN keys, zero API keys, and zero personal passwords/emails appear in the markdown text or screenshots.
- [ ] **Published before deadline:** **`Dec 27, 2026 23:59 PST`** (`Dec 28, 2026 13:29 IST`). Note: `published: false` in the draft frontmatter prevents accidental premature publishing — switch to `published: true` only after screenshots are uploaded!
