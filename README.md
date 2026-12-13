# job-agent

Automated LinkedIn job discovery, LLM-powered scoring, and browser-based application tool for data engineering roles.

Job-agent searches for matching roles, evaluates them against your resume and preferences using Ollama or OpenAI, and prepares supported application forms for your review.

---

## Features

- **Resume parsing** — extracts skills, domains, years of experience, and leadership signals from a PDF resume
- **Multi-keyword LinkedIn search** — searches across multiple job titles and deduplicates results
- **LLM-powered scoring** — evaluates jobs across six weighted dimensions using Ollama or OpenAI:
  - Technical fit (35%)
  - Seniority match (25%)
  - Leadership & architecture (15%)
  - Location fit (10%)
  - Domain fit (10%)
  - Growth opportunity (5%)
- **Google Sheets export** — pushes scored results to a Google Sheet for review
- **Browser-based application automation** — navigates LinkedIn Easy Apply and external ATS forms, fills candidate fields, uploads your resume, and stops before final submit
- **Job history tracking** — remembers which jobs have been seen, scored, or applied to across runs
- **Persistent browser session** — LinkedIn login persists between runs via a local Chromium profile

## Faster discovery and OpenAI rollout

### Persistent memory and application experience

Discovered LinkedIn summaries, fetched descriptions, feed snapshots and valid
analyses are archived locally as content versions in `discovery_cache.sqlite3`.
An unchanged analysis input reuses the saved response indefinitely; numeric
scores are still recomputed with the current rules. A changed description,
resume/profile, prompt, model or model options gets a different analysis key.
Description/feed freshness limits remain in effect: old content is retained
for history, while discovery refreshes stale sources. Application preparation
always observes the live page. Search pages are not replayed as if still current.

The production browser agent also records outcomes for known field fills and
selections in ignored `agent_experience.sqlite3`. Its memory stores hashed
site/form/field patterns and strategy outcomes, never candidate answers or
reusable credentials. Verified successes promote a strategy; failed strategies
move behind alternatives. Available strategies are direct execution, a short
wait, and scrolling the known field into view. Every preparation is followed
by fresh observation, planning and safety checks. Retries remain bounded.
This is experience-based recovery, not model fine-tuning or a guarantee that
every failure is recoverable. Unknown answers, validation conflicts, login,
CAPTCHA and final submission still use the existing human-review rules.
Successful actions do not create new field mappings or invented answers.

Application-run records now use a lock and atomic replacement so concurrent
writes retain every attempt. Existing application eligibility and retry rules
are preserved; learning does not schedule unattended applications or reapply
to completed jobs. Older attempts remain diagnostic history; they cannot prove
which recovery worked if that evidence was never recorded.

```powershell
.\venv\Scripts\python.exe .\agent_memory.py
```

This imports remaining legacy cache entries into the version archive and shows
saved-version/reuse counts and recovery outcomes, without making model calls
or changing job-result exports. The AI Assistant direct command `agent_memory.py`
runs this report too. Previously overwritten data cannot be reconstructed;
existing discovery run checkpoints remain available in `discovery_state.sqlite3`.
Memory stays local and is ignored by Git; no automatic archive deletion is performed.

### Local Ollama efficiency

Ollama needs no paid API credit. Local retrieval is enabled by default for
resume profiles larger than 6,000 characters: a deterministic BM25-style
keyword retriever selects up to eight source excerpts with a 4,500-character
evidence budget, while retaining skills and core metadata. Short profiles stay
intact. Job descriptions stay intact. This avoids a second embedding model or
vector database competing for memory with Qwen. Large core metadata can exceed
the evidence budget; it is not silently truncated.

Partial resume excerpts cannot prove a missing skill. The prompt states that
limitation and any resulting `Apply` recommendation becomes `Review`. The
complete profile hash invalidates cached analysis when even an unselected
section changes. Set `JOB_AGENT_OLLAMA_RETRIEVAL=false` to restore full-profile
prompts. Existing exact analysis caches remain usable for unchanged prompts.

