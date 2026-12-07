#!/usr/bin/env python3
"""Change the Colab runtime type (hardware accelerator) through the UI.

colab-mcp has no tool for this, so the notebook frontend is driven over CDP
like a user would: Runtime menu -> Change runtime type -> pick a radio ->
Save -> confirm the warning.  Only trusted input events are used; Colab's
Closure menu ignores synthetic DOM clicks.
"""
import json
import time

from cdp import CDP

NOTEBOOK = "https://colab.research.google.com/notebooks"
DIALOG = "md-dialog.change-runtime-type, mwc-dialog.change-runtime-type"
WARNING = "md-dialog.dismiss-runtime-warning, mwc-dialog.dismiss-runtime-warning"
ACCELERATORS = (
    "CPU",
    "T4 GPU",
    "H100 GPU",
    "G4 GPU",
    "A100 GPU",
    "L4 GPU",
    "v5e-1 TPU",
    "v6e-1 TPU",
)


def _key(c, sid, key, code, vk):
    for kind in ("keyDown", "keyUp"):
        c.send(
            "Input.dispatchKeyEvent",
            {
                "type": kind,
                "key": key,
                "code": code,
                "windowsVirtualKeyCode": vk,
                "nativeVirtualKeyCode": vk,
            },
            session_id=sid,
        )


def _center(c, sid, selector):
    js = """(() => {
      const e = document.querySelector(%s);
      if (!e) return null;
      const r = e.getBoundingClientRect();
      if (!r.width || !r.height) return null;
      return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
    })()""" % json.dumps(selector)
    return c.evaluate(js, sid)


def _visible(c, sid, selector):
    js = "(() => { const e = document.querySelector(%s); return !!(e && e.open); })()" % (
        json.dumps(selector)
    )
    return bool(c.evaluate(js, sid))


def _reset_menus(c, sid):
    """Clear any wedged goog.ui menu / open dialog state."""
    _key(c, sid, "Escape", "Escape", 27)
    c.mouse_click(600, 600, sid)
    time.sleep(0.6)


def _open_dialog(c, sid, timeout=10):
    # A previous attempt may have opened it already; don't fight an open dialog.
    if _visible(c, sid, DIALOG):
        return
    for _ in range(3):
        _reset_menus(c, sid)
        button = _center(c, sid, "#runtime-menu-button")
        if not button:
            time.sleep(1)
            continue
        c.mouse_click(button[0], button[1], sid)
        time.sleep(1.2)
        item = c.evaluate(
            """(() => {
              const it = [...document.querySelectorAll('#runtime-menu .goog-menuitem')]
                .find(i => (i.innerText || '').trim() === 'Change runtime type');
              if (!it) return null;
              const r = it.getBoundingClientRect();
              if (!r.width || !r.height) return null;
              return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
            })()""",
            sid,
        )
        if not item:
            continue
        c.mouse_click(item[0], item[1], sid)
        end = time.time() + timeout
        while time.time() < end:
            if _visible(c, sid, DIALOG):
                return
            time.sleep(0.25)
    raise RuntimeError("could not open the 'Change runtime type' dialog")


def _select(c, sid, label):
    js = """(() => {
      const sel = document.querySelector('colab-runtime-attributes-selector');
      const root = sel && sel.shadowRoot;
      if (!root) return 'no accelerator selector';
      const field = [...root.querySelectorAll('mwc-formfield')]
        .find(f => f.getAttribute('label') === %s);
      if (!field) return 'unknown accelerator';
      const r = field.getBoundingClientRect();
      return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
    })()""" % json.dumps(label)
    pos = c.evaluate(js, sid)
    if not isinstance(pos, list):
        raise RuntimeError(f"{label}: {pos}")
    c.mouse_click(pos[0], pos[1], sid)
    time.sleep(0.8)
    checked = c.evaluate(
        """(() => {
          const sel = document.querySelector('colab-runtime-attributes-selector');
          const root = sel && sel.shadowRoot;
          if (!root) return null;
          const field = [...root.querySelectorAll('mwc-formfield')]
            .find(f => f.getAttribute('label') === %s);
          const radio = field && field.querySelector('mwc-radio');
          return radio ? radio.checked : null;
        })()""" % json.dumps(label),
        sid,
    )
    if not checked:
        raise RuntimeError(f"{label} radio did not stay selected")


