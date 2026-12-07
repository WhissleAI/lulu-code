# lulu-code

Personal AI middleware for Claude Code, Cursor, VS Code, and OpenCode. Lulu intercepts both text and voice input streams, enriches them with emotion, intent, and behavioral metadata, then passes the augmented context to your AI tool. Every interaction builds a personality profile that makes your coding assistant increasingly personalized over time.

## How it works

```
You (typing or speaking)
        |
   ┌────┴────┐
   v         v
 Text      Voice (Alt+V)
   |         |
   |    sox (mic) → Whissle ASR
   |         |
   v         v
┌──────────────────────────────────────┐
│          Lulu (middleware)            │
│                                      │
│  Text stream:                        │
│    regex → emotion + intent          │
│    async → behavioral profiling      │
│                                      │
│  Voice stream:                       │
│    ASR → transcription + emotion     │
│    + intent + demographics           │
│    + speech rate + speaker ID        │
│                                      │
│  Session start:                      │
│    personality + archetype loaded    │
│                                      │
│  Enriched input (text or voice)      │
│  + [user signal: emotion, intent]    │
│  + personality context               │
└──────────────┬───────────────────────┘
               v
┌────────────────────────────────────────────────┐
│  Claude Code / Cursor / VS Code / OpenCode     │
│                                                │
│  Receives enriched input with full             │
│  user context — acts on it                     │
│                                                │
│  + 42 MCP tools (calendar, email,              │
│    memory, research, drive, etc.)              │
└───────────────────────┬────────────────────────┘
                        v
          Whissle Gateway (api.whissle.ai)
          Personality, archetype, behavioral
          profile, conversation memory
```

Three layers:

| Layer | What it does | How |
|---|---|---|
| **Text stream** | Intercepts every typed prompt, extracts emotion + intent, enriches input before the AI tool sees it | Hooks (`UserPromptSubmit`, `SessionStart`) — Claude Code only |
| **Voice stream** | Alt+V push-to-talk — streams audio to Whissle ASR, returns transcription with emotion, intent, demographics, speech rate, speaker ID | `claude-voice` PTY wrapper |
| **MCP tools** | 42 tools — calendar, email, contacts, memory, research, web search, Drive, Tasks, finance, media, navigation, weather | MCP server (`server.py`) — all clients |

## Lulu·Arc: local intelligence for coding agents

Lulu·Arc puts Whissle's on-device models in front of the coding agent on every turn. They are Arc Tagger, Arc
Transcriber and a small embedder, served by the Whissle model server on loopback. The
agent (Claude Code, OpenCode) still does the reasoning. Arc does the fast, synchronous reading around it: what was
asked, what it names, what was decided before, and whether it got done.

```
prompt ──> Arc Tagger (intent, act, people, PII)  ─┐
       └─> code signals (files, symbols, asks)    ─┼─> director (Mamba-3, per user) ─> act + needs
ledger (entities, project notes) ── recall ───────┤                                  │
code index (FTS5 + vectors) ── pointers ──────────┘                                  v
                                  one context block: act + directive · checklist · related · notes · code: file:line
tool calls ──> checklist evidence (edits, test runs) · ledger           Stop ──> unverified asks? block once
next prompt ──> outcome labels (correction, "just do it", "plan first", clean turn) ──> director learns
```

| Signal | What it does | Where |
|---|---|---|
| **Intent + act** | Arc reads command / question / statement and device-directedness, which regex cannot | `lulu_arc/events.py` `arc_read` |
| **Code entities** | files, dirs, symbols, URLs, issue refs, pasted errors, code blocks. Arc is not code-aware: it reads `src/a.ts` as an organization | `lulu_arc/signals.py` |
| **Asks → checklist** | each prompt is split into atomic asks (lists, sentences, imperative clauses). Edits and test runs are the evidence. Stop blocks **once** when an ask has none | `lulu_arc/checklist.py` |
| **Entity ledger** | per repository: what was named, when, together with what (scored by frequency × recency), plus notes you state ("we use uv", "don't touch migrations/") | `lulu_arc/ledger.py` |
| **Code RAG** | incremental index (FTS5 over identifiers + MiniLM vectors), built in the background. The agent gets `path:start-end (defs)` pointers, never file contents | `lulu_arc/rag.py` |
| **Director** | picks the approach per prompt: `DIRECT`, `PLAN_FIRST`, `PARALLELIZE` (one subagent per independent group), `CLARIFY`, `EXPLAIN`, `CORRECT`, `CONTINUE`, plus *needs* (recall, RAG, checklist, verify, tests) | server: `/v1/director/lulu-code/*`; rules fallback in `events.rules` |
| **Voice** | `claude-voice --local-ear` uses the on-device Arc Transcriber, biased to this repo's names (`lulu-arc names`) | `claude-voice/src/asr-client.ts` |

