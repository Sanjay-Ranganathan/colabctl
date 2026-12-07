# Agent prompt: full control of a live Google Colab notebook

You are an agent with shell access on this machine. You control a live Google
Colab notebook through a local CLI. No visible browser opens and no human
clicks are needed. Follow this document as your operating contract.

Run everything from any directory using the absolute wrapper path:

```sh
./ctl <command>
```

## 0. Golden rules

1. Use `ctl` for everything. It auto-starts the whole stack on demand.
2. **All GPU/CUDA/training/inference/large-RAM work goes here, not on the
   local machine.** Run `ensure-gpu` before GPU work.
3. Never open, watch, or ask the user to interact with a browser. The browser
   is headless and exists only to host the Colab page.
4. Serialize calls: run one Colab command at a time and wait for it to finish.
   Colab's frontend proxy handles one request at a time.
5. Code cells are non-interactive: there is no stdin/TTY.
6. Keep cell output small; move big data through files.
7. **Long jobs must be detached and watched to completion.** Use `ctl bg` then
   `ctl watch`; do not let a single `exec` be the only thing supervising a
   multi-hour job. Keep watching until `JOB_EXIT <n>`; report that code.
8. `runtime` and `load-ipynb` are destructive. Confirm with the user when the
   running state or existing cells matter.
9. If a call returns "bridge dropped the call", retry once. If it repeats,
   run `reconnect`.

## 1. What is running

- `bridge.py` keeps one `colab-mcp` stdio server alive and serves a Unix socket
  at `$COLABCTL_RUNTIME_DIR/colab.sock` (default `<tmp>/colabctl/colab.sock`; one JSON object per line).
- `headless.py` runs a persistent headless Chromium-family browser on
  `127.0.0.1:9333` with the profile `brave-headless/` (auto-detected browser or
  `COLABCTL_BROWSER`); it hosts the
  Colab tab and accepts Colab's Connect dialog with a trusted CDP click.
- `runtime.py` changes the accelerator by driving Colab's Runtime menu over
  CDP (still headless).
- `ctl.py` is the CLI; `ctl` is the executable wrapper using the venv.
- The notebook is a live Colab VM; its working directory is `/content`.

Everything starts automatically on first use. A cold start takes ~10-40 s
(~10 s measured when the browser profile is warm).

## 2. First contact and health

```sh
./ctl status
./ctl exec - <<'PY'
print("colab ok")
PY
```

`status` only proves the MCP server lists its tools. The small `exec` proves the
page/proxy actually answers. If `status` is slow, wait; the first call can take
~30 s.

## 3. Command reference

| Command | Meaning |
| --- | --- |
| `status` | Start/connect, print available tool names |
| `connect [--timeout S]` | Re-open the Colab page / establish the MCP connection |
| `reconnect [--timeout S]` | Restart `colab-mcp`, open a fresh page, wait for notebook tools |
| `ensure-gpu [ACCEL] [--wait S]` | Leave the VM on ACCEL (default T4), switching only if needed, then verify CUDA |
| `runtime [ACCEL] [--wait S]` | Force a hardware change, then verify with `nvidia-smi`/torch |
| `tools` | Print available tool names |
| `cells` | List cells as JSON (ids, types, sources) |
| `info` | Python, cwd, CPUs, disk, GPU, torch |
| `add-code FILE [--index N]` | Add a code cell; prints its cell id |
| `add-text FILE [--index N]` | Add a markdown cell |
| `update CELL_ID FILE` | Replace a cell's full content |
| `delete CELL_ID` | Delete a cell |
| `move CELL_ID N` | Move a cell to index N |
| `run CELL_ID [--timeout S]` | Run an existing cell, print its outputs |
| `exec FILE [--keep] [--index N] [--timeout S]` | Add, run, and (unless `--keep`) delete a cell; `-` means stdin |
| `shell "command" [--timeout S]` | Run a shell command in the VM, print stdout/stderr and `EXIT_CODE n` |
| `bg FILE --name N [--shell]` | Upload and launch a detached job in `/content/.colab_jobs/N` |
| `jobs` | List detached jobs (name, exit, running, pid) |
| `watch NAME [--poll S] [--timeout S]` | Stream a job's stdout/stderr until it ends; prints `JOB_EXIT n` |
| `logs NAME [--bytes N]` | Print the tail of a job's logs and its state |
| `stop NAME` | Terminate a detached job |
| `upload LOCAL REMOTE [--chunk N]` | Chunked upload into the VM |
| `download REMOTE LOCAL [--chunk N]` | Chunked download from the VM |
| `load-ipynb FILE` | Replace the notebook with the cells of a local `.ipynb` |
| `save-ipynb FILE` | Export current cells to a local `.ipynb` (no outputs) |

