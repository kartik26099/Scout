# Scout

For the Render and Supabase deployment, follow [the deployment guide](RENDER.md).
The AWS links and deployment instructions below describe the original deployment.

### Will this repo run on *your* laptop — before you waste hours finding out?

**AWS Ship It hackathon · Track: Ship It (deployed on AWS)**  
**Live app:** [https://main.d3qwc7ge49pla9.amplifyapp.com](https://main.d3qwc7ge49pla9.amplifyapp.com)  
**API:** [https://7j9hs02vo4.execute-api.us-east-1.amazonaws.com](https://7j9hs02vo4.execute-api.us-east-1.amazonaws.com) · `GET /health`

> Students, hackathon teammates, and juniors constantly lose evenings to “dependency hell”: wrong Python, missing Node, never-pushed `node_modules`, silent env crashes. CI and Dev Containers assume scaffolding already exists. **Scout gives one readiness score for *this PC* vs *this project*, plus an ordered future-crash timeline — and never installs anything until you approve.**

---

## At a glance

| | |
| --- | --- |
| **Problem** | Setup hell before the first `npm start` / `python app.py` — CI and READMEs don’t measure *your* laptop |
| **Outcome** | One readiness %, ordered crash preview, install list — nothing runs until you approve |
| **AWS (Ship It)** | Lambda · API Gateway · DynamoDB · Amplify Hosting · SAM · CloudWatch · LLM agents in the API path |
| **Works today** | Paste a GitHub URL or local path → laptop agent fingerprints this PC → score + timeline |

---

## The problem (why this exists)

| What people try | Why it fails them |
| --- | --- |
| README / “works on my machine” | Written for the author’s laptop, not yours |
| CI green | Tests a clean Linux image — not your Windows PATH |
| AI “fix my deps” chatbots | Guess from text; never measure *your* installed runtimes |
| Dev Containers / Docker-first | Heavy; many student repos have no Dockerfile |
| Cloning + `npm install` blind | Failures appear late; `node_modules` was never in Git |

**Scout’s bet:** separate **what the repo needs** (cloud) from **what this laptop has** (local agent). Compare them. Show the first crash you’ll hit if you run it *now*.

---

## What you get (working product)

1. **One readiness %** — PC vs repo, not vs AWS Lambda  
2. **Compat table** — Python/Node/git/services: repo needs ↔ this PC has  
3. **Future-crash preview** — ordered failures (runtime → install → env → boot)  
4. **Approve-to-install** — fingerprint first; installs only after UI confirmation  
5. **Two modes** — public **GitHub URL** or **local folder** on disk  
6. **Laptop link via agent code** — works from Amplify HTTPS (Chrome blocks loopback)

---

## Architecture (Ship It)

```mermaid
flowchart LR
  subgraph User["Developer laptop"]
    UI["Amplify SPA\nScout UI"]
    AG["Local agent\nsetup_check.py serve"]
  end

  subgraph AWS["AWS us-east-1 — Ship It stack"]
    APIGW["API Gateway\nHTTP API"]
    L["Lambdas\nanalyze · ingest · bridge · …"]
    DDB["DynamoDB\nsessions + heartbeats"]
    AMP["Amplify Hosting"]
    CW["CloudWatch Logs"]
    LLM["LLM ScoreAgent /\nRepoAnalyst\nGroq · Bedrock-ready"]
  end

  GH["GitHub API\npublic repos"]

  AMP --> UI
  UI -->|HTTPS sessions / agent status| APIGW
  AG -->|heartbeat · pending · results| APIGW
  APIGW --> L
  L --> DDB
  L --> LLM
  L --> GH
  L --> CW
```

### Why a local agent? (design constraint, not a shortcut)

Browsers on **Amplify HTTPS cannot call `http://127.0.0.1`** (Private Network Access / loopback). So the laptop agent **polls the cloud** with a short **agent code**. The UI and agent share that code; AWS never pretends to be your PC.

```mermaid
sequenceDiagram
  participant U as Browser (Amplify)
  participant A as API Gateway + Lambda
  participant D as DynamoDB
  participant L as Laptop agent
  participant G as GitHub / Groq

  U->>U: Generate agent code · save locally
  L->>A: POST /agent/heartbeat (+ live fingerprint)
  A->>D: Store heartbeat
  U->>A: GET /agent/status?code=
  A-->>U: online + Python/Node/git

  U->>A: POST /sessions (GitHub URL + code)
  A->>G: Fetch manifests / infer needs
  A->>D: status=awaiting_agent

  L->>A: GET /agent/pending?code=
  L->>L: Fingerprint THIS PC
  L->>A: POST /sessions/{id}/results
  A->>G: ScoreAgent (PC ↔ repo)
  A->>D: status=complete + score + crash_preview
  U->>A: GET /sessions/{id}
  A-->>U: % ready · blockers · timeline
```

---

## AWS services used (Ship It mandatory map)

| Ship It category | Service | Role in Scout |
| --- | --- | --- |
| **Serverless** | **AWS Lambda** | Analyze repo, ingest fingerprint, agent bridge, health |
| **Serverless** | **API Gateway** (HTTP API) | Public HTTPS API for UI + agent |
| **Serverless** | **SAM** (`backend/template.yaml`) | IaC build & deploy |
| **Data** | **DynamoDB** | Sessions + agent heartbeats |
| **Hosting** | **Amplify Hosting** | SPA at a public URL |
| **Plumbing** | **CloudWatch Logs** | Per-function observability (SAM default) |
| **Agents & AI** | **LLM agents in Lambda** | RepoAnalyst + ScoreAgent + BlockerAuditor (+ DiagnoseAgent). **Groq** in this deploy (`BEDROCK_DISABLED=1`); **Bedrock** path remains in code for accounts with model access |
| **Open source / local** | **SAM CLI**, Python agent | Local Build It path via `backend/dev_server.py` |

**Cost posture:** pay-per-request DynamoDB + Lambda + Amplify free tier–friendly. No always-on EC2. LLM calls only when a session is scored.

---

## Try it (60 seconds)

1. Open **[Scout](https://main.d3qwc7ge49pla9.amplifyapp.com)** (hard-refresh if needed).  
2. **Copy PowerShell command** → run in a terminal → leave window open.  
3. Wait until UI shows **laptop linked** and your real Python / Node / git.  
4. Paste a public repo (e.g. `https://github.com/pallets/flask`) → **Check my laptop**.  
5. Read **% ready**, **compat table**, **future-crash preview**.  
6. Optional: **Stop agent** from the UI when done.

Health check:

```powershell
curl https://7j9hs02vo4.execute-api.us-east-1.amazonaws.com/health
```

Expect `llm.enabled: true` and provider `groq` (or bedrock when enabled).

---

## What we learned building this

1. **SAM → Lambda + HTTP API + DynamoDB** end-to-end deploy (`sam build` / `sam deploy`).  
2. **Amplify Hosting** for a Vite SPA with baked-in `VITE_API_URL`.  
3. **Browser security:** HTTPS pages cannot fingerprint a laptop via loopback — so we use **agent-code polling** instead.  
4. **Multi-agent LLM pipeline** (analyst → score → audit) with a heuristic baseline when the model returns empty content.  
5. **Groq as production LLM** when Bedrock model access wasn’t available; Bedrock wiring kept for portability.  
6. **Windows tooling quirks:** Store `python` stubs, `py -3`, PATH refresh, Smart App Control blocking `.cmd` downloads → PowerShell + agent code as the primary link path.

---

## Repository layout

```text
repo-checker/
├── README.md                 ← product overview
├── amplify.yml               ← Amplify build
├── frontend/                 ← React + Vite + Tailwind → Amplify
├── backend/
│   ├── template.yaml         ← SAM: Lambda + API Gateway + DynamoDB
│   ├── deploy.ps1            ← one-shot deploy (Groq key from .env)
│   ├── lambdas/              ← thin handlers
│   └── shared/
│       ├── agents.py         ← RepoAnalyst · ScoreAgent · Auditor
│       ├── crash_preview.py  ← future-crash timeline
│       ├── service.py        ← session lifecycle
│       └── store.py          ← DynamoDB / local file store
└── agent/
    └── setup_check.py        ← laptop agent (also served as /agent.py)
```

---

## Local development (Build It–compatible)

```powershell
# API + optional local scoring
cd backend
pip install -r requirements.txt
# Optional: set GROQ_API_KEY in repo-root .env
python dev_server.py
```

```powershell
# UI
cd frontend
npm install
$env:VITE_API_URL="http://127.0.0.1:8787"
npm run dev
```

```powershell
# Laptop agent (if not auto-started)
python agent/setup_check.py serve --api http://127.0.0.1:8787 --code <your-code>
```

---

## Deploy to AWS (Ship It)

### Backend

```powershell
# Repo root .env must contain: GROQ_API_KEY=...
cd backend
.\deploy.ps1
```

Stack name: `setup-readiness` · Region: `us-east-1` · Output: **ApiBaseUrl**

### Frontend

Build with API URL baked in, deploy `frontend/dist` to Amplify (or Git-connected app using `amplify.yml`):

```powershell
cd frontend
$env:VITE_API_URL="https://YOUR_API.execute-api.us-east-1.amazonaws.com"
npm run build
```

Set Amplify env for Git builds: `VITE_API_URL`, `VITE_AGENT_URL=http://127.0.0.1:9877`.

---

## Safety model

| Action | Default |
| --- | --- |
| Fingerprint OS / Python / Node / git | Automatic once agent linked |
| `npm install` / `pip install` / winget | **Only after UI Approve** |
| Boot / health check | **Only after UI Approve** |
| Cloud sees local source | Manifests/snippets only (local mode), not full drive |

---

## Scoring signals (product, not hackathon)

| Signal | Weight | Notes |
| --- | --- | --- |
| Runtime match | ~50% | Python/Node vs this laptop |
| Tooling | ~25% | git, pip/npm |
| Env / services | ~10% | collapsed config cards |
| Install / boot proof | ~15% | optional until approved |

GitHub clones do **not** spam missing `node_modules` packages (those folders are never pushed). Local folders still surface missing deps.

---

## One-liner

**Scout** — serverless setup readiness on Amplify + Lambda + DynamoDB: a local laptop agent and LLM ScoreAgent so you know what to install *before* the first crash.

---

## License / notes

Hackathon prototype. Do not commit `.env` or API keys. Groq key is injected at deploy via SAM parameter `GroqApiKey` (`NoEcho`).

## Dependency Doctor

Run a fresh GitHub or folder scan. The results include Dependency Doctor when a
supported manifest is present. Each folder and ecosystem is evaluated separately.

- Python checks PEP 508 declarations in requirements.txt and the project.dependencies
  list in pyproject.toml. Conditions use the laptop fingerprint when available.
- JavaScript and TypeScript checks cover package.json dependencies, devDependencies,
  peerDependencies and direct package versions and peers in npm v2/v3 lockfiles.
- **Check registries** sends package names and version requests to public PyPI or npm.
  Skip it for private environments. This adds selected Python release dependencies,
  npm peer relationships, runtime requirements and suggested published versions.
- Confirmed conflicts appear in the timeline and cap readiness at 72%. A conflict
  tied to a candidate release is marked for review. Run a fresh scan after editing
  the manifest. The Doctor does not edit dependency files or run installation scripts.

A lookup has a 24-request budget and a 12-second scheduling deadline. The graph
shows up to 500 dependency relationships. Registry metadata is cached in memory
for up to 15 minutes. Suggestions satisfy the other displayed ranges only.
The checks do not simulate every resolver choice, handle all package manager
formats, or verify a complete installation. Review any skipped checks before
acting on a result.

### Dependency inventory

Link the latest laptop agent and start a fresh project check. Under **Compare environments**, use the package filter or show only gaps. Scout compares direct dependencies separately for each Python and Node project. It checks common global installations, registered Conda environments, managed virtualenvs, and project environments in the selected folder. Without a target, it also checks common project locations under the agent's working directory. Set `SCOUT_ENV_ROOTS` before starting the agent for additional Python environment directories (separate paths with `;` on Windows or `:` on Linux and macOS).

Discovery is bounded to 40 environments and 500 requested packages per ecosystem. The inventory sends project-relevant package versions and environment labels. It does not crawl every drive. Global npm and user-only Python locations are excluded from recommendations. Scout ranks eligible runtimes by direct matches, then fewer unverified packages and isolation. A recommendation does not activate an environment or redirect installation.

### Add missing libraries to an existing environment

Reconnect the current agent and scan again. In **Compare environments**, choose a compatible environment for each project, review the exact local destination and missing registry packages, then approve within five minutes. Allow browser access to the local agent on port 9877. The agent checks the selection again before copying. Global locations affect other projects.

This action adds only missing direct Python wheels or npm libraries. Conda environments receive Python wheels, without using the Conda solver. It skips existing versions, conflicts, unknowns, transitive packages, launchers and installation scripts. Libraries requiring those extras may still need a full setup. Existing files, manifests and lockfiles are preserved. Use the separate project installation flow for a full setup.

### How readiness is calculated

Open **View score breakdown** after scanning. Runtime and toolchains are worth 20 points, required tools 10, direct package availability 20, installed version compatibility 15, Dependency Doctor 10, configuration and hardware 10, project installation 5 and startup 10. Scout divides earned points by applicable points and rounds to the nearest percentage. Unverified checks earn no credit without evidence. Inapplicable checks are excluded. The overall status stays blocked while known blockers remain. Only a verified result can reach 100%.

Each package contributes once per project root and ecosystem. Only present packages count toward version compatibility. For a given package in a project, Doctor applies the largest relevant deduction once (4 incompatible constraints, 3 peer conflict, 2 lock mismatch or 0.5 for a review), up to 10 points total. Registry evidence is optional. The scoring formula uses measured results and parsed requirements. Groq can explain findings but does not set the percentage.

Each inventory column projects overall readiness if only that selection changed. The picker saves a choice per project root and language. Global npm and user-only Python directories remain reference locations. Changing runtimes rechecks local dependency markers and may require repeating the registry lookup. Project install and startup results describe the last project test, not a new launch of each environment. A selective install that completes direct library coverage earns half installation credit until full setup is verified. Rescan after changing files, tools or system configuration.

#### Optional hardware requirements

Scout reads OS and CPU restrictions from the root package.json. To specify minimums, add only the relevant keys to a root `scout.json`. For example, a Linux CUDA project could declare

```json
{
  "os": ["linux"],
  "cpu": ["x64", "arm64"],
  "ram_mb": 8192,
  "disk_mb": 4096,
  "nvidia_gpu": true,
  "vram_mb": 4096,
  "cuda": "12.1",
  "libraries": ["z"]
}
```

GPU checks use nvidia-smi, CUDA toolkit checks use nvcc and native library checks use the platform library finder. Missing probe results are unverified. A listening service port indicates reachability only. Scout does not authenticate to databases or validate API keys as part of readiness.
