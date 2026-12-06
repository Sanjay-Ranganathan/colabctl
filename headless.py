#!/usr/bin/env python3
"""Headless browser driver for Colab.

Runs a persistent, logged-in Brave Origin in headless mode with the Chrome
DevTools Protocol enabled, and accepts `open <url>` requests over a Unix
socket.  colab-mcp asks the OS to open a URL in a browser; BROWSER points at
`browser-open`, which forwards that URL here instead of popping a window.

Usage:
  headless.py daemon          # run the socket daemon (auto-starts the browser)
  headless.py open <url>      # ask the daemon to open a URL
  headless.py status
  headless.py stop
"""
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOCK = "/tmp/opencode/colab-browser.sock"
PIDFILE = HERE / "headless.pid"
LOGFILE = HERE / "headless.log"
PORT = 9333
PROFILE = HERE / "brave-headless"
BRAVE = "/opt/brave-origin-bin/brave"
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
)

# Only one open/navigate at a time: concurrent CDP clients would fight over the tab.
OPEN_LOCK = threading.Lock()


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def cdp_alive():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2) as r:
            return json.load(r)
    except Exception:
        return None


def allow_local_network():
    """Pre-grant the local network access permission for Colab.

    Headless Chrome cannot show the permission prompt, so the first loopback
    WebSocket attempt is auto-denied and that denial is written into the
    profile, which blocks every later attempt (``granted`` -> ``denied``).
    Seeding the allow decision before launch makes the renderer treat loopback
    requests from Colab as authorized from the start.
    """
    prefs = PROFILE / "Default" / "Preferences"
    try:
        data = json.loads(prefs.read_text()) if prefs.exists() else {}
    except (OSError, ValueError):
        return
    settings = data.setdefault("profile", {}).setdefault("content_settings", {})
    settings.setdefault("has_migrated_local_network_access", True)
    exceptions = settings.setdefault("exceptions", {})
    now = str(int(time.time() * 1e6) + 11644473600000000)
    for section in ("loopback_network", "local_network_access", "local_network"):
        entries = exceptions.setdefault(section, {})
        for origin in (
            "https://colab.research.google.com:443,*",
            "https://colab.google.com:443,*",
        ):
            entries[origin] = {"last_modified": now, "setting": 1}
    prefs.parent.mkdir(parents=True, exist_ok=True)
    prefs.write_text(json.dumps(data, separators=(",", ":")))


