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


def set_accelerator(label):
    """Select `label` as the runtime accelerator. Returns a result dict."""
    if label not in ACCELERATORS:
        raise ValueError(
            f"unknown accelerator {label!r}; choose from {', '.join(ACCELERATORS)}"
        )
    c = CDP()
    _, sid = c.target(NOTEBOOK, create=False)
    if not sid:
        raise RuntimeError("no Colab notebook page open; run 'ctl.py status' first")
    c.wait_ready(sid, timeout=30)
    _open_dialog(c, sid)
    _select(c, sid, label)
    if not _save(c, sid):
        raise RuntimeError("the runtime dialog closed before the change was saved")
    return {"accelerator": label, "dialog_closed": True}