def _dialog_button(c, sid, dialog, text=None):
    """Find a visible action button inside a dialog (tag/text based).

    Colab's newer md-dialog uses slot="actions" and md-filled-button instead of
    the old slot="primaryAction" md-text-button, so match by text instead.
    """
    find = (
        "bs.find(x => (x.innerText || '').trim() === %s)" % json.dumps(text)
        if text
        else "bs[bs.length - 1]"
    )
    js = """(() => {
      const d = document.querySelector(%s);
      if (!d || !d.open) return null;
      const bs = [...d.querySelectorAll('md-filled-button,md-text-button,button')];
      const b = %s;
      if (!b) return null;
      const r = b.getBoundingClientRect();
      if (!r.width || !r.height) return null;
      return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
    })()""" % (json.dumps(dialog), find)
    return c.evaluate(js, sid)


def _save(c, sid):
    for _ in range(4):
        save = _dialog_button(c, sid, DIALOG, "Save")
        if not save:
            return True
        c.mouse_click(save[0], save[1], sid)
        time.sleep(1.5)
        warning = _visible(c, sid, WARNING)
        if warning:
            ok = _dialog_button(c, sid, WARNING)
            if ok:
                c.mouse_click(ok[0], ok[1], sid)
            time.sleep(2)
        if not _visible(c, sid, DIALOG):
            return True
        time.sleep(1)
    return not _visible(c, sid, DIALOG)


def _tooltip(c, sid):
    return (
        c.evaluate(
            """(() => {
              const cb = document.querySelector('colab-connect-button');
              const sr = cb && cb.shadowRoot;
              const conn = sr && sr.querySelector('#connect');
              return conn ? (conn.getAttribute('tooltiptext') || '') : '';
            })()""",
            sid,
        )
        or ""
    )


def _connected(c, sid):
    return _tooltip(c, sid).startswith("Connected to")


def _menu_item(c, sid, prefix):
    """Open the Runtime menu and click the item whose text starts with prefix."""
    _reset_menus(c, sid)
    button = _center(c, sid, "#runtime-menu-button")
    if not button:
        return False
    c.mouse_click(button[0], button[1], sid)
    time.sleep(1.0)
    pos = c.evaluate(
        """(() => {
          const it = [...document.querySelectorAll('#runtime-menu .goog-menuitem')]
            .find(i => (i.innerText || '').trim().startsWith(%s));
          if (!it) return null;
          const r = it.getBoundingClientRect();
          if (!r.width || !r.height) return null;
          return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
        })()"""
        % json.dumps(prefix),
        sid,
    )
    if not pos:
        return False
    c.mouse_click(pos[0], pos[1], sid)
    time.sleep(1.0)
    return True


def _confirm_button(c, sid, dialog_contains, text):
    pos = c.evaluate(
        """(() => {
          const d = [...document.querySelectorAll('md-dialog,mwc-dialog')]
            .find(x => x.open && (x.innerText || '').includes(%s));
          if (!d) return null;
          const b = [...d.querySelectorAll('md-filled-button,md-text-button,button')]
            .find(x => (x.innerText || '').trim() === %s);
          if (!b) return null;
          const r = b.getBoundingClientRect();
          if (!r.width || !r.height) return null;
          return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
        })()"""
        % (json.dumps(dialog_contains), json.dumps(text)),
        sid,
    )
    if pos:
        c.mouse_click(pos[0], pos[1], sid)
    return bool(pos)


def _current_accelerator(c, sid):
    _open_dialog(c, sid)
    label = c.evaluate(
        """(() => {
          const sel = document.querySelector('colab-runtime-attributes-selector');
          const root = sel && sel.shadowRoot;
          if (!root) return null;
          const field = [...root.querySelectorAll('mwc-formfield')]
            .find(f => f.querySelector('mwc-radio')?.checked);
          return field ? field.getAttribute('label') : null;
        })()""",
        sid,
    )
    cancel = _dialog_button(c, sid, DIALOG, "Cancel")
    if cancel:
        c.mouse_click(cancel[0], cancel[1], sid)
        time.sleep(0.5)
    return label


def _disconnect(c, sid, timeout=120):
    """Disconnect the current runtime so an accelerator change can apply."""
    if not _connected(c, sid):
        return False
    if not _menu_item(c, sid, "Disconnect and delete runtime"):
        raise RuntimeError("could not open the 'Disconnect and delete runtime' menu item")
    if not _confirm_button(c, sid, "reset this runtime", "Yes"):
        raise RuntimeError("the disconnect confirmation dialog did not appear")
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(1)
        if not _connected(c, sid):
            return True
    raise RuntimeError("the runtime did not disconnect")