Ollama receives the expected JSON schema to constrain output, and token-limit
responses are rejected instead of cached as complete. Each model response logs
load time, input/output token counts and inference time in ignored
`logs/ollama_metrics.jsonl`; prompts and candidate values are excluded. This
helps distinguish cold model loading from prompt processing and generation.
Keep one local analysis worker; parallel requests to the same local model can
compete for memory. `JOB_AGENT_QUEUED_DISCOVERY=true` lets the browser continue
reading descriptions while that worker analyzes earlier jobs, with durable
checkpoints. Set it to false to return to the sequential discovery workflow.

### Provider selection

Existing installations keep their Ollama workflow until explicitly switched.
The new discovery mode separates description reading from analysis: the browser
reads on its own thread while a bounded pool analyzes completed descriptions.
Only one writer updates results. OpenAI defaults to three analysis workers;
Ollama uses one to avoid overloading a local model. Keyword and source budgets
share the overall job limit so the first search cannot consume every result.

Install the additional dependencies in the **job-agent** virtual environment:

```powershell
.\venv\Scripts\python.exe -m pip install openai python-dotenv requests
```

Put `OPENAI_API_KEY=...` in this project's ignored `.env`; never paste a key into
job text, source files, or chat. A project-local key takes precedence over an
inherited key. Validate and activate with:

```powershell
.\venv\Scripts\python.exe .\openai_check.py --activate
```

The check sends only fictional connection-test data. It enables OpenAI and the
queue **only after success**, preserving other `.env` settings. It checks the
bulk model; enabling a different review model also requires access to that model.
New job-agent processes launched by AI Assistant read this same configuration.
Normal environment variables override `.env` settings except the project key.
Once enabled, job text and the parsed resume/preferences are sent to OpenAI for
analysis with `store=false`. Existing application-form values remain local.

Defaults use `gpt-6-luna` for bulk analysis and `gpt-6.2-sol` for optional
shortlist review. See [.env.example](.env.example) for model, concurrency, timeout,
retry and budget settings. `JOB_AGENT_REVIEW_TOP_N=5` enables one stronger-model
review of the top five jobs; the default is zero. Review may reorder a shortlist
or request human review, but cannot promote eligibility or alter numeric scores.
An unavailable review preserves the completed bulk results.

```powershell
# Existing UI buttons still work. A search goal is also available from the CLI:
.\venv\Scripts\python.exe .\discovery.py --goal "Find remote data engineer jobs in India from the last 24 hours" --limit 10
# Test the resumable pipeline with your current provider:
.\venv\Scripts\python.exe .\discovery.py --queued --limit 5
# Inspect durable progress and recorded API usage:
.\venv\Scripts\python.exe .\discovery_status.py
```

Search plans are bounded and cached. Explicit remote and age filters are passed
to LinkedIn; invented locations and arbitrary URLs are rejected. Cloud scoring
requires short evidence quotes from the posting and resume. Unsupported matches
become unknown. Mandatory unknowns, location uncertainty and seniority
uncertainty cannot become `Apply`. Scores still use the existing six dimensions
and output fields, so exports and the application selector remain compatible.

Runs save per-job states in ignored `discovery_state.sqlite3` and progress in
`discovery_status.json`. Rerunning the same search within six hours resumes an
interrupted or partial run and skips completed analyses. Descriptions have a
six-hour cache and analyses a permanent exact-input archive keyed by profile, prompt, model,
schema and job content. Changing those inputs invalidates the analysis.
Partial runs retain earlier exports alongside new successes; the durable
history preserves application progress on rediscovery.

