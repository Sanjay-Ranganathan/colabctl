<div align="center">

<img src="docs/logo.svg" alt="colabctl logo" width="96" height="96">

# colabctl

**Headless, scriptable control of a live Google Colab VM.**<br/>
No browser. No clicks. A real GPU, from your terminal — and from your AI agents.
<p>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776AB.svg">
  <img alt="Built on colab-mcp" src="https://img.shields.io/badge/built%20on-colab--mcp-FF6F00.svg">
  <img alt="PRs welcome" src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg">
</p>

[Quick start](#quick-start) · [Commands](#commands) · [Long jobs](#long-jobs-that-dont-die) · [Agent integration](#agent-integration) · [How it works](#how-it-works)

</div>

---

`colabctl` is a small CLI that drives a real Google Colab notebook end-to-end
without a visible browser. It keeps a headless Chromium session alive, bridges
Google's official [`colab-mcp`](https://github.com/googlecolab/colab-mcp), and
gives you (and any coding agent) full control of a Colab VM: run code, open a
shell, switch GPUs, move files, and supervise multi-hour jobs until they finish.

> **Why this exists.** Colab gives you a free/paid GPU, but it's built for a
> human in a browser tab. `colabctl` makes that GPU a dependable, automatable
> compute box — the kind an agent can actually use.

## Highlights

- **Headless & hands-free.** A persistent headless browser hosts the Colab tab.
  The Connect dialog is accepted automatically (trusted CDP click). No display,
  no manual sign-in flow during use.
- **Full VM control.** Execute Python, run shell commands, add/edit/move cells,
  upload/download files, load/save `.ipynb` notebooks.
- **GPU on demand.** `ensure-gpu` switches to a T4/A100/L4/… only when needed
  and verifies `torch.cuda`. `runtime` forces a hardware change.
- **Jobs that don't die.** `bg` + `watch` run work detached inside the VM and
  stream it until `JOB_EXIT <code>` — surviving call timeouts and page reloads.
- **Self-healing.** Auto-starts on first use. Detects a wedged proxy, restarts
  the server, and retries. A killed client cancels its call instead of hanging
  the queue.
- **Agent-ready.** Ships an OpenCode skill + always-on policy so every chat
  routes GPU work to Colab automatically. Works equally well as a plain CLI.
- **Tiny & auditable.** Pure Python, a handful of files, no daemon framework.
  Talks to the official `colab-mcp` over stdio and a local Unix socket.

## Quick start

### Prerequisites

- Linux, Python 3.10+ (for the local bridge), and `git` (to install colab-mcp)
- A Chromium-based browser (`brave-browser` / `google-chrome` / `chromium`)
- A Google account signed into Colab (one-time, in a normal browser profile —
  see [Setup](#setup))

### Install

```sh
git clone https://github.com/Sanjay-Ranganathan/colabctl.git
cd colabctl

python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

> The first run also needs the `colab-mcp` browser connection to be authorized
> once in your headed browser profile (Colab's standard MCP consent). After
> that the headless profile reuses the session.

### First run

```sh
./ctl status                 # auto-starts everything, lists tools
./ctl exec - <<'PY'
print("hello from Colab")
PY
```

`status` proves the MCP tools are up; the small `exec` proves the notebook
proxy actually answers. A cold start takes ~10–40 s.

## Commands

| Command | What it does |
| --- | --- |
| `status` / `tools` | Start/connect and list available MCP tools |
| `connect` / `reconnect` | (Re)establish the notebook connection |
| `ensure-gpu [ACCEL]` | Move to a GPU (default `T4 GPU`) only if needed, verify CUDA |
| `runtime ACCEL [--wait S]` | Force a hardware change, then verify with `nvidia-smi`/torch |
| `info` | Python, CPU, disk, GPU, torch/CUDA on the VM |
| `exec FILE\|- [--keep] [--timeout S]` | Run a Python cell (`-` = stdin); prints output |
| `shell "CMD" [--timeout S]` | Run a shell command in the VM; prints `EXIT_CODE n` |
| `run CELL_ID [--timeout S]` | Run an existing cell |
| `cells` | List cells (id, type, source) |
| `add-code` / `add-text` / `update` / `delete` / `move` | Edit notebook cells |
| `upload LOCAL REMOTE` / `download REMOTE LOCAL` | Chunked file transfer |
| `load-ipynb FILE` / `save-ipynb FILE` | Replace/export the notebook (sources) |
| `bg FILE --name N [--shell]` | Launch a detached job in `/content/.colab_jobs/N` |
| `watch NAME [--poll S]` | Stream a job until `JOB_EXIT <code>` (auto-reconnects) |
| `jobs` / `logs NAME` / `stop NAME` | Inspect, tail, or kill detached jobs |

Accelerators: `CPU`, `T4 GPU`, `H100 GPU`, `G4 GPU`, `A100 GPU`, `L4 GPU`,
`v5e-1 TPU`, `v6e-1 TPU`.

## Long jobs that don't die

A single `exec`/`run` holds one MCP call. That's fine for quick work, but a
multi-hour training run can outlive a call timeout or a page reload.

`colabctl` solves this with detached jobs:

```sh
./ctl ensure-gpu "T4 GPU"
./ctl upload ./train.py /content/train.py
./ctl bg /content/train.py --name train      # launches in a new session
./ctl watch train                            # streams until JOB_EXIT <code>
```

- The job runs under `/content/.colab_jobs/<name>/` (`stdout.log`, `stderr.log`,
  `pid`, `exit`). It is **not** tied to your MCP call.
- `watch` polls for new output and **reconnects automatically** on a page reload.
- If *your* terminal/harness drops, the job keeps running — just
  `./ctl watch train` again.
- `ctl jobs` / `ctl logs train` / `ctl stop train` manage it.

**Rule of thumb:** anything GPU or longer than a couple minutes → `bg` + `watch`.
Always wait for `JOB_EXIT` and report the code.

## Agent integration

`colabctl` was built to be driven by coding agents.

- **OpenCode (first-class):** an always-on policy in `AGENTS.md` plus the
  `colab-gpu` skill routes GPU work to Colab in every chat and enforces the
  "watch until `JOB_EXIT`" rule. See [`integrations/opencode/`](integrations/opencode/).
- **Any agent with a shell:** give it `AGENT_PROMPT.md` — a drop-in operating
  contract (commands, limits, recovery, recipes). Point it at `./ctl` and it
  can run the VM.
- **Programmatic:** the bridge speaks one-JSON-per-line over a Unix socket
  (`$COLABCTL_RUNTIME_DIR/colab.sock`, default `<tmp>/colabctl/colab.sock`).
  See [Programmatic use](#programmatic-use).

## Programmatic use

```sh
.venv/bin/python colab.py '{"op":"call","name":"get_cells","args":{},"timeout":60}'
```

Ops: `ping`, `list`, `call` (`name`, `args`, `timeout`), `connect`, `refresh`,
`reconnect`. The eight proxied MCP tools are `add_code_cell`, `add_text_cell`,
`delete_cell`, `get_cells`, `move_cell`, `open_colab_browser_connection`,
`run_code_cell`, `update_cell`.

From Python, use `ctl.py` helpers (`rpc`, `call`, `exec_code`) or
`asyncio.open_unix_connection` against the socket.

## How it works

```
agent / shell
    │  ./ctl ...
    ▼
ctl.py  ──json/line──▶  $COLABCTL_RUNTIME_DIR/colab.sock
                            │
                        bridge.py  (keeps one session alive)
                            │ stdio (MCP)
                        run_colab_mcp.py  (colab-mcp, patched)
                            │ WebSocket (loopback)
                        Colab frontend  ◀── headless Brave (CDP)
                            │
                        Colab VM  (/content, GPU)
```

- **`bridge.py`** — holds one `colab-mcp` process and a single browser session
  behind a Unix socket. Restarts on a wedged proxy, reaps orphaned children,
  pauses health probes while a real cell is running, and treats an in-flight
  call whose page went idle as lost (so a retry recovers). A killed client
  cancels its call instead of blocking the queue.
- **`headless.py`** — persistent headless Brave/Chromium on `127.0.0.1:9333`
  with a dedicated profile. Seeds the `loopback_network` permission (headless
  Chrome can't show the prompt) and accepts the Colab Connect dialog with a
  trusted CDP mouse click.
- **`run_colab_mcp.py`** — launches `colab-mcp` with a patched `websockets.serve`
  (single shared port for IPv4/IPv6, 64 MiB frames).
- **`runtime.py`** — drives the Runtime → Change runtime type menu over CDP
  (trusted input only) and confirms the warning dialog.
- **`cdp.py`** — a minimal DevTools Protocol client. No Selenium/Playwright.

## Setup

1. **Sign in once, in the profile the tool uses.** The headless browser has its
   own profile (`./brave-headless/`, gitignored), so signing in elsewhere does
   not transfer. Start your browser headed against that profile, sign into
   Colab, then close it:

   ```sh
   brave-browser --user-data-dir="$PWD/brave-headless" \
     https://colab.research.google.com
   ```

   (Use your own binary; `COLABCTL_BROWSER` selects it for the headless run too.)
2. **Let it find your browser, or point it at one.** `paths.py` auto-detects
   Brave/Chrome/Chromium (known locations, then `PATH`). If yours is somewhere
   unusual, set `COLABCTL_BROWSER=/path/to/browser`.
3. **First connection:** the Colab MCP consent dialog is auto-clicked by
   `headless.py`. If Google later demands re-authentication, repeat step 1; the
   tool never automates Google login.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `COLABCTL_BROWSER` | auto-detect | Chromium-family binary to drive |
| `COLABCTL_RUNTIME_DIR` | `<tmp>/colabctl` | Where the Unix sockets live (mode `0700`) |

The headless profile and logs stay in the repo directory (`brave-headless/`,
`headless.log`, `bridge.log`), all gitignored.

## Limits & honest notes

- **The VM is ephemeral.** A runtime change or reset wipes `/content`, packages,
  and processes. Notebook cells in the page survive; VM state does not.
- **One request at a time.** The Colab frontend serializes proxy calls — never
  parallelize `ctl` commands.
- **No stdin / no GUI.** Cells are non-interactive and headless.
- **Images don't come back as images.** Save plots to `/content/*.png` and
  `download` them.
- **Accelerator changes need a disconnected runtime.** Colab keeps the old VM
  if you change the type while connected, so `runtime` disconnects, applies the
  choice, reconnects, and verifies the hardware with a real cell. `ensure-gpu`
  does this for you and is safe to re-run. Account limits can still refuse a
  specific accelerator (TPU limits are separate from GPU limits); Colab's
  refusal is reported immediately instead of hanging on "Connecting".
- **This automates a browser UI.** It's resilient to the dialog/tag drift we've
  seen, but a large Colab frontend change can require a selector update (that's
  what `headless.py`/`runtime.py` isolate).

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `bridge dropped the call… retry` | Retry once; the bridge restarted the server |
| `Unknown tool: …` | Server warming up after reconnect — wait 10–20 s |
| Hangs / repeated drops | `./ctl reconnect --timeout 240`, then a small `exec` |
| `watch` says reconnecting | Expected on a page reload; it resumes automatically |
| `JOB_MISSING` | VM reset or wrong name; relaunch with `bg` |
| `runtime did not settle on …` | The page and the VM disagree — re-run `ensure-gpu`; if it persists, `./ctl reconnect --timeout 240` |
| `Colab refused the accelerator: …` | Account-level limit for that accelerator (TPU limits differ from GPU); pick another, e.g. `ensure-gpu "T4 GPU"` |
| Connect dialog never completes | Google session expired — re-auth in a headed browser |

Logs: `bridge.log`, `headless.log`. State: `brave-headless/` (profile). Sockets
live in `$COLABCTL_RUNTIME_DIR` (default `<tmp>/colabctl`, mode `0700`).

## Repo layout

```
ctl / ctl.py          CLI (the thing you run)
bridge.py             persistent MCP bridge + watchdog
headless.py           headless browser daemon + Connect click
runtime.py            accelerator switching over CDP
cdp.py                minimal CDP client
paths.py              shared runtime paths + browser discovery
run_colab_mcp.py      colab-mcp launcher (websocket patch)
colab.py              tiny raw-socket client
browser-open          routes MCP's browser-open into the daemon
AGENT_PROMPT.md       drop-in operating contract for agents
integrations/         OpenCode skill + always-on policy
```

## Security

- The bridge socket is user-only (`0600`). The headless browser binds DevTools
  to `127.0.0.1:9333`.
- The browser profile (`brave-headless/`) contains your Google session cookies —
  it is gitignored and should never be committed.
- Never put secrets into notebook cells you don't intend to persist on the VM.

## License

[MIT](LICENSE) · built on top of Google's
[colab-mcp](https://github.com/googlecolab/colab-mcp) (Apache-2.0).
