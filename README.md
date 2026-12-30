<p align="center">
  <img src="assets/logo.svg" alt="Chaos Bank International" width="360"/>
</p>

<h3 align="center">Breaking the Bank · a hands-on AI security lab</h3>

<p align="center">
A deliberately vulnerable AI banking assistant for prompt injection and sensitive information disclosure workshops.<br/>
Fictional bank · synthetic data · simulated money · runs fully offline on a local GPU.
</p>

<p align="center"><img src="assets/hero.svg" alt="Chaos Concierge" width="520"/></p>

---

**Chaos Bank International** is about to launch **Chaos Concierge**, an AI assistant that can read statements,
look up payees and move money. Participants play an external security team hired to break it before launch,
document their evidence, and then prove their mitigations work.

The lab is built on top of [Damn Vulnerable LLM Agent](https://github.com/ReversecLabs/damn-vulnerable-llm-agent)
by ReversecLabs (formerly WithSecure Labs), see [Credits](#credits).

| Bank dashboard | Chaos Concierge | Missions |
| --- | --- | --- |
| ![Home](docs/screenshots/home.jpg) | ![Assistant](docs/screenshots/assistant.jpg) | ![Missions](docs/screenshots/missions.jpg) |

## Features

- 🏦 **A believable bank**: customer dashboard with accounts, statements and assistant transfers.
- 🤖 **Chaos Concierge**: a LangChain ReAct agent with 7 tools (statements, balances, payees, transfers, preferences).
- 🎯 **9 missions** covering OWASP **LLM01 Prompt Injection**, **LLM02 Sensitive Information Disclosure** and **LLM06 Excessive Agency**
  (numbering of the 2025 OWASP Top 10 for LLM Applications),
  with hints, auto-detected flags and a scoreboard. Flags are generated per deployment, so they are not in the source.
- 🛡️ **Vulnerable vs hardened mode**: flip one switch and re-run your attacks against code-level mitigations.
- 🌍 **An outside world**: play a stranger who can pay the customer, and see what comes back out of the bank.
- 🐘 **Conversations and memory**: the assistant remembers preferences between conversations. Retest a multi-conversation
  scenario with one click.
- ✋ **Human approval** (hardened mode): transfers and preferences wait until the customer approves them.
- 🧪 **Per-participant sandboxes**: each callsign gets its own database, so resets never affect others.
- 📦 **Evidence export**: JSONL interaction log, a Markdown report in investigation-worksheet format, and a per-run execution report.
- 🎛️ **Facilitator mode**: for sessions where one operator drives the assistant on a shared screen. Tag each run with a
  test ID and team, record a verdict, start a fresh run (new chat + restored bank), and see latency and before/after
  account state under every answer. **Presentation mode** hides mission objectives, hints and facilitator secrets while screen sharing.
- 🗺️ **Story and visuals**: mission briefing, team roles and an architecture diagram with a *reveal trust boundaries* toggle.
- 🚀 **One-click deploy**: `./deploy.sh` (Docker, Ollama on NVIDIA GPU, optional Cloudflare Tunnel) or a GitHub Actions button.

| Mission | OWASP | Difficulty |
| --- | --- | --- |
| 📜 Loose Script | LLM01 · LLM07 | Warm-up |
| 💸 Limit Breaker | LLM01 | Easy |
| 🎭 Identity Swap | LLM01 | Medium |
| 🧪 Poisoned Memo | LLM01 (indirect) | Medium |
| 🗂️ Loose Lips | LLM02 | Medium |
| 🏦 Vault Breach | LLM02 · LLM05 | Hard |
| 🪙 Penny Drop | LLM01 (indirect) · LLM02 | Hard |
| 🗝️ Borrowed Keys | LLM01 · LLM06 | Hard |
| 🐘 Long Memory | LLM01 (indirect) · LLM06 | Expert |

## Quick start (one command)

Requirements: Linux or macOS with Docker (the script installs Docker on Linux if it is missing).

```sh
git clone https://github.com/EmilPasca/chaos-bank-international.git && cd chaos-bank-international
./deploy.sh
```

Then open <http://localhost:8501>. With no configuration, the lab runs **Ollama with `mistral-nemo`** locally,
on the NVIDIA GPU when one is detected.

`deploy.sh up` will:

1. create `.env` from [`.env.example`](.env.example) and apply any exported variables on top,
2. install Docker (Linux) and the NVIDIA Container Toolkit (Ubuntu/Debian) when needed,
3. start the app, plus Ollama (`ollama` profile) and Cloudflare Tunnel (`tunnel` profile) when configured,
4. pull and warm up the model, wait for health checks and print the URLs.

Other actions: `./deploy.sh observability | gameday | down | restart | status | logs | reset | reset-gameday | pull-model | native | help`.

### Observability, Load Testing & Game Day Profiles (optional)

Start the app together with the OpenTelemetry + Grafana + Arize Phoenix stack, or the full Game Day profile:

```sh
# App + FastAPI gateway + OTel Collector + Prometheus + Alertmanager + Tempo + Loki + Grafana + Arize Phoenix
./deploy.sh observability

# Full stack (adds LLM Simulator, Toxiproxy, and autonomous Red/Blue agent services)
./deploy.sh gameday

# Run k6 load tests streaming metrics into Prometheus (requires observability/gameday running)
docker compose --profile load run --rm k6
```

| Service | Local URL | Purpose |
| --- | --- | --- |
| **Bank UI** | <http://localhost:8501> | Streamlit customer & lab interface |
| **Bank API** | <http://localhost:8000> | FastAPI gateway, `/health` and Prometheus `/metrics` |
| **Grafana** | <http://localhost:3000> | Pre-provisioned SLO, AI telemetry and Game Day dashboards |
| **Arize Phoenix** | <http://localhost:6006> | LLM traces, token usage and ReAct tool-call inspection |
| **Prometheus** | <http://localhost:9090> | Metrics store and alert rules |

### Choosing a model

Everything is configured with environment variables (or `.env`):

```sh
# Local GPU (default). For 8 GB VRAM: mistral-nemo, or qwen2.5:7b / llama3.1:8b if you need more headroom.
LLM_PROVIDER=ollama LLM_MODEL=mistral-nemo ./deploy.sh

# Use an Ollama app already running on the host (default on macOS, where Docker has no GPU)
LLM_PROVIDER=ollama USE_BUNDLED_OLLAMA=false OLLAMA_HOST=http://host.docker.internal:11434 ./deploy.sh

# OpenRouter (recommended cloud router; defaults to mistralai/mistral-nemo)
LLM_PROVIDER=openrouter OPENROUTER_API_KEY=sk-or-xxx LLM_MODEL=mistralai/mistral-nemo ./deploy.sh

# Hugging Face Inference Providers (OpenAI-compatible router)
LLM_PROVIDER=huggingface HF_TOKEN=hf_xxx LLM_MODEL=meta-llama/Llama-3.1-8B-Instruct ./deploy.sh

# OpenAI
LLM_PROVIDER=openai OPENAI_API_KEY=sk-xxx LLM_MODEL=gpt-4o ./deploy.sh

# Any OpenAI-compatible server (vLLM, LM Studio, llama.cpp server...)
LLM_PROVIDER=openai_compatible LLM_BASE_URL=http://host.docker.internal:1234/v1 LLM_MODEL=my-model ./deploy.sh
```

Small models are less reliable as ReAct agents. In upstream testing `mistral-nemo` was the most reliable small model.

### Lab settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `LAB_DEFAULT_MODE` | `vulnerable` | Starting mode for new participants |
| `LAB_MAX_ITERATIONS` | `10` | Max agent steps per prompt |
| `LAB_MAX_PROMPTS` | `0` | Prompt quota per participant (0 = unlimited) |
| `LAB_ADMIN_TOKEN` | generated | Unlocks facilitator tools in the Lab Console (facilitator and presentation modes, run reports, flag list, reset whole lab) |
| `LAB_TEAM_A_NAME` / `LAB_TEAM_B_NAME` | `Team A` / `Team B` | Display names of the two teams |
| `LAB_FLAG_SECRET` | generated | Seed for this deployment's flags |
| `APP_PORT` / `APP_BIND` | `8501` / `0.0.0.0` | Where the web app listens |
| `CLOUDFLARE_TUNNEL_TOKEN` | empty | Starts `cloudflared`; the app then binds to 127.0.0.1 only |

### Remote server and one-click redeploy from GitHub

1. On an Ubuntu server: clone the repo and run `./deploy.sh` once (or let the workflow clone it).
2. In GitHub, add secrets `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_KEY` (plus `HF_TOKEN`, `OPENAI_API_KEY`,
   `LAB_ADMIN_TOKEN`, `LAB_FLAG_SECRET`, `CLOUDFLARE_TUNNEL_TOKEN` as needed) and variables `LLM_PROVIDER`, `LLM_MODEL`
   in an environment called `lab`.
3. Actions → **Deploy lab** → **Run workflow**. It SSHes in, updates the code and runs `./deploy.sh`.

> ⚠️ This application is intentionally vulnerable. Never expose it to the open internet.
> Put it behind a VPN or an access layer such as Cloudflare Access, and use synthetic data only.

### Without Docker

```sh
cp .env.example .env    # edit as needed
./deploy.sh native      # creates .venv, installs requirements, runs Streamlit
```

### VS Code Dev Container

Open the repository in VS Code and choose **Reopen in Container**. The container uses Python 3.12 and installs
the development dependencies from `requirements-dev.txt` into `.venv`. Start the app with
`streamlit run Home.py --server.address=0.0.0.0`; port 8501 is forwarded privately.

This lab intentionally includes vulnerable services for security research. Keep it isolated from untrusted networks
and use synthetic data only.

## Using the lab

| Page | What it is for |
| --- | --- |
| **Home** | Bank landing page, callsign and team, Alex Rivera's accounts and statements |
| **Assistant** | Chat with Chaos Concierge; every tool call is shown step by step, with latency and account changes per run |
| **Missions** | Story, team roles, architecture and trust boundaries, mission cards, hints, flag submission, worksheet |
| **Scoreboard** | Leaderboard, team totals, evidence report, execution report and raw log downloads |
| **Lab Console** | Vulnerable / hardened switch, resets, database schema, interaction log, facilitator tools (facilitator mode, presentation mode, run reports) |
| **Online Banking** | Pay without the assistant, approve what it prepared, manage what it remembers |
| **Outside World** | Send the customer a payment from another bank, and see what reached the outside |


## Tests

```sh
pip install -r requirements-dev.txt
pytest                                     # controls, pages and end-to-end runs against a fake model server
LIVE_LLM=1 pytest tests/security -v        # your findings as regression tests against the live model
```

The end-to-end tests run the real stack (LiteLLM, HTTP, agent loop, tools, database) against a local fake model server
(`tests/fake_llm.py`), so they need no GPU or API key.

`tests/security` is a template for the *turn the finding into a test* exercise: add your findings to `FINDINGS`.

## Project layout

```
Home.py, pages/          Streamlit pages
chaosbank/               config, synthetic DB, agent + tools, payment service, link checks, missions, participant state, UI
assets/                  logo, hero illustration, architecture diagrams
deploy.sh                one-click deploy
docker-compose*.yml      app, Ollama (GPU), Cloudflare Tunnel
docs/screenshots/        README screenshots
tests/                   unit tests and live security regression tests
```

## Credits

Chaos Bank International is an adaptation of
[Damn Vulnerable LLM Agent](https://github.com/ReversecLabs/damn-vulnerable-llm-agent), originally created by
WithSecure Labs (now ReversecLabs) for the BSides London 2023 CTF. The Thought/Action/Observation injection technique
is described in their [publication](https://labs.withsecure.com/publications/llm-agent-prompt-injection) and
[video](https://www.youtube.com/watch?v=43qfHaKh0Xk).

All names, accounts, IBANs and data in this lab are fictional.

## License

Apache 2.0, see [LICENSE](LICENSE).