API budgets default to 75 requests and 1,000,000 **conservatively reserved text
tokens per run**, including retries. Reservations are saved before each request
and retained on resume; this is a usage guard, not an exact currency limit.
Actual input, output and cached tokens are reported separately. Rate and server
failures get bounded retries. Authentication, model-access and exhausted-quota
errors stop further work, retaining pending descriptions. After fixing the
cause, rerun; increase a depleted run budget explicitly when needed. There is
no automatic provider fallback that could silently change scoring.

To roll back, set `JOB_AGENT_LLM_PROVIDER=ollama` and
`JOB_AGENT_QUEUED_DISCOVERY=false` in local `.env` (and remove conflicting process
environment overrides). Existing caches, browser sessions and history stay usable.

### Optional company feeds and explicit feedback

`JOB_AGENT_GREENHOUSE_BOARDS` and `JOB_AGENT_LEVER_SITES` accept comma-separated
company board slugs. Empty lists disable these sources. Each uses a cached,
read-only public feed to fetch full descriptions without browser navigation;
only configured companies are searched. Lever's global endpoint is supported.
Greenhouse does not expose a publication date in this feed, so its update time
is never presented as a posting date; unknown dates cannot prove a last-24-hours
match. These discovery feeds do not add application support for other ATSs.

Record a preference for an exact posting locally:

```powershell
.\venv\Scripts\python.exe .\discovery_status.py feedback --url "https://example.com/jobs/123" --decision shortlist --reason "Prefer this role"
```

Use `reject` to exclude that posting or `reset` to remove feedback. Shortlisting
changes ordering, never scores or submission permissions. Broader exclusions
are opt-in under `discovery_filters` in local `candidate_profile.json`, e.g.
`{"excluded_title_terms":["intern"],"excluded_companies":["Example"],"remote_only":true}`.
Unknown location details pass through for review rather than being guessed.

For the local AI Assistant dashboard integration:

```powershell
.\venv\Scripts\python.exe .\scripts\update_ai_assistant_discovery.py --project C:/AI/Projects/ai-assistant
```

The guarded installer backs up the two supported files and leaves existing
commands intact. Restart AI Assistant to load progress and provider details.
The direct command `discover jobs: Find remote data engineer jobs in India`
passes a goal to job-agent's selected provider. The separate general-purpose
AI Assistant **Plan** action retains its own model configuration.

## Application Automation Contract

In AI Assistant, **Apply Top Jobs** opens a **Needs your help** panel when an
application needs an answer or manual intervention. Use the answer once or
choose to remember it for the employer or future applications. The agent saves
remembered answers locally after verifying the field accepted them. It checks
the exact question, field type and available choices when reusing an answer.
Reusable answers expire after 30 days. Sensitive questions are handled once.

You can fix a step in the open browser and press **Resume after my changes**.
LinkedIn profile sharing has its own per-job approval. At verified final review,
the page remains open for up to 10 minutes so you can review and submit it yourself.
The panel does not accept a command to submit the application.

The production apply command uses one evidence-based browser-agent path. By
default, it never clicks a final submit control; instead it hands the
application back to you only after it reaches a verified review state. The
optional `--confirm-submit` mode asks for a fresh terminal confirmation at the
detected final control and submits only when you type `SUBMIT` for that exact
application.

`review_ready` requires proof that the form opened, every required field is
complete, any required resume upload succeeded, no validation errors remain,
and a final review/submit control is visible. Each run stores a redacted page
snapshot, action timeline, final URL, and screenshot in the local application
run record.

| ATS platform | Current capability |
|---|---|
| LinkedIn Easy Apply | Supported pre-submit flow |
| Workday | Supported pre-submit flow |
| Greenhouse | Supported pre-submit flow |
| Other ATS platforms | `unsupported` / manual handoff |

Run `python application_runs.py` to produce `application_metrics.json`. The
verified review-ready rate is calculated only from applications whose saved
evidence satisfies this contract; it is not inferred from a browser page load.

### Authentication and submission controls

Sign in manually once using the persistent local browser profile:

```powershell
.\venv\Scripts\python.exe .\login_linkedin.py
```

