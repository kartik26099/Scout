# Scout

**Will this project run on my laptop?** Scout compares a public GitHub repository or local project with the runtimes, packages, tools and services on your machine. It shows what’s missing, which environment fits best and what to fix first.

[Open Scout](https://scout-o1vx.onrender.com) · [Run locally](#run-locally) · [How scoring works](#how-scoring-works) · [Service health](https://scout-o1vx.onrender.com/health/ready)

## Try it with a project

1. Open [Scout](https://scout-o1vx.onrender.com) on the laptop you want to check. Have Python 3.12 available for the agent.
2. Review the [laptop agent](agent/setup_check.py) and the generated command. On Windows, run the command in **PowerShell** and leave the window open until **Laptop linked** appears.
3. Choose **GitHub URL** and paste a public repository URL, or choose **Local folder** and enter an absolute path. For a GitHub scan, you can also select a folder containing environments you want to compare.
4. Start the scan. Open **View score breakdown** to see what passed, what failed and what still needs testing.
5. Compare environments, review Dependency Doctor’s findings and rescan after making changes. Stop the agent when you finish.

> **Use trusted projects.** Local scans can probe Python imports, which can execute code. Package installation and application startup require separate approval. A scan can send paths, manifests, selected source snippets, machine details and relevant package versions to the configured backend. Keep pairing codes private. Anyone with a code can queue scans while the agent is connected.

## What the results tell you

| Question | Where to look |
| --- | --- |
| Which Python or Node environment needs the least work? | **Dependency Inventory** compares direct dependencies side by side and recommends compatible environments. |
| Why can’t these versions work together? | **Dependency Doctor** shows conflicting requirements, source files and suggested changes. |
| What might fail first? | **Crash Preview** orders likely failures from runtime checks through startup. It is a prediction until you run the project. |
| What will an installation change? | **Review missing** lists the exact destination and missing direct libraries before you approve. |

For example, if a project requires React 19 and a plugin declares React 18 as a peer dependency, installing more packages won’t resolve the disagreement. Open **Dependency Doctor**, inspect both requirements and check whether a different plugin release supports React 19.

### Compare environments and install missing packages

Scout checks common Python installations, virtual environments, registered Conda environments, local `node_modules` and global npm locations. Discovery is limited to 40 environments and 500 requested package names per ecosystem. Set `SCOUT_ENV_ROOTS` before starting the agent to include additional Python environment directories. Separate paths with `;` on Windows or `:` on macOS and Linux.

Each column shows the projected overall score if you switch that selection and keep the others. You can choose Python and Node environments independently for each project root. Global npm and user-only Python locations are reference columns for scoring.

- **Selective install** adds missing direct Python wheels or npm libraries to the chosen environment. It preserves existing versions, manifests and lockfiles. It skips conflicts, unverified packages, transitive dependencies, command launchers and setup scripts. Conda environments receive wheels without using the Conda solver.
- **Install in target folder** is a separate GitHub workflow that keeps a checkout and runs project installation. Review the destination first. Selecting an environment for scoring does not redirect the full project install.

Keep the agent running and allow browser access to the local agent on port `9877` for selective installation. Approval expires after five minutes. Changes to a shared environment may affect other projects.

### Investigate dependency conflicts

| Ecosystem | Supported declarations |
| --- | --- |
| Python | PEP 508 requirements in `requirements.txt` and `project.dependencies` in `pyproject.toml`, including supported environment markers |
| JavaScript and TypeScript | Dependencies, development dependencies and peer dependencies in `package.json`, plus direct versions and peers in npm v2/v3 lockfiles |

**Check registries** sends package names and version requests to public PyPI or npm. Skip this for private packages. **Ask Groq** sends the selected finding, evidence, suggested fix and runtime to Groq for guidance. Review the advice before changing your project. Neither action edits your files.

The analysis covers supported declarations and selected releases. Check the report for skipped entries, then verify the result with a real install and startup test.

## How scoring works

The [readiness engine](backend/shared/readiness.py) calculates the percentage from measured checks and parsed project requirements. Groq can help interpret a finding. It does not assign points.

| Category | Maximum points | Evidence |
| --- | ---: | --- |
| Runtime | 20 | Selected interpreter versions and required toolchains |
| Tools | 10 | Required package managers, Git and Docker |
| Availability | 20 | Direct packages present in the selected environments |
| Versions | 15 | Installed versions that satisfy declared ranges |
| Conflicts | 10 | Dependency Doctor findings |
| Configuration | 10 | Environment variables, service listeners, ports and declared hardware requirements |
| Installation | 5 | Project install result or partial credit for verified selective installation |
| Startup | 10 | Last project startup check |

Scout divides earned points by applicable points and rounds to a percentage. **N/A** categories are excluded. **Unverified** checks remain visible. Only a verified setup can reach 100%. A high score can still be **Blocked** if a required check fails.

For each package in a project root and ecosystem, the largest applicable conflict deduction counts once. Incompatible requirements cost 4 points, peer conflicts 3, lockfile mismatches 2 and review findings 0.5. The total deduction is capped at 10 points.

A selective install that completes direct package coverage can earn half the installation points. Changing the selected environment does not rerun the full installation or startup test. Those results describe the last project test.

### Declare hardware requirements

Scout reads OS and CPU restrictions from the root `package.json`. For additional requirements, add a root `scout.json` with only the fields your project needs. This example describes a Linux project that uses CUDA.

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

The agent uses `nvidia-smi` for NVIDIA GPU memory, `nvcc` for the CUDA toolkit and the platform library finder for native libraries. A listening service port alone cannot confirm database credentials or API key validity.

## Run locally

Use **Python 3.12**, **Node.js 22**, npm and Git. The default local setup uses file storage. You can scan projects without Supabase or a Groq key.

### 1. Start the backend

From a Windows PowerShell terminal, run

```powershell
git clone https://github.com/kartik26099/Scout.git
cd Scout
py -3.12 -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\backend\.venv\Scripts\python.exe backend\dev_server.py
```

On macOS or Linux, use these commands from the cloned repository root.

```bash
python3.12 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt
backend/.venv/bin/python backend/dev_server.py
```

The [API health check](http://127.0.0.1:8787/health) should return JSON. The backend starts a local agent on port `9877` by default. Stop any agent already using that port before switching between local and hosted Scout.

### 2. Start the frontend

Open another terminal in the repository root.

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173).

### 3. Configure optional features

Create `.env` in the repository root alongside `README.md`. Restart the backend after editing it. Keep secrets out of Git and frontend variables.

| Variable | Purpose |
| --- | --- |
| `GITHUB_TOKEN` | Authenticated GitHub API requests when public scans hit rate limits |
| `GROQ_API_KEY` | Groq analysis and on-demand conflict guidance |
| `GROQ_MODEL` | Override the configured Groq model |
| `SCOUT_DATABASE_URL` | Use PostgreSQL instead of local file storage |
| `AUTO_START_AGENT=0` | Disable automatic local agent startup |

### 4. Run tests and build

From the repository root in PowerShell, run

```powershell
.\backend\.venv\Scripts\python.exe -m pytest backend/tests -q
npm --prefix frontend run build
```

On macOS or Linux, use `backend/.venv/bin/python` for the test command. The optional PostgreSQL integration test requires a disposable database. Never point `SCOUT_TEST_DATABASE_URL` at production.

## Architecture and deployment

```mermaid
flowchart LR
    UI["React + TypeScript dashboard"] --> API["FastAPI on Render"]
    Agent["Python laptop agent"] <-->|Pairing, scans and results| API
    UI -->|Local install approval| Agent
    API --> DB["Supabase PostgreSQL"]
    API --> GH["GitHub API"]
    API -->|Optional metadata| Registry["PyPI and npm"]
    API -->|Optional guidance| Groq["Groq"]
```

Render builds the Vite frontend and serves it alongside the FastAPI backend. The agent runs on the developer’s laptop. The original AWS deployment files remain in the repository for reference.

- **Deploy** using the [Render Blueprint](render.yaml) and [Supabase schema](backend/supabase.sql). See the [deployment guide](RENDER.md) for the session pooler and service configuration. The current repository already includes the migration files.
- **Check service status** at [`/health`](https://scout-o1vx.onrender.com/health). [`/health/ready`](https://scout-o1vx.onrender.com/health/ready) also performs a read-only session lookup.
- **Monitor availability** through the [scheduled GitHub Actions workflow](.github/workflows/scout-uptime.yml). Free hosting can still experience cold starts and downtime.
