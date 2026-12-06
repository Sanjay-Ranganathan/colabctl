#!/usr/bin/env python3
"""Persistent bridge to a colab-mcp server, exposed over a Unix socket.

Keeps one colab-mcp process (and therefore one browser WebSocket session)
alive across shell invocations, so the agent can list tools and call them.
"""
import asyncio
import json
import os
import signal
import time
import traceback
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from headless import page_running
from paths import COLAB_SOCK as SOCK

HERE = Path(__file__).resolve().parent
CMD = str(HERE / ".venv" / "bin" / "python")
CMD_ARGS = [str(HERE / "run_colab_mcp.py")]


def log(msg: str) -> None:
    print(msg, flush=True)


def kill_children():
    """Reap the colab-mcp process left behind by a stopped server."""
    me = os.getpid()
    pids = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat") as f:
                parts = f.read().split()
            if len(parts) > 3 and int(parts[3]) == me:
                pids.append(int(entry))
        except (OSError, ValueError):
            continue
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    return pids


class Bridge:
    # A tool call that has not answered in this many seconds means the frontend
    # proxy is dead (e.g. the notebook tab was reloaded); restart the server.
    CALL_TIMEOUT = 300
    # Cheap notebook call used to prove the proxy is really alive.
    PROBE_TIMEOUT = 20
    # An in-flight call older than this with an idle notebook page has lost its
    # response (page reload); a legitimate long cell still shows as running.
    WEDGE_GRACE = 60

    def __init__(self):
        self.session = None
        self.tools = {}
        self.ready = asyncio.Event()
        self.call_lock = asyncio.Lock()
        self.conn_lock = asyncio.Lock()
        self.conn_task = None
        self.restart = asyncio.Event()
        self.failed_probes = 0
        self.call_started = None
        self.call_task = None
        self.generation = 0

    async def supervise(self):
        """Keep the colab-mcp server (and browser connection) alive."""
        while True:
            self.generation += 1
            try:
                await self._run_server()
            except asyncio.CancelledError:
                raise
            except Exception:
                log("server stopped:\n" + traceback.format_exc()[-1500:])
            if self.conn_task:
                self.conn_task.cancel()
                self.conn_task = None
            kill_children()
            self.session = None
            self.tools = {}
            self.ready.clear()
            # A call that was in flight when the server died can leave the old
            # lock held; give the next server a fresh one.  Fail that call now
            # instead of making its client wait for the full timeout: closing
            # the stdio transport does not always unblock call_tool.
            self.call_lock = asyncio.Lock()
            task = self.call_task
            self.call_task = None
            self.call_started = None
            if task is not None and not task.done():
                task.cancel()
            self.failed_probes = 0
            await asyncio.sleep(2)

    async def _run_server(self):
        env = dict(os.environ)
        # Send the URL colab-mcp wants to open to the headless browser daemon
        # instead of popping a visible browser window.
        env["BROWSER"] = str(HERE / "browser-open") + " %s"
        params = StdioServerParameters(command=CMD, args=CMD_ARGS, env=env, cwd=str(HERE))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                self.session = session
                await session.initialize()
                await self.refresh()
                log(f"server ready, tools={sorted(self.tools)}")
                self.ready.set()
                self.restart.clear()
                self.conn_task = asyncio.create_task(self.keep_connected())
                await self.restart.wait()
                log("restarting colab-mcp: frontend proxy is unresponsive")
                return

    async def wedge_detected(self, inflight):
        """True when an old in-flight call has clearly lost its response.

        The Colab proxy stays "connected" after a page reload, so the only
        reliable distinction between a dead call and a long-running cell is
        whether the page is still responsive/executing one.  Require two such
        checks (guarding against the gap between a call starting and its cell
        showing as running) and bail out if another call has started meanwhile.
        """
        if time.monotonic() - inflight <= self.WEDGE_GRACE:
            return False
        for _ in range(2):
            if self.call_started != inflight:
                return False
            try:
                running = await asyncio.wait_for(
                    asyncio.to_thread(page_running), 20
                )
            except Exception:
                # No answer at all: a reloaded page's renderer is wedged and
                # never responds, unlike a silently executing cell.
                running = None
            if running is True:
                # Busy: a real long cell; never restart it.
                return False
            await asyncio.sleep(5)
        return self.call_started == inflight

    async def keep_connected(self):
        """Open/reopen the Colab page until the frontend proxy is connected.

        `open_colab_browser_connection` returns True immediately when a
        connection already exists, even if that connection is dead, so a cheap
        notebook call is used as the real liveness probe.
        """
        while True:
            session = self.session
            ok = False
            # The frontend proxy handles one request at a time, so a health
            # check during a long cell would block (and a timeout would kill
            # the cell).  Only probe while idle; if a call has been in flight
            # for long with an idle page, it is a lost response and needs a
            # restart.
            inflight = self.call_started
            if inflight is not None:
                if await self.wedge_detected(inflight):
                    log("call wedged: notebook idle/unresponsive, restarting colab-mcp")
                    self.restart.set()
                    return
                await asyncio.sleep(10)
                continue
            try:
                async with self.conn_lock:
                    res = await asyncio.wait_for(
                        session.call_tool("open_colab_browser_connection", {}), 120
                    )
                ok = bool((getattr(res, "structuredContent", None) or {}).get("result"))
                if ok:
                    await self.refresh()
                    # A call that started while we were connecting owns the
                    # proxy now; probing would block behind it.
                    if self.call_started is None:
                        await asyncio.wait_for(
                            session.call_tool("get_cells", {}), self.PROBE_TIMEOUT
                        )
                    self.failed_probes = 0
                log(f"connection check: {ok}")
            except asyncio.TimeoutError:
                self.failed_probes += 1
                log(f"connection check timed out ({self.failed_probes})")
                if self.failed_probes >= 2:
                    self.restart.set()
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                log("connection check failed:\n" + traceback.format_exc()[-1200:])
            await asyncio.sleep(15 if ok else 5)

    async def await_connected(self, generation, timeout=180):
        """Wait until a restarted server has its notebook tools back."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (
                self.generation > generation
                and self.ready.is_set()
                and len(self.tools) > 1
            ):
                return True
            await asyncio.sleep(1)
        return False

    async def connect_now(self):
        session = self.session
        if session is None:
            return False
        async with self.conn_lock:
            res = await asyncio.wait_for(
                session.call_tool("open_colab_browser_connection", {}), 120
            )
        ok = bool((getattr(res, "structuredContent", None) or {}).get("result"))
        if ok:
            await self.refresh()
        return ok

    async def refresh(self):
        res = await self.session.list_tools()
        self.tools = {t.name: t for t in res.tools}
        return sorted(self.tools)

    @staticmethod
    def serialize(res):
        out = {"isError": bool(getattr(res, "isError", False)), "content": []}
        for c in res.content:
            t = getattr(c, "type", None)
            if t == "text":
                out["content"].append({"type": "text", "text": c.text})
            elif t == "image":
                out["content"].append(
                    {"type": "image", "mimeType": c.mimeType, "data_len": len(c.data)}
                )
            elif t == "resource":
                out["content"].append(
                    {"type": "resource", "uri": str(getattr(c.resource, "uri", ""))}
                )
            else:
                out["content"].append({"type": str(t), "repr": repr(c)[:500]})
        sc = getattr(res, "structuredContent", None)
        if sc is not None:
            out["structuredContent"] = sc
        return out

    async def handle(self, req):
        op = req.get("op", "ping")
        if op == "ping":
            return {"ok": True, "ready": self.ready.is_set(), "tools": sorted(self.tools)}
        if not self.ready.is_set():
            try:
                await asyncio.wait_for(self.ready.wait(), 180)
            except asyncio.TimeoutError:
                return {"ok": False, "error": "colab-mcp is not ready yet"}
        if op == "list":
            return {
                "ok": True,
                "tools": [
                    {
                        "name": t.name,
                        "description": t.description,
                        "inputSchema": getattr(t, "inputSchema", None)
                        or getattr(t, "input_schema", None),
                    }
                    for t in self.tools.values()
                ],
            }
        if op == "refresh":
            return {"ok": True, "tools": await self.refresh()}
        if op == "connect":
            ok = await self.connect_now()
            return {"ok": True, "connected": ok, "tools": sorted(self.tools)}
        if op == "reconnect":
            if self.call_started is not None:
                return {
                    "ok": False,
                    "error": "a tool call is in flight; wait for it or retry later",
                }
            budget = req.get("timeout") or 240
            deadline = time.monotonic() + budget
            last = "no attempt"
            for _ in range(3):
                generation = self.generation
                self.restart.set()
                if not await self.await_connected(generation, min(120, budget)):
                    last = "server did not come back with notebook tools"
                    continue
                try:
                    async with asyncio.timeout(max(15, deadline - time.monotonic())):
                        async with self.call_lock:
                            started = time.monotonic()
                            self.call_started = started
                            self.call_task = asyncio.current_task()
                            try:
                                res = await self.session.call_tool("get_cells", {})
                            finally:
                                if self.call_started == started:
                                    self.call_started = None
                                if self.call_task is asyncio.current_task():
                                    self.call_task = None
                    cells = (getattr(res, "structuredContent", None) or {}).get(
                        "cells"
                    )
                    return {
                        "ok": True,
                        "cells": len(cells or []),
                        "tools": sorted(self.tools),
                    }
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    last = f"{type(e).__name__}: {e}"
                if time.monotonic() >= deadline:
                    break
            return {"ok": False, "error": f"reconnect failed: {last}"}
        if op == "call":
            name = req["name"]
            args = req.get("args") or {}
            timeout = req.get("timeout") or self.CALL_TIMEOUT
            # A restarted server is up before its notebook tools are
            # registered; wait for the tool instead of failing with
            # "Unknown tool" while the page reconnects.
            if name != "open_colab_browser_connection" and name not in self.tools:
                deadline = time.monotonic() + min(120, timeout)
                while name not in self.tools and time.monotonic() < deadline:
                    await asyncio.sleep(0.5)
            try:
                async with asyncio.timeout(timeout):
                    async with self.call_lock:
                        started = time.monotonic()
                        self.call_started = started
                        self.call_task = asyncio.current_task()
                        try:
                            res = await self.session.call_tool(name, args)
                        finally:
                            if self.call_started == started:
                                self.call_started = None
                            if self.call_task is asyncio.current_task():
                                self.call_task = None
            except TimeoutError:
                self.restart.set()
                return {
                    "ok": False,
                    "error": f"{name} timed out after {timeout}s; "
                    "restarting colab-mcp, retry the call",
                }
            return {"ok": True, "result": self.serialize(res)}
        return {"ok": False, "error": f"unknown op {op}"}


async def client_handler(bridge, reader, writer):
    try:
        line = await reader.readline()
        if not line:
            return
        try:
            req = json.loads(line)
        except Exception as e:
            resp = {
                "ok": False,
                "error": f"{type(e).__name__}: {e}",
                "trace": traceback.format_exc()[-2000:],
            }
        else:
            call = asyncio.create_task(bridge.handle(req))
            # One request per connection: anything the client sends next (or
            # a clean EOF) means it is gone.  Cancel the tool call so a killed
            # CLI does not leave the proxy/lock busy for the full timeout.
            watch = asyncio.create_task(reader.read(1))
            done, pending = await asyncio.wait(
                {call, watch}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if call not in done:
                try:
                    await call
                except BaseException:
                    pass
                return
            try:
                resp = call.result()
            except Exception as e:
                resp = {
                    "ok": False,
                    "error": f"{type(e).__name__}: {e}",
                    "trace": traceback.format_exc()[-2000:],
                }
        writer.write((json.dumps(resp) + "\n").encode())
        await writer.drain()
    except Exception:
        log("client handler error:\n" + traceback.format_exc()[-2000:])
    finally:
        writer.close()


async def main():
    (HERE / "bridge.pid").write_text(str(os.getpid()))
    bridge = Bridge()
    asyncio.create_task(bridge.supervise())
    try:
        await asyncio.wait_for(bridge.ready.wait(), 150)
    except asyncio.TimeoutError:
        log("colab-mcp not ready yet; will keep trying in the background")
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    srv = await asyncio.start_unix_server(
        lambda r, w: client_handler(bridge, r, w),
        path=SOCK,
        limit=256 * 1024 * 1024,
    )
    os.chmod(SOCK, 0o600)
    log(f"bridge listening on {SOCK}")
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