def launch_browser():
    allow_local_network()
    (PROFILE).mkdir(parents=True, exist_ok=True)
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            (PROFILE / name).unlink()
        except OSError:
            pass
    args = [
        BRAVE,
        "--headless=new",
        f"--remote-debugging-port={PORT}",
        "--remote-allow-origins=*",
        f"--user-data-dir={PROFILE}",
        "--password-store=gnome-libsecret",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--window-size=1400,1000",
        f"--user-agent={UA}",
        "about:blank",
    ]
    with open(LOGFILE, "ab") as f:
        subprocess.Popen(
            args,
            stdout=f,
            stderr=f,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    for _ in range(120):
        if cdp_alive():
            return True
        time.sleep(0.5)
    return False


def ensure_browser():
    if cdp_alive():
        return True
    return launch_browser()


def open_url(url):
    from cdp import CDP

    if not ensure_browser():
        raise RuntimeError("headless browser did not start")
    with OPEN_LOCK:
        c = CDP(PORT)
        try:
            # Start from a clean tab: a reused Colab page can keep stale MCP
            # state (and the "Refresh to update" banner) that swallows the
            # connect click.
            for t in c.send("Target.getTargets")["targetInfos"]:
                if t["type"] == "page" and t["url"].startswith(
                    "https://colab.research.google.com"
                ):
                    c.send("Target.closeTarget", {"targetId": t["targetId"]})
            tid, sid = c.target(url)
            accept_connect_dialog(c, sid)
            return {"targetId": tid, "url": url}
        finally:
            c.ws.close()


RUNNING_JS = """
(() => !!document.querySelector('.notebook-cell.running, .cell.running'))()
"""


def page_running():
    """Whether a Colab cell is executing right now.

    Raises when the page cannot be inspected within a few seconds: a wedged
    renderer (the state a reload during a running cell leaves behind) never
    answers, while a legitimately executing cell keeps the page responsive.
    """
    from cdp import CDP

    c = CDP(PORT, timeout=10)
    try:
        _tid, sid = c.target("https://colab.research.google.com", create=False)
        if sid is None:
            raise RuntimeError("no Colab page")
        return bool(c.evaluate(RUNNING_JS, sid))
    finally:
        try:
            c.ws.close()
        except Exception:
            pass


CONNECT_JS = """
(() => {
  // Colab moved the consent button from md-text-button to md-filled-button,
  // and its container is not a standard [role=dialog].  The toolbar's other
  // "Connect" control is a COLAB-TOOLBAR-BUTTON, so these tags are specific.
  const b = [...document.querySelectorAll('md-filled-button,md-text-button')]
    .find(x => (x.innerText || '').trim() === 'Connect');
  if (!b) return null;
  b.scrollIntoView({block: 'center'});
  const r = b.getBoundingClientRect();
  if (!r.width || !r.height) return null;
  return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
})()
"""


REFRESH_JS = """
(() => {
  const b = [...document.querySelectorAll('md-text-button')]
    .find(x => (x.innerText || '').trim() === 'Refresh to update');
  if (!b) return false;
  b.click();
  return true;
})()
"""


def accept_connect_dialog(c, sid, timeout=50):
    """Click Colab's 'Connect to a local Colab MCP server' consent dialog.

    The page must be clicked before colab-mcp's 60s connection wait expires,
    so poll quickly from the moment the tab exists instead of waiting for a
    fully loaded document.
    """
    deadline = time.time() + timeout
    started = time.time()
    refreshed = False
    last_report = 0.0
    while time.time() < deadline:
        try:
            # The consent dialog wins over the stale-version banner.
            pos = c.evaluate(CONNECT_JS, sid)
            if pos:
                # A trusted input click carries user activation, which the
                # local network permission request needs.
                c.mouse_click(pos[0], pos[1], sid)
                log(f"accepted Colab MCP connection dialog at {pos}")
                return True
            if (
                not refreshed
                and time.time() - started > 20
                and c.evaluate(REFRESH_JS, sid, user_gesture=True)
            ):
                refreshed = True
                log("clicked Refresh to update")
                time.sleep(2)
                continue
            if time.time() - last_report > 5:
                last_report = time.time()
                btns = c.evaluate(
                    "[...document.querySelectorAll('md-text-button')]"
                    ".map(b => (b.innerText || '').trim()).slice(0, 8)",
                    sid,
                )
                log(f"waiting for connect dialog: {btns}")
        except Exception:
            pass
        time.sleep(0.5)
    log("no connect dialog appeared")
    return False



def serve():
    PIDFILE.write_text(str(os.getpid()))
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    try:
        (HERE / "headless.lock").unlink()
    except OSError:
        pass
    if not ensure_browser():
        log("browser failed to start")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK)
    os.chmod(SOCK, 0o600)
    srv.listen(16)
    log(f"headless daemon listening on {SOCK}")
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle_conn, args=(conn,), daemon=True).start()


def handle_conn(conn):
    try:
        data = b""
        while not data.endswith(b"\n"):
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
        req = json.loads(data.decode() or "{}")
        op = req.get("op")
        if op == "open":
            log("open " + req["url"][:120])
            resp = {"ok": True, **open_url(req["url"])}
        elif op == "ping":
            resp = {"ok": True, "browser": bool(cdp_alive())}
        else:
            resp = {"ok": False, "error": f"unknown op {op}"}
    except Exception as e:
        resp = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    try:
        conn.sendall((json.dumps(resp) + "\n").encode())
    except OSError:
        pass
    conn.close()


def request(req, timeout=120):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(SOCK)
    s.sendall((json.dumps(req) + "\n").encode())
    data = b""
    while not data.endswith(b"\n"):
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    return json.loads(data.decode() or "{}")


def ensure_daemon():
    try:
        return request({"op": "ping"}, timeout=5)
    except (FileNotFoundError, ConnectionRefusedError, socket.timeout, OSError):
        pass
    # Only one process may launch the daemon; others wait for its socket.
    lock = HERE / "headless.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "daemon"],
            stdout=open(LOGFILE, "ab"),
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    except FileExistsError:
        pass
    for _ in range(240):
        try:
            return request({"op": "ping"}, timeout=2)
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("headless daemon did not start")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "daemon":
        serve()
    elif cmd == "open":
        ensure_daemon()
        print(json.dumps(request({"op": "open", "url": sys.argv[2]})))
    elif cmd == "status":
        print(json.dumps(ensure_daemon(), indent=2))
    elif cmd == "stop":
        try:
            pid = int(PIDFILE.read_text())
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
        subprocess.run(["pkill", "-f", f"user-data-dir={PROFILE}"], check=False)
        print("stopped")
    else:
        raise SystemExit(f"unknown command {cmd}")


if __name__ == "__main__":
    main()