The agent never creates an account, enters credentials, handles MFA/CAPTCHA,
or uses a model to make identity or submission decisions. If a new account is
needed, create it yourself in the visible browser and complete email
verification before rerunning the agent. To generate a password for your own
password manager without saving it in this project:

```powershell
.\venv\Scripts\python.exe .\generate_password.py
```

Prepare applications without submitting (default):

```powershell
.\venv\Scripts\python.exe .\apply_top_jobs.py
```

Allow a submission only after the terminal displays the job and you type the
exact confirmation phrase at its final control:

```powershell
.\venv\Scripts\python.exe .\apply_top_jobs.py --confirm-submit
```

The selected model is used for job-fit analysis and may summarize unfamiliar questions for
human review. Deterministic code—not the model—controls ATS support, field
mapping, authentication walls, validation checks, passwords, and submission.

### Pre-submit authority matrix

| Situation | Agent authority | Condition |
|---|---|---|
| LinkedIn Easy Apply | Open and complete the supported form | Visible entry control; no final submit |
| Generic LinkedIn Apply | Open only after terminal `APPLY` confirmation | It can share your LinkedIn profile with the job poster |
| Workday / Greenhouse form | Fill known values, upload resume, click Next/Continue/Review | ATS URL is explicitly detected and every required value is known |
| Common required answer | Fill only if explicitly listed in `application_answers` | Never inferred from the resume or by Ollama |
| Unknown required question / custom assessment | Stop for review | Requires your answer |
| Login, account creation, MFA, CAPTCHA | Stop for you | Identity and verification remain manual |
| Salary, demographic, legal, or consent question | Stop for review | Requires deliberate user input for that application |
| Final submit | Prompt only with `--confirm-submit` | Requires exact terminal `SUBMIT` confirmation |

To allow common application answers, add only facts you have personally
confirmed to the ignored local `application_profile.json` file. For example:

```json
"application_answers": {
  "work_authorization": "Yes",
  "visa_sponsorship": "No",
  "relocation": "Yes",
  "notice_period": "30 days"
}
```

The model is never allowed to generate these answers. When enabled, its sole
fallback role is mapping an unfamiliar non-sensitive *label* to an already
known candidate field; it never receives candidate values or controls clicks.

---

## Architecture

```mermaid
flowchart TB
    subgraph Pipeline
        RP["run_pipeline.py"]
    end
    RP --> Stage1["Stage 1: Resume Parsing"]
    RP --> Stage2["Stage 2: Discovery & Scoring"]
    RP --> Stage3["Stage 3: Google Sheets Export"]
    RP --> Stage4["Stage 4: Apply (interactive)"]

    subgraph Stage1
        RPS["resume_parser.py"]
        PDF["resume.pdf"]
        RPO["resume_profile.json"]
        RPS --> PDF
        RPS --> RPO
    end

    subgraph Stage2
        LSJ["linkedin_score_jobs.py"]
        SC["scorer.py"]
        OC["ollama_client.py"]
        PM["prompts.py"]
        LH["job_history.py"]
        BS["browser_session.py"]
        JRO["job_results.json"]
        JRC["job_results.csv"]

        LSJ --> BS
        LSJ --> SC
        LSJ --> LH
        SC --> OC
        SC --> PM
        LSJ --> JRO
        LSJ --> JRC
    end

    subgraph Stage3
        GSE["google_sheets_export.py"]
        GSE --> JRC
    end

    subgraph Stage4
        ATJ["apply_top_jobs.py"]
        APO["applications.json"]
        APC["applications.csv"]
        SS["application_screenshots/"]
        BS2["browser_session.py"]
        LH2["job_history.py"]

        ATJ --> BS2
        ATJ --> LH2
        ATJ --> APO
        ATJ --> APC
        ATJ --> SS
    end

    RPO --> LSJ
    JRO --> ATJ
```

### Modules