**How it learns.** Every prompt, tool result and Stop is one step in the director's event stream, in the feature
spec at `whissle-model-server/apps/lulu-code.json`. The labels come from what you do next:

| What you do next | Label |
|---|---|
| Correct the agent ("no", "revert", "you forgot…") | the previous turn is penalised |
| Say "just do it" after a question | `DIRECT` |
| Say "plan first" | `PLAN_FIRST` |
| Say "do these in parallel" | `PARALLELIZE` |
| End a turn cleanly, with every ask done or verified | a reward |

The server fits a small per-user adapter on these outcomes. It accepts the adapter only when held-out turns do not
get worse, and rolls it back if its changed decisions get undone. It retrains the base model with the
PromptingNemo-private `app_director` recipe once enough labelled turns exist. Until then the transparent rules
decide, and the model runs in guarded mode.

**Privacy.** All of it is local. The model server listens on 127.0.0.1 with a per-install token
(`~/.lulu/wms.json`), and state lives in `~/.lulu` (sessions, per-project ledger and index), never in your
repository. Text written to logs is redacted first: Arc's private-name, contact and secret spans become `<pii>`, and
token-shaped strings become `<secret>`. The only cloud call is the existing Lulu profile log, and only when a
Whissle token is configured.

**Keys you paste.** `OPENAI_API_KEY=sk-...` (or a bare key of a known format) in a prompt goes to the macOS
Keychain (a 0600 file elsewhere) under this project; every local copy (ledger, checklist, director log) sees only
`<secret:NAME>`. When the project runs, `lulu_secrets(action="apply")` appends the held keys missing from `.env`
(existing lines untouched, chmod 600, added to `.gitignore`) and returns names only, so the model never retypes a
value. SessionStart lists keys `.env.example` wants that `.env` lacks; a failed command naming a held key gets a
one-line hint. The prompt itself has already gone to the model provider: Lulu stops further copies, it cannot unsend.

**Run it.**

```bash
./setup.sh --claude-code            # or --opencode: also installs ~/.config/opencode/plugin/lulu-arc.ts
lulu-arc install --assets minimal   # the shared Whissle model server, native, into ~/.whissle (setup.sh does this)
lulu-arc serve                      # start it if it is not running
lulu-arc secrets list|apply|add NAME|forget NAME
lulu-arc status                     # models, index, director numbers
lulu-arc index                      # (re)index this repository now
LULU_VERIFY=note claude             # Stop never blocks (block | note | off)
```

The MCP tools are `lulu_recall`, `lulu_entities`, `lulu_checklist`, `lulu_search_code`, `lulu_transcribe` and
`lulu_director_stats`, `lulu_secrets`. Everything fails open: with no model server you get the rules, the regex signals and FTS-only
code search. Hooks take about 80–220 ms.

## Install

```bash
git clone https://github.com/WhissleAI/lulu-code.git
cd lulu-code
./setup.sh
```

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/), and CMake with a C compiler (Xcode Command Line Tools on a
Mac) for the native engines. The installer, local first (no account, no token):
1. Checks prerequisites (Python 3.11+, Claude Code CLI, jq)
2. Sets up the Python venv and MCP server (Lulu·Arc tools)
3. Installs the Whissle model server natively into `~/.whissle` (asks: minimal ~35 MB | voice | full). Its code is
   a 2.6 MB package pinned in `lulu_arc/server_release.json` and checked by sha256; the models you pick and the
   built-in director come with it. No GitHub access is needed. The server runs while a coding session is open
   and stops a minute after the last one closes (`LULU_ARC_AUTOSTART=1` keeps it always on)
4. Configures MCP for Claude Code, Cursor, OpenCode and/or Claude Desktop, and the Claude Code hooks

Restart your AI tool after setup. Update later with `git pull && ./venv/bin/lulu-arc install`: it downloads a newer
server package when `server_release.json` pins one. Whissle developers can run the private repo instead:
`lulu-arc install --ref main` (needs `gh auth login` with WhissleAI access) or `LULU_WMS_REPO=<checkout>/wms`.

**Voice:** use Claude Code's built-in `/voice` (hold Space to talk; needs a claude.ai login and SoX). Spoken
prompts go through Lulu·Arc like typed ones. For offline voice on the local Arc ear, add `--voice` (claude-voice).

