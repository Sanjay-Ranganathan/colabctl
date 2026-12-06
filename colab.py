#!/usr/bin/env python3
"""Tiny client for the colab-mcp bridge.

Usage:
  colab.py '{"op":"ping"}'
  colab.py '{"op":"list"}'
  colab.py '{"op":"refresh"}'
  colab.py '{"op":"call","name":"get_cells","args":{}}'
  colab.py '{"op":"call","name":"open_colab_browser_connection","timeout":120}'
"""
import asyncio
import json
import sys

from paths import COLAB_SOCK as SOCK


async def main():
    req = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {"op": "ping"}
    timeout = float(req.pop("timeout", 150))
    reader, writer = await asyncio.open_unix_connection(SOCK, limit=256 * 1024 * 1024)
    writer.write(json.dumps(req).encode() + b"\n")
    await writer.drain()
    try:
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
    except asyncio.TimeoutError:
        print(json.dumps({"ok": False, "error": f"client timeout after {timeout}s"}))
        writer.close()
        return
    writer.close()
    if not line:
        print(json.dumps({"ok": False, "error": "empty response"}))
        return
    print(line.decode().strip())


asyncio.run(main())