| File | Role |
|---|---|
| `run_pipeline.py` | Orchestrator — runs the four pipeline stages sequentially |
| `resume_parser.py` | Extracts text from `resume.pdf`; builds a structured skill/domain profile |
| `linkedin_score_jobs.py` | Searches LinkedIn, scrapes job details, scores each via LLM |
| `scorer.py` | Builds scoring prompts, validates LLM responses, computes weighted scores |
| `ollama_client.py` | HTTP client for the local Ollama API with retry and JSON parsing |
| `prompts.py` | LLM prompt template for job scoring |
| `browser_session.py` | Launches a persistent Chromium context via Playwright |
| `apply_top_jobs.py` | Automates job applications through Easy Apply and external ATS forms |
| `job_history.py` | Tracks previously seen/applied jobs across runs |
| `google_sheets_export.py` | Uploads job results to Google Sheets |
| `config.py` | All tunable settings: paths, weights, thresholds, skill lists |

---

## Prerequisites

- **Python 3.11+**
- **Chrome** (or Chromium) installed on your system
- **Ollama** running locally with a model pulled (tested with `qwen3:8b`)

---

## Installation

```bash
# 1. Clone the repository
git clone https://github.com/ankit-shandilya/job-agent.git
cd job-agent

# 2. Create a virtual environment
python -m venv venv

# 3. Activate it
# Windows:
venv\Scripts\activate
# macOS / Linux:
source venv/bin/activate

# 4. Install dependencies
pip install -e .

# 5. Install Playwright browsers
playwright install chromium
```

---

## Configuration

### 1. Place your resume

Put `resume.pdf` in the project root.

### 2. Configure Ollama

```bash
# Pull the recommended model
ollama pull qwen3:8b
```

Override model or URL in `config.py` if needed:

```python
OLLAMA_MODEL = "qwen3:8b"              # or any Ollama model
OLLAMA_URL = "http://localhost:11434/api/generate"
```

### 3. Set up your candidate profile

Edit `candidate_profile.json`:

```json
{
  "years_of_experience": 11,
  "current_role": "Senior Data Engineer",
  "target_roles": ["Lead Data Engineer", "Principal Data Engineer"],
  "must_have_skills": ["Python", "SQL", "PySpark", "Databricks"],
  "preferred_skills": ["Azure", "GCP", "Airflow", "Kafka"],
  "preferred_locations": ["Bengaluru", "Remote"]
}
```

### 4. Set up your application profile

Edit `application_profile.json`:

```json
{
  "resume_path": "C:\\AI\\Projects\\job-agent\\resume.pdf",
  "candidate": {
    "first_name": "Your",
    "last_name": "Name",
    "email": "you@example.com",
    "phone": "+91 9999999999",
    "city": "Bengaluru",
    "country": "India",
    "current_title": "Senior Data Engineer",
    "years_of_experience": "11"
  },
  "safe_autofill": true,
  "stop_before_submit": true
}
```

### 5. (Optional) Google Sheets export

Create a Google Cloud service account, download its JSON key, and save it as `google_service_account.json` in the project root. Share your Google Sheet with the service account email.

Set the environment variable (optional):

```bash
set JOB_AGENT_SHEET_NAME=Job Tracker
```

### 6. LinkedIn search keywords

Edit `SEARCH_KEYWORDS` and `SEARCH_LOCATION` in `config.py`:

```python
SEARCH_KEYWORDS = [
    "Principal Data Engineer",
    "Lead Data Engineer",
    "Staff Data Engineer",
    "Senior Data Engineer",
]
SEARCH_LOCATION = "India"
JOB_LIMIT = 25
```

---

## Running the Pipeline

### First run: LinkedIn login

The first time you run any LinkedIn automation, you need to log in manually:

```bash
python linkedin_test.py
```

A Chrome window opens. Log in to LinkedIn (do **not** use "Continue with Google" — type your email and password directly). After logging in, press Enter in the terminal. Your session is saved to `browser-profile/` and reused for all subsequent runs.

