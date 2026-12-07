---
name: colab-gpu
description: Control a live headless Google Colab VM for any GPU, CUDA, training, inference, large-RAM or heavy-compute task. Use whenever a task needs a GPU, mentions CUDA/torch/training/fine-tuning/embeddings/Colab, or would strain this machine. Routes compute to Colab, runs long jobs detached, and watches them to completion.
---

# colab-gpu

This machine has a persistent, headless Google Colab stack. Use it as the GPU
box for every GPU/heavy task; do not run CUDA, training, or large-memory work
on the local machine.

Entry point (works from any directory, auto-starts the stack):

```sh
/path/to/colabctl/ctl <command>
```

No browser is visible and no human click is needed. The first call cold-starts
the stack (~10-40 s).

## Routing rule

| Task | Where |
| --- | --- |
| CUDA, torch, training, fine-tuning, inference, embeddings | Colab |
| Large RAM (> a few GB), big dataframes, heavy compute | Colab |
| Needs a file/artifact from this machine | `upload` -> run -> `download` |
| Trivial CPU-only text work | Locally |

If in doubt about GPU need, check with `ctl info` first.

## Start and health

```sh
/path/to/colabctl/ctl status
/path/to/colabctl/ctl exec - <<'PY'
print("colab ok")
PY
```

`status` only proves the MCP tools are listed; the trivial `exec` proves the
page/proxy answers. Then pin a GPU:

```sh
/path/to/colabctl/ctl ensure-gpu "T4 GPU"   # no-op if already on it
```

`ensure-gpu` prints the VM info and verifies `torch.cuda.is_available()`.

## Long jobs: run detached, then watch to completion

A single `exec`/`run` blocks the proxy and can be lost to a call timeout or a
page reload. For anything that may take more than a few minutes (anything GPU),
use the detached runner:

```sh
/path/to/colabctl/ctl bg ./train.py --name train
/path/to/colabctl/ctl watch train          # streams stdout/stderr
```

- The job runs under `/content/.colab_jobs/<name>/` with `stdout.log`,
  `stderr.log`, `pid`, and `exit`.
- `watch` ends with `JOB_EXIT <code>`; **keep watching until it appears and
  report that code.** Add `--poll 2` for tighter progress and `--timeout 0`
  (default) to never give up.
- If your own shell call is cut off, just run `ctl watch <name>` again; the job
  kept running. `ctl jobs` lists state, `ctl logs <name>` shows the tail,
  `ctl stop <name>` kills it.
- Shell jobs: `ctl bg ./run.sh --name x --shell`.
- The `watch` loop reconnects automatically; if the VM resets the job is gone
  (`JOB_MISSING`) and must be restarted.

If a job is expected to finish quickly, a plain `exec` is fine:

```sh
/path/to/colabctl/ctl exec ./quick.py
```

## Commands

| Command | Meaning |
| --- | --- |
| `status` / `tools` | Start/connect, list MCP tools |
| `connect` / `reconnect` | (Re)establish the notebook connection |
| `ensure-gpu [ACCEL]` | Leave the VM on a GPU, switching only if needed |
| `runtime ACCEL [--wait S]` | Force a hardware change (reboots the VM) |
| `info` | Python, CPU, disk, GPU, torch/CUDA |
| `exec FILE\|- [--keep] [--timeout S]` | Add, run, delete a cell; blocks until done |
| `shell "CMD" [--timeout S]` | Shell in the VM; prints `EXIT_CODE n` |
| `bg FILE --name N [--shell]` | Launch a detached job |
| `jobs` / `watch N` / `logs N` / `stop N` | Manage detached jobs |
| `upload LOCAL REMOTE` / `download REMOTE LOCAL` | Chunked file transfer |
| `cells` / `add-code` / `add-text` / `update` / `delete` / `move` / `run` | Notebook editing |
| `load-ipynb` / `save-ipynb` | Replace/export the notebook |

Accelerators: `CPU`, `T4 GPU`, `H100 GPU`, `G4 GPU`, `A100 GPU`, `L4 GPU`,
`v5e-1 TPU`, `v6e-1 TPU`.

## Hard rules

1. **One `ctl` call at a time.** Colab's proxy serializes requests; parallel
   calls hang and time out.
2. **No stdin/TTY in cells.** Always use `-y`, `--no-input`,
   `DEBIAN_FRONTEND=noninteractive`, `GIT_TERMINAL_PROMPT=0`.
3. **Images are not returned.** Save figures to `/content/x.png` and
   `download` them.
4. **Keep output small** (< ~1 MB). Redirect logs to files and use
   `ctl logs`/`tail`.
5. **The VM is ephemeral.** A runtime change/restart loses `/content`,
   packages, and processes. Reinstall packages each run; re-check with `info`.
6. **`runtime` and `load-ipynb` are destructive.** Confirm when state matters.
7. **Never automate Google login.** The profile is already signed in; if Google
   asks for re-auth, stop and tell the user.
8. **Use the absolute path** `/path/to/colabctl/ctl`.
9. **Do not run broad `pkill` patterns** and do not delete the bridge socket or
   port 9333; the bridge handles reconnection itself.

## Failure handling

| Symptom | Action |
| --- | --- |
| `bridge dropped the call` | Retry once; then `ctl reconnect` |
| `Unknown tool: ...` | Server warming up; wait 10-20 s and retry |
| `watch` poll failed / reconnecting | Expected after a page reload; it retries |
| `JOB_MISSING` | VM reset; re-run `ctl bg` |
| `runtime did not settle on …` | The page and the VM disagree; re-run `ensure-gpu`, then `ctl reconnect` if it persists |
| `Colab refused the accelerator: …` | Account limit for that accelerator (TPU limits differ from GPU); use another, e.g. `ensure-gpu "T4 GPU"` |
| Repeated hangs | `ctl reconnect --timeout 240`, then a small `exec` |
| Connect dialog never completes | Google session issue; report to the user |

## Examples

GPU training with data in and model out:

```sh
/path/to/colabctl/ctl ensure-gpu "T4 GPU"
/path/to/colabctl/ctl upload ./data.csv /content/data.csv
/path/to/colabctl/ctl bg ./train.py --name train
/path/to/colabctl/ctl watch train
/path/to/colabctl/ctl download /content/model.pt ./model.pt
```

Quick CUDA check:

```sh
/path/to/colabctl/ctl shell "python -c 'import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))'"
```

Full operating manual: `/path/to/colabctl/AGENT_PROMPT.md`.
