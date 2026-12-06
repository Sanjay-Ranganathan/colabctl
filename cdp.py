#!/usr/bin/env python3
"""Minimal Chrome DevTools Protocol client for the headless Colab browser.

Talks to the browser-level WebSocket, creates/attaches tabs, evaluates JS.
"""
import json
import itertools
import time
import urllib.request

import websocket  # websocket-client


class CDP:
    def __init__(self, port=9333, timeout=60):
        self.port = port
        info = json.load(
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/json/version", timeout=timeout
            )
        )
        self.ws = websocket.create_connection(
            info["webSocketDebuggerUrl"], max_size=None, timeout=timeout
        )
        self._id = itertools.count(1)
        self.events = []

    def send(self, method, params=None, session_id=None):
        msg = {"id": next(self._id), "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        self.ws.send(json.dumps(msg))
        while True:
            data = json.loads(self.ws.recv())
            if data.get("id") == msg["id"]:
                if "error" in data:
                    raise RuntimeError(f"{method}: {data['error']}")
                return data.get("result", {})
            if "method" in data:
                self.events.append(data)
                if len(self.events) > 2000:
                    del self.events[:1000]

    def target(self, url=None, create=True):
        """Find an existing page target or create one. Returns (targetId, sessionId)."""
        targets = self.send("Target.getTargets")["targetInfos"]
        pages = [t for t in targets if t["type"] == "page"]
        if url:
            for t in pages:
                if t["url"].startswith(url):
                    sid = self.send("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True})["sessionId"]
                    return t["targetId"], sid
        if not create:
            return None, None
        tid = self.send("Target.createTarget", {"url": url or "about:blank"})["targetId"]
        sid = self.send("Target.attachToTarget", {"targetId": tid, "flatten": True})["sessionId"]
        return tid, sid

    def evaluate(
        self, expr, session_id, await_promise=True, timeout=60, user_gesture=False
    ):
        params = {
            "expression": expr,
            "awaitPromise": await_promise,
            "returnByValue": True,
            "timeout": timeout * 1000,
        }
        if user_gesture:
            # Synthetic clicks from Runtime.evaluate otherwise carry no user
            # activation, and Chrome refuses local network access requests
            # that need a permission prompt without it.
            params["userGesture"] = True
        r = self.send("Runtime.evaluate", params, session_id=session_id)
        if "exceptionDetails" in r:
            raise RuntimeError(json.dumps(r["exceptionDetails"])[:800])
        return r.get("result", {}).get("value")

    def mouse_click(self, x, y, session_id):
        """Dispatch a trusted left click at page coordinates."""
        base = {"x": x, "y": y, "button": "left", "clickCount": 1}
        self.send(
            "Input.dispatchMouseEvent",
            dict(base, type="mouseMoved", buttons=0),
            session_id=session_id,
        )
        self.send(
            "Input.dispatchMouseEvent",
            dict(base, type="mousePressed", buttons=1),
            session_id=session_id,
        )
        self.send(
            "Input.dispatchMouseEvent",
            dict(base, type="mouseReleased", buttons=0),
            session_id=session_id,
        )

    def navigate(self, url, session_id):
        self.send("Page.enable", {}, session_id=session_id)
        self.send("Page.navigate", {"url": url}, session_id=session_id)

    def wait_ready(self, session_id, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            try:
                state = self.evaluate("document.readyState", session_id)
                if state in ("interactive", "complete"):
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False


if __name__ == "__main__":
    c = CDP()
    print(json.dumps(c.send("Target.getTargets"), indent=1)[:1000])