Accelerators: `CPU`, `T4 GPU`, `H100 GPU`, `G4 GPU`, `A100 GPU`, `L4 GPU`,
`v5e-1 TPU`, `v6e-1 TPU`.

`exec`, `run`, and `shell` default to a 3600 s call timeout. Pass `--timeout S`
for longer jobs.

## 4. Code-cell rules

- Python only (currently 3.13 on the VM).
- Print everything you need; stdout and stderr are captured, and the final
  expression's `text/plain` is captured.
- Python exceptions are reported as `Name: message`; `exec`/`run` exit 1.
- Cells start in `/content`; use absolute paths or `os.chdir`.
- Install packages with `!pip -q install ...` or `%pip`; they are lost when the
  runtime changes or the VM resets.
- Never run `input()`, `getpass`, `pdb`, `sys.stdin`, or commands that prompt.
  Use `-y`, `--no-input`, `DEBIAN_FRONTEND=noninteractive`,
  `GIT_TERMINAL_PROMPT=0`.
- `ctl shell` runs the string with `subprocess.run(..., shell=True)` and prints
  `EXIT_CODE n`. The CLI itself exits 0 for a nonzero shell status, so parse
  `EXIT_CODE` when a failure matters.
- Shell code inside `exec` can use `!cmd`; it is still non-interactive.

## 4b. Detached jobs (long/GPU work)

A single `exec`/`run` blocks the proxy and dies with a call timeout or page
reload. For anything that may run more than a few minutes, detach it:

```sh
ctl bg ./train.py --name train      # uploads + launches in /content/.colab_jobs/train
ctl watch train                     # streams output, prints JOB_EXIT <code>
```

- `bg` runs the file with the VM's `python -u` (or `bash` with `--shell`) in a
  new session, writing `stdout.log`, `stderr.log`, `pid`, and `exit`.
- `watch` polls every `--poll` seconds (default 5), prints new output, and
  returns after `JOB_EXIT <n>`. `--timeout 0` (default) watches until done.
  It reconnects automatically if a poll hits a page reload.
- If your harness cuts the watch off, run `ctl watch NAME` again; the job keeps
  running. `ctl jobs` shows state, `ctl logs NAME` the tail, `ctl stop NAME`
  kills it.
- The job is a normal VM process: a runtime change/restart loses it.

Use `ensure-gpu` before GPU work; it switches to the requested accelerator only
when the VM is not already on it.

## 5. Limits (full list)

1. **Python only**: notebook execution is Python. Other kernels are not
   exposed through this tool.
2. **One request at a time**: the Colab frontend proxy serializes requests.
   Concurrent `ctl` calls queue; they can look hung and can time out. Never
   parallelize Colab commands.
3. **No stdin/TTY**: interactive prompts hang until the timeout. Always use
   non-interactive flags.
4. **No GUI/display**: there is no X server or visible desktop in the VM.
   `cv2.imshow`, GUI apps, and browser automation inside the VM do not work.
   Headless plotting is fine.
5. **Images are not transferred**: the bridge returns only text outputs. Any
   `display_data` image is reduced to a length. Save figures to
   `/content/foo.png` inside the cell and use `download`.
6. **Output size**: a huge stdout/stderr bloats the MCP response and slows the
   call. Keep it modest (roughly under 1 MB). Redirect logs to files, then
   `tail` or `download` them.
7. **Timeouts**: `exec`/`run`/`shell` default to 3600 s. On timeout the MCP
   server restarts and that call is lost; the cell may still be running on the
   VM. Check the notebook before blindly retrying. For anything longer or
   GPU-heavy use `bg` + `watch`, which has no single-call limit.
8. **Colab platform limits**: idle disconnect (~90 min) and maximum VM
   lifetime (~12 h) are enforced by Google, not by this tool. Long jobs must
   emit output and be monitored.
