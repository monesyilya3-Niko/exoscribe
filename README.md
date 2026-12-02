# Exoscribe (暮冬念春)

**English** ｜ [中文](README_ZH.md)

[![CI](https://github.com/monesyilya3-Niko/exoscribe/actions/workflows/ci.yml/badge.svg)](https://github.com/monesyilya3-Niko/exoscribe/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE) ![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white) ![Zero Deps](https://img.shields.io/badge/backend-stdlib--only-success) ![MCP](https://img.shields.io/badge/MCP-31%20tools%20%7C%205%20resources%20%7C%203%20prompts-10B981)

**Local-first narrative engineering runtime and computational narratology infrastructure for long-form storytelling.**
*The deterministic stylometric linter, schema-validated narrative asset registry, interactive terminal workbench, and zero-dependency MCP server for AI agents and serious storytellers.*

Most AI writing tools behave like a slot machine: type a vague prompt, pray for coherent prose, and watch long-form works collapse after three chapters as voice drifts, foreshadowing breaks, and hollow AI clichés take over. Exoscribe replaces lottery-style generation with verifiable narrative engineering across literature, web fiction, screenplays, drama, and interactive storytelling.

Built on a **100% Python 3.10+ standard-library backend (zero third-party runtime dependencies)** with CI-enforced quality gates, Exoscribe unifies four modular pillars sharing one local data directory (`EXOSCRIBE_DATA_DIR` / `NOVEL_LAB_DATA_DIR` / `%LOCALAPPDATA%\暮冬念春`):

1. **Computational Narratology & Primitives (`import`, `analyze`, `takeover`, `reports`, `assets`, `essence`)** — Five-pass stratified deconstruction validated against 10 formal JSON Schemas (`schema/`), distilling long-form texts into genre-isolated narrative primitives (with automatic `api_key` vs `agent_direct` takeover when no API key is set).
2. **Deterministic Stylometric QA (`check`, `deslop`, `poison`, `constitution`, `tension`, `words`)** — Purely algorithmic bilingual anti-slop auditing, taboo scanning, setting constitution enforcement, tension curve modeling, and 4-layer 12-dimension QA that eliminate LLM self-grading bias.
3. **Agent Runtime & MCP (`mcp`, `mcp-config`, `shell`, `capabilities`, `models`, `serve`, `stop`, `api`)** — Pure-stdlib JSON-RPC 2.0 `stdio` MCP server exposing **31 tools, 5 resources, and 3 prompt workflows** with lazy auto-serve + EOF cleanup, a **30-command** self-discoverable Agent CLI (`exoscribe` / `novel`), interactive REPL (`exoscribe shell`), one-click client config generator (`mcp-config`), and a local HTTP REST/SSE API.
4. **Authoring Studio & Publishing (`project`, `platform`, Desktop Workbench)** — Prebuilt desktop/web studio (`http://127.0.0.1:8000/`) with pacing telemetry, dual-pane proofreading, multi-platform diagnostics (Qidian / Fanqie / Jinjiang / Zhihu / Royal Road / Amazon KDP / Webnovel), and zero-dependency publishing export (OpenXML `.docx`, EPUB 3.0, Markdown, Shunn).

## 30-Second MCP Quickstart (Claude Desktop / Cursor / Codex / Antigravity)

Install the zero-dependency CLI package once (`uv pip install -e packages/novel-cli` or `pip install -e packages/novel-cli` — exposes both `exoscribe` and `novel`), generate or merge your client config in one command, or paste manually:

```bash
# Generate config for Claude Desktop / Cursor / Antigravity / Codex / Claude Code
exoscribe mcp-config --human
exoscribe mcp-config --client cursor --write ~/.cursor/mcp.json
```

```json
{
  "mcpServers": {
    "exoscribe": {
      "command": "exoscribe",
      "args": ["mcp"]
    }
  }
}
```

Or run directly from the repository root without installing (`exoscribe mcp` and `novel mcp` automatically lazy-start the local backend if needed and clean it up cleanly on EOF):

```bash
PYTHONPATH=packages/novel-cli/src python -m novel_cli mcp
```

> **Charter**: [CORE_PHILOSOPHY_EN.md](CORE_PHILOSOPHY_EN.md) ｜ [中文](CORE_PHILOSOPHY.md) · **Agent API**: [docs/AGENT_API.md](docs/AGENT_API.md) · **CLI & MCP Manual**: [packages/novel-cli/README.md](packages/novel-cli/README.md) · **Schemas**: [schema/](schema/) · **User Guide**: [docs/USER_GUIDE.md](docs/USER_GUIDE.md)

| Studio Dashboard (Light) | Authoring & Proofreading (Dark) |
|---|---|
| ![Studio Dashboard (Light)](docs/screenshots/home-light.png) | ![Authoring & Proofreading (Dark)](docs/screenshots/writing-dark.png) |

---

## Installation

Download from [Releases](https://github.com/monesyilya3-Niko/exoscribe/releases):

| Artifact | For | How to use |
|---|---|---|
| `novel-lab-Setup-<version>-win64.exe` | Regular users (GitHub Release) | Double-click to install (no admin needed, bundles an embedded Python runtime); launch from Start Menu / desktop shortcut |
| Local portable bundle (`python build/build_portable.py`) | Portable use (local build) | Build locally (`build/dist/novel-lab-portable-v<version>/`) or run `Start.bat` directly with Python 3.10+ |

The Release Windows installer includes a **Python runtime** — no dependencies to install.
Everything runs locally; no data leaves your machine.

> ⚠️ The installer is **not code-signed**. Windows SmartScreen will show an
> "unknown publisher" warning — click *More info → Run anyway*.

---

## Requirements

- **Python 3.10+** for the CLI, MCP server, and backend (standard library only — zero third-party runtime packages)
- **Node.js 22+** only if you want to rebuild the frontend from source
- No database server, no external services required at runtime (optional LLM API keys or host Agent takeover)

---

## Features

| Module | Capability |
|---|---|
| **Narratology & Deconstruction** | Full TXT → layered sampling → metrics → 5-pass scan (or Agent takeover) → normalization → structured primitives |
| **Primitive Asset Matrix** | Voice cards / craft cards / structure observations / commercial observations / genre packs / distilled rules / genre-prose cards / trope library / 20 classics essence vault |
| **Authoring Studio** | Overview dashboard (4-pillar entry, KPIs, asset charts, pacing telemetry) + atomic outline reordering + character trees + side-by-side revision compare |
| **Deterministic Stylometry & De-slop** | Multi-dimensional pure-algorithm detection: hollow rhetoric, direct emotion shouting, extremity words, verbal tics, filler constructions, parallel-structure repetition |
| **Publication-grade Export** | Word (`.docx`) via pure-stdlib OpenXML + Markdown + plain text + EPUB 3.0 + Shunn manuscript format |
| **Quality & Constitution Guard** | Single-chapter check (12 dimensions, 100-point scale) + whole-book audit (6 categories) + QC 4-layer 12-dimension + taboo/constitution rules |
| **Genre Isolation** | Assets and configs are strictly isolated per genre; enforced across aggregation and injection |
| **Multi-platform Fit** | Compliance checks and formatting for Qidian / Fanqie / Jinjiang / Zhihu / Royal Road / Amazon KDP / Webnovel |

---

## Quick Start

### Option 1 — Portable package (requires Python 3.10+ installed)

```bash
git clone https://github.com/monesyilya3-Niko/exoscribe.git
cd exoscribe
./Start.bat          # or double-click; auto-detects python and launches the GUI
```

The browser opens `http://127.0.0.1:8000/` automatically.

### Option 2 — Interactive Terminal Workbench & Agent CLI (`packages/novel-cli`)

```bash
pip install -e packages/novel-cli        # exposes both `exoscribe` and `novel`
exoscribe shell                          # interactive REPL (auto-starts backend & shuts down cleanly)
exoscribe capabilities                   # machine-readable 4-pillar CLI & MCP manifest (30 commands)
exoscribe models presets                 # inspect built-in LLM presets
exoscribe analyze <book_id>              # auto mode: external API if ready, else Agent direct takeover
exoscribe deslop --file chapter1.txt     # bilingual deterministic de-slop diagnostics
exoscribe mcp                            # zero-dependency MCP stdio server (31 tools / 5 resources / 3 prompts)
```

### Option 3 — Offline Engine CLI

```bash
python novel.py 状态                                        # project status
python novel.py 拆书 book.txt --genre campus-redemption     # deconstruct a new book
python novel.py 注入 voice.json                             # assets → writing prompt
python novel.py 检查 chapter.txt --voice voice.json         # chapter quality check
```

Run `python novel.py --help` for the engine subcommand list (24 subcommands).

### Option 4 — Desktop / Web Workbench

```bash
python -m gui.launch
```

Workbenches: Overview (`total` KPIs & 4-pillar cards) / Narratology / Authoring Studio / Stylometry QA / Primitives / Workflows / Agent & MCP (one-click CLI & zero-install MCP config) / Settings / Admin / Docs & Help.

---

## Architecture

```
Human UI       Vite + React + MUI + ECharts (pre-built into gui/web/dist; no Node required to run)
Agent CLI/MCP  packages/novel-cli (`exoscribe` / `novel`: 30 CLI commands + MCP 31 tools / 5 resources / 3 prompts)
    │  HTTP REST + SSE (endpoint count in AGENTS.md §7; specs in docs/AGENT_API.md)
Backend        packages/novel-desktop + packages/novel-core (pure stdlib: http.server + sqlite3)
    │  in-process engine adapter
Engine         scripts/ — pure-stdlib modules (pipeline / qc / distill / write / report …)
```

### The four iron laws

Violating any of these is treated as a bug, and CI enforces them:

1. **Genre isolation** — when aggregating a genre pack, every `source_books` entry
   must share the same genre; otherwise `sys.exit(1)`. No silent skips.
2. **Report length gate** — deconstruction report + craft analysis must total
   **≥ 10,000 characters**; below that, delivery is blocked.
3. **Stdlib only** — `scripts/`, `gui/`, `novel-core`, `novel-desktop`, and `novel-cli` use the Python standard library exclusively (`tests/test_stdlib_only.py` enforces this).
4. **Strict corpus admission** — a source book must be ≥ 300,000 characters,
   ≥ 60 chapters, and 1,500–4,000 characters per chapter on average.

---

## Development

```bash
python run_tests.py                    # full test suite (baseline: see AGENTS.md §7)
git config core.hooksPath .githooks    # enable pre-commit test hook
ruff check .                           # lint (enforced by CI)
```

- Contribution workflow and architectural constraints: [CONTRIBUTING.md](CONTRIBUTING.md)
- Project rules (required reading for AI collaborators): [AGENTS.md](AGENTS.md)

**Test baseline**: see `AGENTS.md` §7 for the authoritative count (single source of truth — the README deliberately does not hardcode it, to avoid drift).
**CI matrix**: Python 3.11 / 3.12 / 3.13 on Ubuntu, 3.13 on Windows, plus frontend build + lint + unit tests.

### Frontend rebuild

```bash
cd gui/web
npm ci
npm run lint
npm run test -- --run
npm run build          # outputs to gui/web/dist/ (committed — CI checks freshness)
```

---

## Security Model

This application is designed for **local use only**:

- The HTTP server binds to `127.0.0.1` — never exposed to the network unless `NOVEL_LAB_HOST` is explicitly set together with `EXOSCRIBE_TOKEN` / `NOVEL_LAB_TOKEN`
- Automatic handshake + persistent local Agent token written to `service.json` (plus optional `EXOSCRIBE_TOKEN` / `NOVEL_LAB_TOKEN`; see [SECURITY.md](SECURITY.md))
- API keys are stored encrypted per user data dir (Windows DPAPI `config/.secrets.bin` / isolated store), never committed to the repo
- No telemetry, no outbound connections except to the LLM endpoint you configure

---

## Data Locations

| What | Where |
|---|---|
| Project data (database, corpus, assets) | `%LOCALAPPDATA%\暮冬念春` (Windows; override via `EXOSCRIBE_DATA_DIR` > `NOVEL_LAB_DATA_DIR` > `XUAN_DATA_DIR`) |
| Repository | source code only; `corpus/` is local and gitignored |
| API keys | `<data_dir>/config/.secrets.bin` (DPAPI-encrypted, machine-bound) |

---

## License

[MIT](LICENSE)

This repository contains no copyrighted source texts. The `corpus/` directory exists locally only and is gitignored.

---

## 中文

完整中文文档见 [README_ZH.md](README_ZH.md)。
