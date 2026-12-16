"""JSON CLI adapter for local MCP consumers (OpenClaw, Hermes, n8n).

No screen data is returned, no raw computer commands are accepted, and the
configured Freefall brain is the sole authority for mode and safety checks.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def request(args):
    if args.action == "routines":
        return "freefall_routines", {}
    if args.action == "routine":
        return "freefall_run_routine", {"name": args.name, "mode": args.mode}
    if args.action == "task":
        return "freefall_run_task", {"text": args.text, "mode": args.mode}
    if args.action == "status":
        return "freefall_task_status", {"id": args.id}
    if args.action == "wait":
        return "freefall_wait_task", {"id": args.id, "timeout_seconds": args.seconds}
    return "freefall_stop", {}


async def main(args):
    url = urlsplit(args.url)
    if (
        url.scheme != "http"
        or url.hostname != "127.0.0.1"
        or url.username
        or url.password
        or url.path != "/mcp"
        or url.query
        or url.fragment
    ):
        raise ValueError("Freefall MCP URL must be http://127.0.0.1:PORT/mcp")
    token = os.environ.get("FREEFALL_MCP_TOKEN", "")
    if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("Set FREEFALL_MCP_TOKEN in the local environment")
    name, payload = request(args)
    # Don't take tokens from arguments, follow redirects or use a proxy.
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + token}, trust_env=False, follow_redirects=False, timeout=75
    ) as http:
        async with streamable_http_client(args.url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(name, payload)
                if result.isError:
                    raise RuntimeError("Freefall rejected the request; check the local app")
                return (
                    result.structuredContent
                    if result.structuredContent is not None
                    else [{"type": item.type, "text": item.text} for item in result.content if item.type == "text"]
                )


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default="http://127.0.0.1:8766/mcp")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("routines")
    for action, argument in (("routine", "name"), ("task", "text")):
        cmd = sub.add_parser(action)
        cmd.add_argument(argument)
        cmd.add_argument("--mode", choices=("dry-run", "background"), default="dry-run")
    for action in ("status", "wait"):
        cmd = sub.add_parser(action)
        cmd.add_argument("id", type=int)
        if action == "wait":
            cmd.add_argument("--seconds", type=int, choices=range(1, 61), default=30, metavar="1-60")
    sub.add_parser("stop")
    return p


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(parser().parse_args())), ensure_ascii=False))