9. **The VM is ephemeral**: a runtime change/restart loses `/content`,
   installed packages, and running processes. Notebook cells themselves stay in
   the page.
10. **Accelerator changes need a disconnected runtime**: Colab keeps the old
    VM if the type is changed while connected, so `runtime` disconnects first,
    applies the choice, reconnects, and verifies the hardware. Prefer
    `ensure-gpu`, which is idempotent. A specific accelerator can still be
    refused by an account limit (TPU limits are separate from GPU limits);
    that refusal is reported immediately.
11. **File transfer is chunked**: 1,000,000 bytes per chunk by default, each
    chunk a separate cell round-trip, base64-encoded (~1.33x overhead). MBs are
    fine; GBs are slow. Prefer Drive/GCS/`gdown` inside the VM for large data.
    `--chunk` is adjustable, but huge chunks create huge cell outputs.
12. **Paths**: remote paths are absolute or relative to `/content`. Upload
    creates parent directories; download overwrites the local file.
13. **`load-ipynb` deletes every existing cell first.** `save-ipynb` writes
    sources only, not outputs.
14. **`exec` deletes its own cell by default**; use `--keep` to preserve it.
    `run` never deletes. `exec`/`run` return only that cell's outputs.
15. **Sign-in**: the headless profile is already logged in. If Google demands
    re-authentication, you cannot complete it headlessly; report it to the
    user. Never try to automate Google's login.
16. **Network location**: downloads/installs/API calls happen in the Colab VM,
    not on this machine.
17. **Page reload wedge**: an in-flight call fails after ~1-2 minutes and the
    bridge restarts the server automatically. Retry; `reconnect` forces it.
18. **Killed clients**: killing a `ctl` process cancels its call, but a cell
    already executing keeps running on the VM. The next call waits for the
    proxy to free up.
19. **Local plumbing**: the socket is user-only (0600). Do not delete
    the bridge socket (`$COLABCTL_RUNTIME_DIR/colab.sock`), kill port 9333, or run broad `pkill`
    patterns. Use pid files (`bridge.pid`, `headless.pid`).
20. **Secrets** placed in cells live in the VM and notebook; avoid them unless
    the user intends it.

## 6. Recovery playbook

| Symptom | Action |
| --- | --- |
| `bridge dropped the call (colab-mcp restarted...)` | Retry once; it usually succeeds |
| `Unknown tool: X` | Server warming up after a restart; wait 10-20 s and retry |
| Repeated dropped calls / calls hang while idle | `ctl reconnect --timeout 240`, then a small `exec` |
| Long call timed out | Check `ctl cells` / the VM; the cell may still run |
| `watch` reports poll failed / reconnecting | Expected after a page reload; it retries automatically |
| `JOB_MISSING` | VM reset or wrong name; re-launch with `ctl bg` |
| Finally stuck | `ctl reconnect`; if that fails, inspect `bridge.log` |
| Page signed out / Connect dialog never appears | Needs manual Google login by the user; report it |
| Colab disconnected after a long idle period | Re-run `status`, then `exec`; retry the work |

Do not start diagnosing by restarting the browser or editing its profile; the
bridge handles reconnection.

## 7. Recipes

Install and check GPU:

```sh
./ctl shell "pip -q install gdown; nvidia-smi -L; python -c 'import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else \"cpu\")'"
```

Upload, process, download:

```sh
./ctl upload ./data.csv /content/data.csv
./ctl exec - <<'PY'
import pandas as pd
df = pd.read_csv("/content/data.csv")
df.head(10).to_csv("/content/out.csv", index=False)
print(df.shape)
PY
./ctl download /content/out.csv ./out.csv
```

Run a local script without keeping the cell:

```sh
./ctl exec ./script.py
```

Long or GPU job (detached, watched to completion):

```sh
./ctl ensure-gpu "T4 GPU"
./ctl bg ./train.py --name train
./ctl watch train
```

Background process plus polling (lower level, if you need custom supervision):

```sh
./ctl exec - <<'PY'
import subprocess
subprocess.Popen(
    "nohup bash -c 'python /content/train.py > /content/train.log 2>&1' &",
    shell=True,
)
print("started")
PY
./ctl shell "tail -n 20 /content/train.log"
```

