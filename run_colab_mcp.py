#!/usr/bin/env python3
"""Run colab-mcp with fixes for the local frontend connection.

1. colab-mcp creates its WebSocket server with the `websockets` default
   max_size of 1 MiB.  Notebook cell contents and kernel output easily exceed
   that, so the frontend gets disconnected with close code 1009.
2. `websockets.serve(host="localhost", port=0)` binds one socket per resolved
   address (127.0.0.1 and ::1) and each gets a *different* ephemeral port, while
   colab-mcp only reports the first one.  The browser then connects to
   `ws://localhost:<that port>` and hits whichever address it resolves first,
   which usually has no listener.  Choose the port up front so both sockets
   share it.

Patch `websockets.serve` before colab_mcp imports it, then run normally.
"""
import socket

import websockets

_orig_serve = websockets.serve


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def serve(*args, **kwargs):
    kwargs.setdefault("max_size", 64 * 1024 * 1024)
    if not kwargs.get("port"):
        kwargs["port"] = _free_port()
    return _orig_serve(*args, **kwargs)


websockets.serve = serve

from colab_mcp import main  # noqa: E402

if __name__ == "__main__":
    main()