### Full pipeline

```bash
python run_pipeline.py
```

This runs four stages:

1. **Resume parsing** — extracts your skills and experience from `resume.pdf`
2. **LinkedIn discovery & scoring** — searches for jobs, scrapes details, scores each against your profile using Ollama
3. **Google Sheets export** — uploads results (skips gracefully if not configured)
4. **Apply to top jobs** — prompts for confirmation, then opens top-N jobs and fills application forms

The script stops before any final submit button — you review and click manually.

### Individual stages

```bash
# Parse resume only
python resume_parser.py

# Search and score only
python linkedin_score_jobs.py

# Export to Google Sheets only
python google_sheets_export.py

# Apply to top jobs only (requires job_results.json)
python apply_top_jobs.py
```

---

## Scoring

Jobs are scored on a 0–100 scale. Scores determine a status bucket:

| Score range | Status |
|---|---|
| 90–100 | Apply |
| 80–89 | Review |
| 65–79 | Maybe |
| 0–64 | Reject |

The LLM evaluates each job across six weighted dimensions:

| Dimension | Weight | What it measures |
|---|---|---|
| Technical fit | 35% | Must-have and preferred skills from job description |
| Seniority | 25% | Role level match (Principal, Lead, Staff, Senior) |
| Leadership | 15% | Architecture ownership, mentoring, cross-functional work |
| Location | 10% | Bengaluru preferred, India acceptable, remote preferred |
| Domain | 10% | Supply chain, banking, pharma, financial services, healthcare |
| Growth | 5% | Modern tech exposure, strategic influence, career progression |

---

## Folder Structure

```
job-agent/
├── run_pipeline.py              # Pipeline orchestrator
├── config.py                    # All settings and constants
├── resume_parser.py             # PDF resume → structured profile
├── linkedin_score_jobs.py       # LinkedIn search + detail + scoring
├── scorer.py                    # LLM scoring logic
├── ollama_client.py             # Ollama HTTP client
├── prompts.py                   # LLM prompt templates
├── browser_session.py           # Playwright browser launcher
├── apply_top_jobs.py            # Application automation
├── job_history.py               # Job deduplication across runs
├── google_sheets_export.py      # Google Sheets upload
├── pyproject.toml               # Project metadata and dependencies
│
├── candidate_profile.json       # Your skills, locations, preferences
├── application_profile.json     # Your personal details for forms
├── resume.pdf                   # Your resume (you provide)
│
├── resume_profile.json          # Generated resume analysis
├── job_results.json             # Scored job results (JSON)
├── job_results.csv              # Scored job results (CSV)
├── applications.json            # Application records (JSON)
├── applications.csv             # Application records (CSV)
├── job_history.json             # Tracking across runs
│
├── application_screenshots/     # Screenshots from apply attempts
├── browser-profile/             # Persistent Chromium session
├── logs/                        # Runtime logs
├── interview_notes/             # (Future use)
│
├── linkedin_test.py             # Login helper
├── test_scorer.py               # Quick scorer test
├── linkedin_extract_test.py     # Extraction debug script
├── qwen_score_test.py           # Ollama connectivity test
│
├── venv/                        # Virtual environment
└── .gitignore                   # Git ignore rules
```

---

## Troubleshooting

### "No module named ..."

```bash
pip install -e .
playwright install chromium
```

### Ollama connection refused

Ensure Ollama is running:

```bash
ollama serve
```

Test connectivity:

```bash
python qwen_score_test.py
```

### LinkedIn login required

The browser session expires occasionally. Re-run the login helper:

```bash
python linkedin_test.py
```

Log in manually in the Chrome window, then press Enter.

### Job descriptions are empty

LinkedIn's DOM changes frequently. If descriptions are consistently empty, the CSS selectors in `linkedin_score_jobs.py` may need updating. Check that the detail page loads correctly by running the extraction test:

