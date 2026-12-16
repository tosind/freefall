# Freefall | West Work improvements

Independent MIT-licensed fork of walidboulanouar/freefall. The upstream
project, license, command grammar, confirmation rules, privacy controls,
ephemeral Codex threads, MCP isolation and emergency stop remain intact.

## Portable Windows x64 preview

Extract the entire ZIP to a short local folder in your profile. Open
`Start-Freefall.cmd` as a normal user. No MSI, administrator account,
system Python, PATH change or background service is needed. The executable
is unsigned. Leave Windows protections on. The upstream MSI is a separate build.

1. Startup runs a synthetic scroll in dry-run. It captures no real window.
2. Open a non-sensitive Notepad window and enter `notepad` when asked.
   The topmost visible instance is selected again for each task. Other
   windows of that process can also be visible. Try `scroll down`.
3. Use `/app` to change apps, `/workflows` to list local routines and
   `/workflow NAME` to preview one. The console reports elapsed time including
   process startup. It never repeats a failed task automatically.
4. Optional `/chatgpt` checks for your own Codex sign-in. When planning,
   Codex receives the task, app images and UI text. Dry-run prevents input
   but does not prevent sending this data to the planner. `/local` disables
   planning and closes Codex. Startup defaults to local only.
5. Only `/act TASK` plus a typed `YES` permits background input for one task.
   The client denies further confirmation requests and refuses drive mode.
   Press Esc twice to stop, or close the console if an elevated window has
   focus. Use `/quit` to exit. Delete the extracted folder to remove the app.
   User data under `~/.freefall` is separate.

The launcher sends each task over stdin. A fresh one-use secret authenticates
the client to an ephemeral loopback WebSocket. This console has no MCP
control listener. The standalone MCP setup is documented below.

## Windows ChatGPT plan (preview)

- Native Windows executable ownership and DACL inspection uses Win32 APIs.
- Only direct local `codex.exe` binaries are accepted, not `.cmd`, PowerShell
  wrappers, network drives, junctions or ambiguous executable paths. Owner and
  write rights must belong to the current user or trusted Windows system/admin
  identities. Unknown ACLs are refused rather than weakening the check.
- The Codex child environment retains normal Windows profile/system variables
  but never forwards provider API keys. Freefall does not read Codex tokens.
  API-key-only Codex sessions are refused in ChatGPT plan mode to avoid
  unexpected separate API billing.
- Install Codex from OpenAI's official distribution and sign in using
  `codex login`. Select `chatgpt:` as the Freefall provider. If automatic
  discovery cannot locate the executable, set `FREEFALL_CODEX_BIN` to its
  full native executable path (not the npm command shim). Run `freefall doctor`.
- A real Windows 11 desktop, live ChatGPT login, and rebuilt MSI are still
  release gates. Do not treat the old upstream MSI as a build of this fork.

## Low-latency local UI

Say or type `click "Search"`, `press "Apply"` or `focus "Search"` with
one app privately shared. A matching current accessibility table and unique
enabled control of the appropriate role skips the model. Missing, changed or ambiguous targets stop the quoted action without a planner retry. The native client
revalidates identity and every command still uses the existing safety gate.
This is in addition to the upstream instant grammar. The browser-only
shortcuts `focus the address bar`, `go to the top of the page` and
`go to the bottom of the page` also avoid the planner.

The already verified, locked-down Codex app-server now survives across
provider instances in the same work directory. On a warm process we skip
repeated CLI feature discovery and MCP enumeration. When it exits we do both
again. Do not infer speed relative to Skydive from unit tests: real model
latency requires an end-to-end measurement.

## Reusable workflows (all clients with live AX tables)

The optional user-authored `workflows.json` in Freefall's configured data
directory (default `~/.freefall`) supplies reusable app-specific routines.
Copy `examples/workflows.json` and customize the app identifier, visible
AX role and label. For a search field, a `word` index references a simple word
in the user-authored request, not an arbitrary command, credential, or model
output. Each step resolves against a fresh AX table. No stored pixel positions,
shell commands, automatic planner fallback or unattended retries.

The file is locally owned and not writable by other accounts. On Unix, use
`chmod 700 ~/.freefall` and `chmod 600 ~/.freefall/workflows.json`.
On Windows keep it in your own profile with its default private ACL.
Do not put credentials or confidential text in a routine.
MCP sees names, target app and step count, not the stored request.

## Agent integration (OpenClaw / Hermes / n8n)

Freefall exposes standard MCP. Prefer an installed local stdio MCP server
using command `freefall` and args `["mcp"]` if the calling agent supports it.
Otherwise start the existing authenticated HTTP server locally:

```sh
export FREEFALL_MCP_TOKEN="$(python -c 'import secrets; print(secrets.token_hex(32))')"
freefall mcp --http 127.0.0.1:8766
```

PowerShell equivalent:

```powershell
$env:FREEFALL_MCP_TOKEN = python -c "import secrets; print(secrets.token_hex(32))"
freefall mcp --http 127.0.0.1:8766
```

Use `http://127.0.0.1:8766/mcp` with an Authorization Bearer header in a
compatible MCP client, including a local n8n MCP Client. Keep the token in
the caller's local secret store; never expose this endpoint to the internet.
A compatible agent can also call the repository's JSON bridge from its
local shell (requires Freefall's Python dependencies):

```sh
python scripts/agent_bridge.py routines
python scripts/agent_bridge.py routine "search reports"
python scripts/agent_bridge.py wait TASK_ID
```

The bridge defaults to dry-run, does not output screenshots, does not accept
raw input commands, and refuses non-loopback endpoints. For execution,
explicitly choose background mode and share the correct target app in the UI.
The original app's confirmations, input lock, privacy and stop remain active.
The calling agent must handle stopped/timeout responses, not blindly retry.

New MCP tools:

| Tool | Output |
|---|---|
| freefall_routines | Routines for the currently shared private app |
| freefall_run_routine | Exact named plan; dry-run by default, no planner fallback |
| freefall_wait_task | Bounded task status polling, no screen data |

The MCP tools and bridge are platform-neutral; actual OpenClaw, Hermes and
n8n installation/configuration is not included or verified live. Use their
standard MCP or local command integration rather than sharing credentials.

## Validation

```sh
python -m pytest tests/test_westwork_improvements.py
python -m pytest tests/test_chatgpt_provider.py tests/test_routine_steps.py
```

Native Windows ACL regression is skipped on non-Windows systems. The
synthetic app tests do not post real desktop input or call live AI models.