**Whissle cloud tools** (calendar, email, contacts, Drive, research, ...): add `--cloud`; it asks for a token from
[lulu.whissle.ai/access](https://lulu.whissle.ai/access). Without it those tools are not registered at all.

### Setup flags

```bash
./setup.sh                  # interactive: pick clients
./setup.sh --all            # configure all clients at once
./setup.sh --claude-code    # Claude Code only
./setup.sh --cursor         # Cursor only
./setup.sh --claude-desktop # Claude Desktop only
./setup.sh --opencode       # OpenCode only
./setup.sh --cloud          # also the Whissle cloud tools (token)
./setup.sh --voice          # also claude-voice (offline voice, Node.js + sox)
./setup.sh --voice-only     # only claude-voice
./setup.sh --no-arc         # skip Lulu·Arc
```

## Text hooks

Configured automatically by `./setup.sh` for Claude Code. Two hooks with visible spinners:

**SessionStart** — fires once when Claude Code starts. Shows `Lulu: loading your personality...` spinner. Fetches your personality profile and archetype from the Lulu backend, injects it as context so your AI tool knows your communication style from the first prompt.

**UserPromptSubmit** — fires on every Enter press. Shows `Lulu: reading emotion + intent...` spinner. Runs local regex to extract emotion and intent (~5ms), returns it as `additionalContext` that Claude sees:
```
[user signal: emotion=ANGRY (60%), intent=QUERY (70%)]
```
Also fires an async API call to log the text for behavioral profiling (non-blocking).

Debug hooks: `claude --debug hooks`

## Voice input

```bash
claude-voice                              # single user
claude-voice --speakers karan,reviewer    # collaborative — pair programming
claude-voice --model sonnet               # pass-through Claude flags
claude-voice --continue                   # resume last conversation
```

Press **Alt+V** to toggle recording. Speak your prompt. Press **Alt+V** to stop. Your speech is transcribed in real-time with metadata injected inline:

```
fix the auth middleware <!-- voice: speaker:karan, emotion:ANGRY, intent:COMMAND -->
```

Claude-voice also maintains `.claude-voice/context.md` with conversation dynamics, speaker profiles, and planning recommendations that Claude reads before responding.

### What gets analyzed

| Input type | Emotion | Intent | Demographics | Speech rate | Speaker ID |
|---|---|---|---|---|---|
| **Typed text** (hooks) | Yes | Yes | — | — | — |
| **Typed text** (claude-voice) | Yes | Yes | Yes | — | Primary speaker |
| **Voice** (claude-voice) | Yes (acoustic) | Yes (acoustic) | Yes | Yes | Yes (embeddings) |

All input types feed the same personality pipeline.

## MCP Tools (42)

| Category | Tools |
|---|---|
| **Core** | `ask_agent`, `deep_research`, `get_user_context`, `get_user_personality` |
| **Memory** | `search_memories`, `store_memory` |
| **Calendar** | `check_calendar`, `create_calendar_event`, `set_reminder` |
| **Email** | `check_email`, `send_email` |
| **Contacts** | `search_contacts` |
| **Google Drive** | `search_drive`, `save_to_sheet`, `read_from_sheet` |
| **Google Tasks** | `create_task`, `list_tasks`, `complete_task` |
| **Web Search** | `web_search`, `read_url`, `fetch_news`, `get_news` |
| **Finance** | `get_stock_price`, `get_crypto_price`, `convert_currency` |
| **Media** | `search_videos`, `generate_image`, `analyze_image`, `analyze_audio`, `analyze_video` |
| **Utilities** | `translate_text`, `calculate`, `run_code`, `analyze_document`, `extract_text_metadata` |
| **Navigation** | `search_places`, `get_directions` |
| **Weather** | `get_weather`, `daily_briefing` |
| **Scheduling** | `schedule_recurring`, `list_scheduled_tasks`, `cancel_scheduled_task` |
| **Settings** | `set_preference` |

## Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `WHISSLE_API_TOKEN` | One of | — | API token (`wh_...`) from lulu.whissle.ai/access |
| `WHISSLE_USER_ID` | these | — | Device/user ID from the Whissle app |
| `WHISSLE_USER_NAME` | No | — | Your name (personalized responses) |
| `WHISSLE_LOCATION` | No | — | Default location (weather/places) |
| `WHISSLE_ASR_URL` | No | `wss://api.whissle.ai/asr/stream` | ASR WebSocket endpoint |
| `WHISSLE_ASR_LANGUAGE` | No | `en` | Speech recognition language |

## Project Structure

```
lulu-code/
  setup.sh               # Unified installer — MCP + hooks + voice
  server.py              # MCP server — 42 tools
  pyproject.toml         # Python package config
  Dockerfile             # Cloud Run deployment (MCP only)
  hooks/
    prompt-submit.py     # UserPromptSubmit — Arc read-out, checklist, recall, code pointers, director
    session-start.py     # SessionStart — personality + archetype, starts the model server, project recall
    post-tool-use.py     # PostToolUse — checklist evidence, ledger
    stop.py              # Stop — checklist verification (blocks once)
    session-end.py       # SessionEnd — index refresh, pruning
    shared.py            # Shared config, regex patterns, async profile logging
  lulu_arc/              # Lulu·Arc: signals, events (director features + rules), checklist, ledger, rag,
                         #   session (outcome labels), engine (hook logic), wms (model server client), cli
  opencode/lulu-arc.ts   # OpenCode plugin (same logic via `lulu-arc hook`)
  tests/                 # pytest
  claude-voice/
    claude-voice          # Shell entrypoint — loads token, launches PTY wrapper
    bin/claude-voice.mjs  # Node.js bin entrypoint for npm link
    package.json
    src/
      index.ts            # PTY wrapper, Alt+V intercept, system prompt injection
      mic.ts              # Microphone capture via sox/rec (16kHz PCM)
      asr-client.ts       # WebSocket client for Whissle ASR streaming
      metadata.ts         # SessionContextStore — context.md + planning recommendations
      speaker-tracker.ts  # Multi-speaker identification via cosine similarity
      text-metadata.ts    # Text intent/emotion classification (regex)
```

## Manual MCP Setup

If you prefer not to use `./setup.sh`:

**Claude Code** — `~/.claude.json` (MCP config) + `~/.claude/settings.json` (hooks):
```json
{
  "mcpServers": {
    "whissle": {
      "command": "/path/to/lulu-code/venv/bin/python",
      "args": ["/path/to/lulu-code/server.py"],
      "env": {
        "WHISSLE_API_TOKEN": "wh_your_token_here",
        "WHISSLE_USER_NAME": "Your Name",
        "WHISSLE_LOCATION": "Your City"
      }
    }
  }
}
```

**Cursor** — `~/.cursor/mcp.json`:
```json
{
  "mcpServers": {
    "whissle": {
      "command": "/path/to/lulu-code/venv/bin/python",
      "args": ["/path/to/lulu-code/server.py"],
      "env": { "WHISSLE_API_TOKEN": "wh_your_token_here" }
    }
  }
}
```

**OpenCode** — `~/.config/opencode/opencode.json`:
```json
{
  "mcp": {
    "whissle": {
      "type": "local",
      "command": ["/path/to/lulu-code/venv/bin/python", "/path/to/lulu-code/server.py"],
      "environment": {
        "WHISSLE_API_TOKEN": "wh_your_token_here",
        "WHISSLE_USER_NAME": "Your Name",
        "WHISSLE_LOCATION": "Your City"
      }
    }
  }
}
```

## Troubleshooting

**Hooks not firing** — Run `claude --debug hooks` to see hook lifecycle. Check `~/.claude/settings.json` has the `hooks` section. Restart Claude Code after setup.

**`sox not found`** — Install sox: `brew install sox` (macOS) or `sudo apt install sox` (Linux)

**`claude` not found** — Install Claude Code: `npm install -g @anthropic-ai/claude-code`

**Voice server connection failed** — Check your token is valid and you have internet connectivity

**MCP tools not appearing** — Restart your AI tool after `./setup.sh`. Check the relevant config file has the `whissle` MCP entry:
- Claude Code: `~/.claude.json` (MCP servers) and `~/.claude/settings.json` (hooks)
- Cursor: `~/.cursor/mcp.json`
- OpenCode: `~/.config/opencode/opencode.json`

**Token expired** — Re-run `./setup.sh` to enter a new token, or edit `~/.claude-voice/.env` directly.

## Uninstall

**Claude Code:**
Remove the `whissle` entry from `mcpServers` in `~/.claude.json` and `~/.claude/settings.json`. Remove the `hooks` key from `~/.claude/settings.json`.

**Cursor:** Remove the `whissle` entry from `~/.cursor/mcp.json`.

**OpenCode:** Remove the `whissle` entry from the `mcp` section in `~/.config/opencode/opencode.json`.

## Licence

Lulu Code is licensed under CC BY-NC 4.0 plus the Whissle terms in [LICENSE](LICENSE): non-commercial use only.
Commercial use needs a separate written licence from Whissle Inc. (https://whissle.ai).

The models and services it downloads or connects to (Arc Tagger, Arc Transcriber, Arc Sound and the Whissle model
server) keep their own licences. Third-party components keep theirs too: see [NOTICE](NOTICE).