def _refusal(c, sid):
    """Dismiss and return Colab's 'Cannot connect to <backend>' dialog, if any.

    Colab refuses an accelerator up front (e.g. TPU usage limits on a free
    account) with its own dialog instead of failing the connection.
    """
    pos = c.evaluate(
        """(() => {
          const d = [...document.querySelectorAll('md-dialog,mwc-dialog')]
            .find(x => x.open && /Cannot connect to .* backend/i.test(x.innerText || ''));
          if (!d) return null;
          const close = [...d.querySelectorAll('md-filled-button,md-text-button,button')]
            .find(b => (b.innerText || '').trim() === 'Close');
          const r = close && close.getBoundingClientRect();
          return {
            text: (d.innerText || '').trim(),
            at: r && r.width ? [Math.round(r.left + r.width / 2),
                                Math.round(r.top + r.height / 2)] : null,
          };
        })()""",
        sid,
    )
    if not pos:
        return None
    if pos.get("at"):
        c.mouse_click(pos["at"][0], pos["at"][1], sid)
        time.sleep(1)
    return pos.get("text") or "Colab refused the accelerator"


def _connect(c, sid, timeout=300):
    """Click the toolbar Connect button and wait for a live runtime."""
    if _connected(c, sid):
        return True
    pos = c.evaluate(
        """(() => {
          const cb = document.querySelector('colab-connect-button');
          const sr = cb && cb.shadowRoot;
          const b = (sr && sr.querySelector('#connect')) || cb;
          if (!b) return null;
          const r = b.getBoundingClientRect();
          if (!r.width || !r.height) return null;
          return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
        })()""",
        sid,
    )
    if not pos:
        raise RuntimeError("no Connect button on the Colab page")
    c.mouse_click(pos[0], pos[1], sid)
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(2)
        if _connected(c, sid):
            return True
        refused = _refusal(c, sid)
        if refused:
            first = next((l.strip() for l in refused.splitlines() if l.strip()), refused)
            raise RuntimeError(f"Colab refused the accelerator: {first}")
    raise RuntimeError(
        "Colab stayed on 'Connecting' and never started the runtime; "
        "reload the page from the Colab UI and retry"
    )


def _notebook_session(c):
    """Return (targetId, sessionId) for the Colab tab the MCP proxy drives.

    With more than one Colab tab open, driving "the first" one silently
    configures the wrong page: `exec` goes through the proxy tab, so an
    accelerator change must be applied there. Prefer the tab carrying the
    proxy fragment, then the tab that has talked to the proxy.
    """
    pages = [
        t
        for t in c.send("Target.getTargets")["targetInfos"]
        if t["type"] == "page" and t["url"].startswith(NOTEBOOK)
    ]
    if not pages:
        return None, None
    chosen = None
    for t in pages:
        if "mcpProxyToken=" in t["url"]:
            chosen = t
            break
    if chosen is None:
        for t in pages:
            sid = c.send(
                "Target.attachToTarget",
                {"targetId": t["targetId"], "flatten": True},
            )["sessionId"]
            if c.evaluate("sessionStorage.getItem('mcp_proxy_token')", sid):
                chosen = t
                break
    chosen = chosen or pages[0]
    sid = c.send(
        "Target.attachToTarget", {"targetId": chosen["targetId"], "flatten": True}
    )["sessionId"]
    return chosen["targetId"], sid


def set_accelerator(label):
    """Select `label` as the runtime accelerator and bring the runtime up.

    Colab only applies a hardware change to a *disconnected* runtime: changing
    the type while connected leaves the save dialog open and keeps the old VM.
    So disconnect first, change the type, then reconnect and wait.
    """
    if label not in ACCELERATORS:
        raise ValueError(
            f"unknown accelerator {label!r}; choose from {', '.join(ACCELERATORS)}"
        )
    c = CDP()
    _, sid = _notebook_session(c)
    if not sid:
        raise RuntimeError("no Colab notebook page open; run 'ctl.py status' first")
    c.wait_ready(sid, timeout=30)
    _refusal(c, sid)  # dismiss a stale "Cannot connect" dialog from an earlier run

    previous = _current_accelerator(c, sid)
    was_connected = _connected(c, sid)
    changed = previous != label
    if changed and was_connected:
        _disconnect(c, sid)
    if changed:
        _open_dialog(c, sid)
        _select(c, sid, label)
        if not _save(c, sid):
            raise RuntimeError("the runtime dialog closed before the change was saved")
    connected = _connected(c, sid) or _connect(c, sid)
    return {
        "accelerator": label,
        "previous": previous,
        "changed": changed,
        "connected": connected,
    }