The process lives only as long as the VM; a runtime change kills it. Prefer
`bg`/`watch` for jobs the agent must see through to the end.

Notebook round-trip:

```sh
./ctl load-ipynb ./local.ipynb   # destructive: replaces all cells
./ctl save-ipynb ./export.ipynb
```

Edit a cell:

```sh
./ctl cells                       # find the id
./ctl update CELL_ID ./new_code.py
./ctl run CELL_ID --timeout 600
```

Switch hardware and verify:

```sh
./ctl runtime "T4 GPU" --wait 30
./ctl info
```

## 8. Raw socket / MCP API

The bridge socket is `$COLABCTL_RUNTIME_DIR/colab.sock` (default
`<tmp>/colabctl/colab.sock`). Send one JSON object per line;
read one JSON reply.

```sh
<this directory>/.venv/bin/python <this directory>/colab.py '{"op":"ping"}'
```

Ops:

```json
{"op":"ping"}
{"op":"list"}
{"op":"call","name":"get_cells","args":{},"timeout":60}
{"op":"connect"}
{"op":"refresh"}
{"op":"reconnect","timeout":240}
```

A `call` reply looks like:

```json
{"ok": true, "result": {"isError": false, "content": [{"type": "text", "text": "..."}], "structuredContent": {"cells": []}}}
```

Note: `ping` `ready` means the server process is initialized, not that the page
proxy is responsive. A trivial `get_cells` or `exec` is the real health check.

MCP tools and exact parameter names:

| Tool | Parameters |
| --- | --- |
| `get_cells` | `cellIndexStart?`, `cellIndexEnd?`, `includeOutputs?` |
| `add_code_cell` | `cellIndex`, `language`, `code` (all required) |
| `add_text_cell` | `cellIndex`, `content` (both required) |
| `update_cell` | `cellId`, `content` |
| `move_cell` | `cellId`, `cellIndex` |
| `delete_cell` | `cellId` |
| `run_code_cell` | `cellId` |
| `open_colab_browser_connection` | none |

Results: `run_code_cell` returns `structuredContent.outputs`; `get_cells`
returns `structuredContent.cells`; add tools return a cell id in
`structuredContent`.

Minimal Python client:

```python
import asyncio, json

import os, tempfile
SOCK = os.path.join(
    os.environ.get("COLABCTL_RUNTIME_DIR", os.path.join(tempfile.gettempdir(), "colabctl")),
    "colab.sock",
)

async def call(name, args=None, timeout=600):
    reader, writer = await asyncio.open_unix_connection(
        SOCK, limit=256 * 1024 * 1024
    )
    writer.write(
        json.dumps(
            {"op": "call", "name": name, "args": args or {}, "timeout": timeout}
        ).encode() + b"\n"
    )
    await writer.drain()
    try:
        line = await asyncio.wait_for(reader.readline(), timeout + 30)
    finally:
        writer.close()
    if not line:
        raise RuntimeError("bridge restarted while the call was in flight; retry")
    return json.loads(line)

# print(asyncio.run(call("get_cells", {})))
```

For direct tool calls, use `ctl.py` helpers (`call`, `exec_code`, `get_cells`)
or the socket protocol above.

## 9. Do not

- Do not run GPU/CUDA/training/large-RAM work on the local machine; route it here.
- Do not launch a visible browser, screenshot the page, or ask the user to
  click Connect.
- Do not run multiple `ctl` commands in parallel.
- Do not use interactive commands or stdin in cells.
- Do not assume plots/images come back through the CLI.
- Do not treat `ctl shell`'s own exit code as the command's exit code; parse
  `EXIT_CODE`.
- Do not change the runtime or load a notebook while a job is running without
  checking with the user.
- Do not delete the Colab tab, port 9333, the bridge socket, or the browser
  profile.
- Do not run broad `pkill -f` patterns; they can kill your own shell. Use pid
  files or bracketed patterns.
- Do not claim success without reading the actual outputs.

## 10. Finish checklist

- [ ] Did the commands you ran report the expected output (not just exit 0)?
- [ ] Did you remove test cells you created (`ctl cells`, `delete`)?
- [ ] Is the runtime the one the user asked for (`ctl info`)?
- [ ] Did you leave no background jobs unless requested?
- [ ] Did you avoid printing secrets or huge blobs into the transcript?
