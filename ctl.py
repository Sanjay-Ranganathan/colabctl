#!/usr/bin/env python3
"""Full control surface for the connected Colab session.

Talks to bridge.py over the local colabctl Unix socket
(``$COLABCTL_RUNTIME_DIR/colab.sock``, default ``<tmp>/colabctl``).

Examples:
  ctl.py status
  ctl.py cells
  ctl.py info
  ctl.py exec - <<'PY' ... PY
  ctl.py shell "pip install -q pandas"
  ctl.py upload ./data.csv /content/data.csv
  ctl.py download /content/out.csv ./out.csv
  ctl.py load-ipynb ./notebook.ipynb
  ctl.py save-ipynb ./notebook.ipynb
  ctl.py runtime "T4 GPU"
"""
import argparse
import asyncio
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from paths import COLAB_SOCK as SOCK

HERE = Path(__file__).resolve().parent
LOG = HERE / "bridge.log"
JOBS_ROOT = "/content/.colab_jobs"


def _socket_ready():
    import socket

    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1)
    try:
        s.connect(SOCK)
        return True
    except OSError:
        return False
    finally:
        s.close()


def ensure_bridge(timeout=180):
    """Start the bridge if it is not already listening, and wait until ready."""
    if _socket_ready():
        return
    subprocess.Popen(
        [str(HERE / ".venv" / "bin" / "python"), str(HERE / "bridge.py")],
        stdout=open(LOG, "ab"),
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _socket_ready():
            return
        time.sleep(0.5)
    raise RuntimeError("bridge did not start; see " + str(LOG))


async def rpc(req, timeout=600):
    if not os.path.exists(SOCK):
        ensure_bridge()
    try:
        reader, writer = await asyncio.open_unix_connection(
            SOCK, limit=256 * 1024 * 1024
        )
    except (FileNotFoundError, ConnectionRefusedError):
        try:
            os.unlink(SOCK)
        except OSError:
            pass
        ensure_bridge()
        reader, writer = await asyncio.open_unix_connection(
            SOCK, limit=256 * 1024 * 1024
        )
    writer.write(json.dumps(req).encode() + b"\n")
    await writer.drain()
    try:
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
    finally:
        writer.close()
    if not line:
        raise RuntimeError(
            "bridge dropped the call (colab-mcp restarted to recover); retry it"
        )
    return json.loads(line)


async def call(name, args=None, timeout=600):
    resp = await rpc(
        {"op": "call", "name": name, "args": args or {}, "timeout": timeout}, timeout
    )
    if not resp.get("ok"):
        raise RuntimeError(resp.get("error") or resp)
    res = resp["result"]
    if res.get("isError"):
        raise RuntimeError(json.dumps(res)[:4000])
    return res


def sc(res):
    return res.get("structuredContent") or {}


def parse_outputs(outputs):
    stdout, stderr, errors = [], [], []
    for o in outputs or []:
        t = o.get("output_type")
        if t == "stream":
            txt = o.get("text") or []
            if isinstance(txt, str):
                txt = [txt]
            (stderr if o.get("name") == "stderr" else stdout).append("".join(txt))
        elif t == "error":
            errors.append(f"{o.get('ename')}: {o.get('evalue')}")
        elif t in ("execute_result", "display_data"):
            data = o.get("data") or {}
            if "text/plain" in data:
                v = data["text/plain"]
                stdout.append("".join(v) if isinstance(v, list) else str(v))
    return "".join(stdout), "".join(stderr), errors


async def get_cells():
    return sc(await call("get_cells", {})).get("cells", [])


async def add_cell(kind, content, index=None):
    cells = await get_cells()
    if index is None:
        index = len(cells)
    if kind == "code":
        res = await call(
            "add_code_cell",
            {"cellIndex": index, "code": content, "language": "python"},
        )
    else:
        res = await call("add_text_cell", {"cellIndex": index, "content": content})
    data = sc(res)
    cid = data.get("cellId") or data.get("id") or data.get("cell_id")
    if not cid:
        cid = (await get_cells())[index]["id"]
    return cid


async def run_cell(cell_id, timeout=3600):
    res = await call("run_code_cell", {"cellId": cell_id}, timeout=timeout)
    return sc(res).get("outputs", [])


async def exec_code(code, keep=False, index=None, timeout=3600):
    cid = await add_cell("code", code, index=index)
    try:
        outputs = await run_cell(cid, timeout=timeout)
    finally:
        if not keep:
            try:
                await call("delete_cell", {"cellId": cid}, timeout=30)
            except Exception:
                # Do not mask a failed run: after a wedged call the server is
                # restarting and the cell can be removed on the next call.
                pass
    return outputs, cid


def read_text(path):
    if path == "-":
        return sys.stdin.read()
    return Path(path).read_text()


async def cmd_status(_):
    print(json.dumps(await rpc({"op": "refresh"}), indent=2))


async def cmd_connect(a):
    resp = await rpc({"op": "connect"}, timeout=a.timeout)
    print(json.dumps(resp, indent=2))


async def cmd_reconnect(a):
    resp = await rpc(
        {"op": "reconnect", "timeout": a.timeout}, timeout=a.timeout + 60
    )
    print(json.dumps(resp, indent=2))


RUNTIME_PROBE = """
import json, shutil, subprocess
info = {}
info["nvidia_smi"] = subprocess.run(
    ["bash", "-lc", "nvidia-smi -L 2>/dev/null || true"],
    capture_output=True, text=True,
).stdout.strip()
try:
    import torch
    info["torch"] = torch.__version__
    info["cuda"] = bool(torch.cuda.is_available())
    if info["cuda"]:
        info["gpu_name"] = torch.cuda.get_device_name(0)
        info["device"] = info["gpu_name"]
except Exception as e:
    info["torch_error"] = type(e).__name__ + ": " + str(e)
print(json.dumps(info))
"""


async def cmd_runtime(a):
    from runtime import set_accelerator

    # Make sure a notebook page (and a live proxy) exists first.
    await rpc({"op": "refresh"}, timeout=120)
    result = await asyncio.to_thread(set_accelerator, a.accelerator)
    print(json.dumps(result, indent=2))
    await asyncio.sleep(min(a.wait, 5))
    wanted = a.accelerator.strip()
    lower = wanted.lower()
    want_cpu = lower.startswith("cpu")
    want_tpu = "tpu" in lower
    token = wanted.split()[0].lower()
    last = None
    info = None
    matched = False
    for _ in range(15):
        try:
            outputs, _ = await exec_code(RUNTIME_PROBE, timeout=180)
            out, err, _errors = parse_outputs(outputs)
            line = (out.strip().splitlines() or [""])[-1]
            info = json.loads(line) if line else None
            if info:
                have = (info.get("gpu_name") or "").lower()
                if want_cpu:
                    matched = not info.get("cuda")
                elif want_tpu:
                    # TPU VMs have no CUDA device, and there is no portable
                    # TPU probe; a connected runtime on the selected TPU type
                    # is the strongest cheap confirmation.
                    matched = bool(result.get("connected")) and not info.get("cuda")
                else:
                    matched = bool(info.get("cuda")) and token in have
                if matched:
                    break
                last = RuntimeError(
                    f"still on {info.get('gpu_name') or 'CPU'} after the change"
                )
            else:
                last = RuntimeError(err.strip() or "probe produced no output")
        except Exception as e:
            last = e
        await asyncio.sleep(12)
    print(json.dumps(info, indent=2) if info else json.dumps({"error": str(last)}))
    if not matched:
        raise RuntimeError(
            f"runtime did not settle on {wanted} after the change ({last}).\n"
            "The accelerator is set on the page, but a cell run still reports "
            "the old hardware; check the Colab Runtime menu and retry."
        )
    if want_tpu:
        print("[runtime] TPU runtime connected (no CUDA probe to confirm the chip).")


async def cmd_tools(_):
    print(json.dumps(await rpc({"op": "refresh"}), indent=2))


async def cmd_cells(_):
    print(json.dumps(await get_cells(), indent=2))


async def cmd_add_code(a):
    cid = await add_cell("code", read_text(a.file), index=a.index)
    print(cid)


async def cmd_add_text(a):
    cid = await add_cell("text", read_text(a.file), index=a.index)
    print(cid)


async def cmd_update(a):
    await call("update_cell", {"cellId": a.cell_id, "content": read_text(a.file)})
    print("updated", a.cell_id)


async def cmd_delete(a):
    await call("delete_cell", {"cellId": a.cell_id})
    print("deleted", a.cell_id)


async def cmd_move(a):
    await call("move_cell", {"cellId": a.cell_id, "cellIndex": a.index})
    print("moved", a.cell_id, "->", a.index)


async def cmd_run(a):
    outputs = await run_cell(a.cell_id, timeout=a.timeout)
    out, err, errors = parse_outputs(outputs)
    sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    for e in errors:
        sys.stderr.write(e + "\n")
    if errors:
        sys.exit(1)


async def cmd_exec(a):
    outputs, _ = await exec_code(
        read_text(a.file), keep=a.keep, index=a.index, timeout=a.timeout
    )
    out, err, errors = parse_outputs(outputs)
    sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    for e in errors:
        sys.stderr.write(e + "\n")
    if errors:
        sys.exit(1)


async def cmd_shell(a):
    cmd = " ".join(a.command) if a.command else sys.stdin.read()
    code = (
        "import subprocess, sys\n"
        f"r = subprocess.run({cmd!r}, shell=True, capture_output=True, text=True)\n"
        "sys.stdout.write(r.stdout)\n"
        "sys.stderr.write(r.stderr)\n"
        "print('EXIT_CODE', r.returncode)\n"
    )
    outputs, _ = await exec_code(code, timeout=a.timeout)
    out, err, errors = parse_outputs(outputs)
    sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    for e in errors:
        sys.stderr.write(e + "\n")
    if errors:
        sys.exit(1)


async def cmd_upload(a):
    data = Path(a.local).read_bytes()
    remote = a.remote
    chunk = a.chunk
    total = len(data)
    if total == 0:
        await exec_code(
            f"import pathlib\np=pathlib.Path({remote!r})\np.parent.mkdir(parents=True,exist_ok=True)\np.write_bytes(b'')\nprint('ok',p)\n"
        )
        print(f"uploaded 0 bytes -> {remote}")
        return
    for i in range(0, total, chunk):
        part = data[i : i + chunk]
        b64 = base64.b64encode(part).decode()
        mode = "wb" if i == 0 else "ab"
        code = (
            "import base64, pathlib\n"
            f"p = pathlib.Path({remote!r})\n"
            "p.parent.mkdir(parents=True, exist_ok=True)\n"
            f"p.open({mode!r}).write(base64.b64decode({b64!r}))\n"
        )
        outputs, _ = await exec_code(code)
        _, _, errors = parse_outputs(outputs)
        if errors:
            raise RuntimeError("upload chunk failed: " + "; ".join(errors))
        print(f"uploaded {min(i+chunk,total)}/{total} bytes", file=sys.stderr)
    print(f"uploaded {total} bytes -> {remote}")


async def cmd_download(a):
    remote = a.remote
    chunk = a.chunk
    out = bytearray()
    offset = 0
    while True:
        code = (
            "import base64, pathlib\n"
            f"p = pathlib.Path({remote!r})\n"
            f"data = p.read_bytes()[{offset}:{offset+chunk}]\n"
            "print(base64.b64encode(data).decode())\n"
            f"print('__SIZE__', p.stat().st_size)\n"
        )
        outputs, _ = await exec_code(code)
        stdout, _, errors = parse_outputs(outputs)
        if errors:
            raise RuntimeError("download failed: " + "; ".join(errors))
        lines = stdout.splitlines()
        size = None
        b64 = ""
        for ln in lines:
            if ln.startswith("__SIZE__"):
                size = int(ln.split()[1])
            else:
                b64 += ln
        part = base64.b64decode(b64) if b64 else b""
        out.extend(part)
        offset += len(part)
        if size is None or offset >= size or not part:
            break
        print(f"downloaded {offset}/{size} bytes", file=sys.stderr)
    Path(a.local).write_bytes(bytes(out))
    print(f"downloaded {len(out)} bytes -> {a.local}")


INFO_CODE = r'''
import json, os, platform, shutil, subprocess
info = {
    "python": platform.python_version(),
    "cwd": os.getcwd(),
    "cpu_count": os.cpu_count(),
    "disk": shutil.disk_usage("/content")._asdict(),
}
try:
    info["gpu"] = subprocess.run(["nvidia-smi","-L"], capture_output=True, text=True).stdout.strip() or None
except Exception:
    info["gpu"] = None
try:
    import torch
    info["torch"] = torch.__version__
    info["cuda"] = torch.cuda.is_available()
    if torch.cuda.is_available():
        info["gpu_name"] = torch.cuda.get_device_name(0)
except Exception:
    pass
print(json.dumps(info, default=str))
'''


async def read_info():
    """Return a dict describing the live VM (python, disk, gpu, torch)."""
    outputs, _ = await exec_code(INFO_CODE, timeout=180)
    out, err, errors = parse_outputs(outputs)
    if errors:
        raise RuntimeError("; ".join(errors))
    return json.loads(out.strip().splitlines()[-1])


async def cmd_info(_):
    print(json.dumps(await read_info(), indent=2, default=str))


async def cmd_ensure_gpu(a):
    """Leave the VM on a GPU, switching accelerators only when needed."""
    wanted = (a.accelerator or "T4 GPU").strip()
    if wanted.lower().startswith("cpu"):
        print(json.dumps(await read_info(), indent=2, default=str))
        return
    try:
        info = await read_info()
        token = wanted.split()[0].lower()
        if info.get("cuda") and token in (info.get("gpu_name") or "").lower():
            print(json.dumps(info, indent=2, default=str))
            return
        current = info.get("gpu_name") or "CPU"
    except Exception as e:
        # The page cannot run cells (e.g. a refused accelerator is selected);
        # switch anyway rather than failing before an attempt.
        current = f"unavailable ({type(e).__name__})"
    print(f"[ensure-gpu] {current} -> {wanted}", file=sys.stderr)
    await cmd_runtime(argparse.Namespace(accelerator=wanted, wait=a.wait))


async def cmd_load_ipynb(a):
    nb = json.loads(Path(a.file).read_text())
    for c in await get_cells():
        await call("delete_cell", {"cellId": c["id"]})
    idx = 0
    for cell in nb.get("cells", []):
        src = cell.get("source", "")
        if isinstance(src, list):
            src = "".join(src)
        kind = cell.get("cell_type", "code")
        if kind == "code":
            await call(
                "add_code_cell",
                {"cellIndex": idx, "code": src, "language": "python"},
            )
        else:
            await call("add_text_cell", {"cellIndex": idx, "content": src})
        idx += 1
    print(f"loaded {idx} cells from {a.file}")


async def cmd_save_ipynb(a):
    cells = await get_cells()
    nb = {
        "cells": [],
        "metadata": {"colab": {"provenance": []}},
        "nbformat": 4,
        "nbformat_minor": 0,
    }
    for c in cells:
        src = c.get("source", [])
        if isinstance(src, str):
            src = [src]
        if c.get("cell_type") == "code":
            nb["cells"].append(
                {
                    "cell_type": "code",
                    "metadata": {},
                    "source": src,
                    "execution_count": None,
                    "outputs": [],
                }
            )
        else:
            nb["cells"].append(
                {"cell_type": "markdown", "metadata": {}, "source": src}
            )
    Path(a.file).write_text(json.dumps(nb, indent=1))
    print(f"saved {len(nb['cells'])} cells -> {a.file}")


# --- Background jobs -------------------------------------------------------
# A single run_code_cell call cannot survive a multi-hour GPU job: the CLI
# call has a timeout and a page reload loses the response.  These commands
# launch a script detached inside the VM and poll it from the host, so a job
# keeps running and can be watched across reconnects.

def _job_dir(name):
    return f"{JOBS_ROOT}/{name}"


def _poll_code(jobdir, so, se, max_bytes=64000):
    return f'''
import json, pathlib
d = pathlib.Path({jobdir!r})
def take(name, off):
    try:
        with (d / name).open("rb") as f:
            f.seek(off)
            part = f.read({max_bytes})
    except OSError:
        return "", off
    return part.decode("utf-8", "replace"), off + len(part)
out, so = take("stdout.log", {so})
err, se = take("stderr.log", {se})
code = None
try:
    code = int((d / "exit").read_text().strip())
except (OSError, ValueError):
    pass
print(json.dumps({{"out": out, "err": err, "so": so, "se": se,
                  "exit": code, "exists": d.exists()}}))
'''


def _tail_code(jobdir, n):
    return f'''
import json, pathlib
d = pathlib.Path({jobdir!r})
def tail(name):
    try:
        with (d / name).open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - {n}))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""
code = None
try:
    code = int((d / "exit").read_text().strip())
except (OSError, ValueError):
    pass
print(json.dumps({{"out": tail("stdout.log"), "err": tail("stderr.log"),
                  "exit": code, "exists": d.exists()}}))
'''


async def _probe(code, timeout=120):
    outputs, _ = await exec_code(code, timeout=timeout)
    out, err, errors = parse_outputs(outputs)
    if errors:
        raise RuntimeError("; ".join(errors))
    line = (out.strip().splitlines() or [""])[-1]
    if not line:
        raise RuntimeError("probe produced no output")
    return json.loads(line)


async def cmd_bg(a):
    """Upload a script and launch it detached in the VM; print the job name."""
    content = read_text(a.file)
    name = a.name or "job-" + time.strftime("%Y%m%d-%H%M%S")
    jobdir = _job_dir(name)
    script_name = "job.sh" if a.shell else "job.py"
    b64 = base64.b64encode(content.encode()).decode()
    code = f'''
import base64, json, pathlib, subprocess, sys, shlex
d = pathlib.Path({jobdir!r})
d.mkdir(parents=True, exist_ok=True)
(d / {script_name!r}).write_bytes(base64.b64decode({b64!r}))
for stale in ("stdout.log", "stderr.log", "exit", "pid"):
    try:
        (d / stale).unlink()
    except OSError:
        pass
cmd = ["bash", str(d / {script_name!r})] if {bool(a.shell)!r} else \
      [sys.executable, "-u", str(d / {script_name!r})]
lines = [
    "#!/bin/bash",
    "cd /content",
    " ".join(shlex.quote(x) for x in cmd)
    + " > " + shlex.quote(str(d / "stdout.log"))
    + " 2> " + shlex.quote(str(d / "stderr.log")),
    "echo $? > " + shlex.quote(str(d / "exit")),
]
(d / "run.sh").write_text("\\n".join(lines) + "\\n")
p = subprocess.Popen(
    ["bash", str(d / "run.sh")],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL, start_new_session=True,
)
(d / "pid").write_text(str(p.pid))
print(json.dumps({{"job": {name!r}, "pid": p.pid, "dir": str(d)}}))
'''
    print(json.dumps(await _probe(code), indent=2))


async def cmd_jobs(_):
    code = f'''
import json, os, pathlib
root = pathlib.Path({JOBS_ROOT!r})
jobs = []
if root.exists():
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        code = None
        try:
            code = int((d / "exit").read_text().strip())
        except (OSError, ValueError):
            pass
        pid = None
        try:
            pid = int((d / "pid").read_text().strip())
        except (OSError, ValueError):
            pass
        running = False
        if pid and code is None:
            try:
                os.kill(pid, 0)
                running = True
            except OSError:
                pass
        jobs.append({{"name": d.name, "exit": code, "running": running, "pid": pid}})
print(json.dumps(jobs))
'''
    print(json.dumps(await _probe(code), indent=2))


async def _watch(name, poll, timeout, tail_bytes=64000):
    jobdir = _job_dir(name)
    so = se = 0
    start = time.time()
    while True:
        try:
            st = await _probe(_poll_code(jobdir, so, se, tail_bytes))
        except Exception as e:
            print(
                f"[watch] poll failed: {str(e)[:200]}; reconnecting",
                file=sys.stderr,
                flush=True,
            )
            try:
                await rpc({"op": "reconnect", "timeout": 300}, timeout=360)
            except Exception as e2:
                print(f"[watch] reconnect failed: {str(e2)[:200]}", file=sys.stderr,
                      flush=True)
            await asyncio.sleep(poll)
            continue
        if st["out"]:
            sys.stdout.write(st["out"])
            sys.stdout.flush()
        if st["err"]:
            sys.stderr.write(st["err"])
            sys.stderr.flush()
        so, se = st["so"], st["se"]
        if st["exit"] is not None:
            print(f"\nJOB_EXIT {st['exit']}")
            return
        if not st["exists"]:
            print(f"\nJOB_MISSING {name}", file=sys.stderr)
            return
        if timeout and (time.time() - start) >= timeout:
            print(f"\nWATCH_TIMEOUT after {timeout:g}s; job {name} still running")
            return
        await asyncio.sleep(poll)


async def cmd_watch(a):
    await _watch(a.name, a.poll, a.timeout)


async def cmd_logs(a):
    st = await _probe(_tail_code(_job_dir(a.name), a.bytes))
    if not st["exists"]:
        raise RuntimeError(f"no such job: {a.name}")
    if st["out"]:
        sys.stdout.write(st["out"])
    if st["err"]:
        sys.stderr.write(st["err"])
    print("JOB_EXIT " + str(st["exit"]) if st["exit"] is not None else "JOB_RUNNING")


async def cmd_stop(a):
    code = f'''
import json, os, pathlib, signal
d = pathlib.Path({_job_dir(a.name)!r})
pid = None
try:
    pid = int((d / "pid").read_text().strip())
except (OSError, ValueError):
    pass
killed = False
if pid:
    for fn in (lambda: os.killpg(os.getpgid(pid), signal.SIGTERM),
               lambda: os.kill(pid, signal.SIGTERM)):
        try:
            fn()
            killed = True
            break
        except OSError:
            pass
if not (d / "exit").exists():
    (d / "exit").write_text("143")
print(json.dumps({{"job": {a.name!r}, "pid": pid, "killed": killed}}))
'''
    print(json.dumps(await _probe(code), indent=2))


def build_parser():
    p = argparse.ArgumentParser(description="Control a connected Colab session")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("connect")
    s.add_argument("--timeout", type=float, default=120)
    s.set_defaults(fn=cmd_connect)

    s = sub.add_parser("reconnect")
    s.add_argument("--timeout", type=float, default=240)
    s.set_defaults(fn=cmd_reconnect)

    s = sub.add_parser("runtime")
    s.add_argument("accelerator", nargs="?", default="T4 GPU")
    s.add_argument("--wait", type=float, default=20)
    s.set_defaults(fn=cmd_runtime)

    s = sub.add_parser("tools")
    s.set_defaults(fn=cmd_tools)

    s = sub.add_parser("cells")
    s.set_defaults(fn=cmd_cells)

    s = sub.add_parser("info")
    s.set_defaults(fn=cmd_info)

    s = sub.add_parser("ensure-gpu")
    s.add_argument("accelerator", nargs="?", default="T4 GPU")
    s.add_argument("--wait", type=float, default=30)
    s.set_defaults(fn=cmd_ensure_gpu)

    s = sub.add_parser("add-code")
    s.add_argument("file")
    s.add_argument("--index", type=int)
    s.set_defaults(fn=cmd_add_code)

    s = sub.add_parser("add-text")
    s.add_argument("file")
    s.add_argument("--index", type=int)
    s.set_defaults(fn=cmd_add_text)

    s = sub.add_parser("update")
    s.add_argument("cell_id")
    s.add_argument("file")
    s.set_defaults(fn=cmd_update)

    s = sub.add_parser("delete")
    s.add_argument("cell_id")
    s.set_defaults(fn=cmd_delete)

    s = sub.add_parser("move")
    s.add_argument("cell_id")
    s.add_argument("index", type=int)
    s.set_defaults(fn=cmd_move)

    s = sub.add_parser("run")
    s.add_argument("cell_id")
    s.add_argument("--timeout", type=float, default=3600)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("exec")
    s.add_argument("file")
    s.add_argument("--keep", action="store_true")
    s.add_argument("--index", type=int)
    s.add_argument("--timeout", type=float, default=3600)
    s.set_defaults(fn=cmd_exec)

    s = sub.add_parser("shell")
    s.add_argument("command", nargs="*")
    s.add_argument("--timeout", type=float, default=3600)
    s.set_defaults(fn=cmd_shell)

    s = sub.add_parser("upload")
    s.add_argument("local")
    s.add_argument("remote")
    s.add_argument("--chunk", type=int, default=1_000_000)
    s.set_defaults(fn=cmd_upload)

    s = sub.add_parser("download")
    s.add_argument("remote")
    s.add_argument("local")
    s.add_argument("--chunk", type=int, default=1_000_000)
    s.set_defaults(fn=cmd_download)

    s = sub.add_parser("load-ipynb")
    s.add_argument("file")
    s.set_defaults(fn=cmd_load_ipynb)

    s = sub.add_parser("save-ipynb")
    s.add_argument("file")
    s.set_defaults(fn=cmd_save_ipynb)

    s = sub.add_parser("bg")
    s.add_argument("file")
    s.add_argument("--name")
    s.add_argument("--shell", action="store_true")
    s.set_defaults(fn=cmd_bg)

    s = sub.add_parser("jobs")
    s.set_defaults(fn=cmd_jobs)

    s = sub.add_parser("watch")
    s.add_argument("name")
    s.add_argument("--poll", type=float, default=5)
    s.add_argument("--timeout", type=float, default=0,
                   help="stop watching after this many seconds; 0 = until done")
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("logs")
    s.add_argument("name")
    s.add_argument("--bytes", type=int, default=20000)
    s.set_defaults(fn=cmd_logs)

    s = sub.add_parser("stop")
    s.add_argument("name")
    s.set_defaults(fn=cmd_stop)

    return p


def main():
    args = build_parser().parse_args()
    try:
        asyncio.run(args.fn(args))
    except KeyboardInterrupt:
        raise SystemExit(130)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