```bash
python linkedin_extract_test.py
```

### Discovery returns zero jobs through AI Assistant

AI Assistant runs the checkout configured by `JOB_AGENT_DIR`; its Direct Job
Command uses `discovery.py` before `apply_top_jobs.py`. Search supports both
classic LinkedIn cards and the component-based cards without job links.
Discovery waits for rendered results and distinguishes an explicit empty search
from sign-in, verification, and unreadable/loading pages. A source failure is
reported as an error and does not replace previous result exports with `[]`.

AI Assistant's `OLLAMA_URL` may point to `/api/chat`. The job-agent client
supports both that endpoint and the standalone `/api/generate` default.
It also honors `OLLAMA_TIMEOUT`, including AI Assistant's longer model timeout.
After discovery succeeds, run `apply top jobs`; the apply stage requires jobs
scored `Apply` at the configured threshold.

### Application forms are not filling

The production path is `apply_top_jobs.py` → `agent/agent.py`. The observer
focuses on the active dialog or application form, and shares the original
control locators with the executor so duplicate labels and punctuation do not
change the target. Native dropdowns match configured answers against both
option labels and values; accessible comboboxes and radio groups are supported.
Hidden resume inputs can be filled when their containing step is visible.

The loop re-observes after each action, retries transient failures, and stops
after three actions without observable progress. Longer forms have an
80-iteration budget. Unknown required answers and unresolved validation still
need human review. Check `application_screenshots/` and the saved action
timeline to locate the blocked step.

The regression suite includes local Chromium application pages with multiple
steps, delayed dropdown options, duplicate labels, hidden uploads, and recovery
after re-rendering. It never applies to live jobs:

```powershell
.\venv\Scripts\python.exe -m pytest -q
```

### Slow discovery or interrupted AI Assistant runs

Descriptions are read from LinkedIn; Ollama produces a short fit analysis.
The reader waits for description content instead of waiting for LinkedIn's
background network requests to finish. Model prompts contain the description
once, omit duplicated raw metadata, and request concise JSON. Raw model output
is hidden unless `JOB_AGENT_DEBUG_LLM=true`.

Descriptions are cached locally for six hours in the ignored
`discovery_cache.sqlite3`; semantic analyses are saved for exact-input reuse without expiry. Changes
to the description, candidate profile, model, prompt, or sampling options cause
a fresh analysis. Scores are recalculated from cached analysis using the current
scorecard. Each completed score is saved immediately, and interrupted writes do
not replace a valid export with a partial file. Concurrent discovery runs are
rejected so duplicate runs do not compete for the local model.

The local AI Assistant runner fix is versioned with this repository:

```powershell
.\venv\Scripts\python.exe .\scripts\update_ai_assistant_runner.py --project C:\AI\Projects\ai-assistant
```

Restart AI Assistant's web server after installing it. Its job-command budget
defaults to 3,600 seconds and can be set with `JOB_AGENT_COMMAND_TIMEOUT` in
AI Assistant's `.env`. Cancellation and timeout stop the Windows worker tree,
including the virtual environment's child Python process. Completed cache
entries survive cancellation and are reused on retry. A model's first cold start
can still take longer than subsequent analyses.

### Scores are all 0

Ensure Ollama is running and a model is pulled. Check that the resume was parsed successfully:

```bash
python resume_parser.py
cat resume_profile.json
```

---

## Future Roadmap

- **SQLite backend** — replace JSON files with a queryable database
- **Cover letter generation** — LLM-generated cover letters tailored to each job
- **Multiple LLM providers** — support for Gemini, OpenRouter as fallback or alternatives
- **Application status tracking** — end-to-end pipeline from discovery to offer
- **Web dashboard** — simple UI for reviewing scores and triggering applies
- **CI/CD** — automated tests via GitHub Actions
- **Docker support** — containerized pipeline with bundled Ollama

---

## License

MIT
