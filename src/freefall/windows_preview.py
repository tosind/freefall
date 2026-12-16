"""Portable Windows console. One private app per task, no persistent listener."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

from websockets.asyncio.server import serve

from . import instant
from .config import Config
from .providers import chatgpt
from .server import Hub, ws_logger
from .server.routines import local_catalog


def target_name(text: str) -> str:
    name = re.sub(r"\.exe$", "", text.strip(), flags=re.I)
    if not re.fullmatch(r"[\w][\w .-]{0,95}", name) or name.endswith((".", " ")):
        raise ValueError("Use an open app's process name, for example notepad or msedge.")
    return name


def command(client: Path, port: int, app: str, task: str, mode: str) -> tuple[list[str], bytes]:
    if mode not in ("dry-run", "background"):
        raise ValueError("Unsupported mode")
    raw = task.encode("utf-8")
    if not task.strip() or not task.isprintable() or len(raw) > 16384:
        raise ValueError("Use a single line of text up to 16 KB.")
    return [
        str(client),
        "--text-stdin",
        "--brain",
        f"ws://127.0.0.1:{port}/v1/session",
        "--private",
        target_name(app),
        "--mode",
        mode,
        "--seconds",
        "135",
    ], raw


def authorize(secret):
    used = False

    def check(connection, request):
        nonlocal used
        values = request.headers.get_all("x-freefall-preview")
        if (
            used
            or request.path != "/v1/session"
            or len(values) != 1
            or not values[0].isascii()
            or not secrets.compare_digest(secret, values[0])
        ):
            return connection.respond(403, "This session belongs to the portable client.")
        used = True
        return None

    return check


class Console:
    """Show the kind of action without echoing typed text, URLs or app data."""

    def __init__(self, ws):
        self.ws = ws
        self.request = ws.request

    def __aiter__(self):
        return self.ws.__aiter__()

    def __getattr__(self, name):
        return getattr(self.ws, name)

    async def send(self, message):
        if isinstance(message, str):
            event = json.loads(message)
            if event["type"] == "computer.commands":
                for item in event["data"]["cmds"]:
                    verb = item["line"].partition(" ")[0]
                    if verb.isascii() and verb.isalpha():
                        print(f"  {item['mode']} > {verb}", flush=True)
            elif event["type"] == "error":
                msg = event["data"].get("message", "")
                print("  " + "".join(c for c in msg if c.isprintable())[:300], flush=True)
        await self.ws.send(message)


async def run_client(client, cfg, app="FixtureApp", task="scroll down", mode="dry-run", *, check=False):
    if check:
        cfg = Config(provider="fake:demo", decider="local", app_notes=False, data_dir=cfg.data_dir)
        app, task, mode = "FixtureApp", "scroll down", "dry-run"
    hub = Hub(cfg)
    secret = secrets.token_hex(32)

    async def session(ws):
        await hub.websocket(Console(ws))

    async with serve(
        session, "127.0.0.1", 0, max_size=8 << 20, origins=[None], process_request=authorize(secret), logger=ws_logger()
    ) as server:
        argv, raw = command(client, server.sockets[0].getsockname()[1], app, task, mode)
        if check:
            argv.append("--fake")
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMDRIVE"}
        }
        env["FREEFALL_PREVIEW_SECRET"] = secret
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, env=env, cwd=client.parent)
        try:
            async with asyncio.timeout(25 if check else 150):
                await proc.communicate(raw)
            return proc.returncode
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()


async def prompt(text):
    return (await asyncio.to_thread(input, text)).strip()


async def main(client):
    print("FREEFALL  /  WEST WORK     Windows x64 preview")
    print("Checking the client with a simulated app. No screen capture or ChatGPT request.", flush=True)
    cfg = Config(provider="none", decider="local", app_notes=False)
    if await run_client(client, cfg, check=True):
        print("Startup check failed. No real task was started.")
        return 1
    if "--check" in sys.argv:
        print("Startup check passed.")
        return 0
    print("Ready. Only the selected app is shared. Dry-run previews actions without posting input.")
    print("Press Esc twice during a task to stop. /quit exits. /app switches apps.")
    print('Try: scroll down, focus "Search", click "Apply".  /workflows lists saved routines.')
    print("/chatgpt enables planning through your Codex sign-in. /local turns it off.")
    print("Use /act followed by a task for a single confirmed background run.")
    app = ""
    while True:
        try:
            if not app:
                choice = await prompt("Open app name (e.g. notepad) or /quit > ")
                if choice == "/quit":
                    break
                app = target_name(choice)
            provider = "ChatGPT" if cfg.provider == "chatgpt:" else "local"
            text = await prompt(f"[{app} | {provider} | dry-run] > ")
            if not text:
                continue
            if text == "/quit":
                break
            if text == "/app":
                app = ""
                continue
            if text == "/local":
                cfg.provider = "none"
                await chatgpt.close_all()
                continue
            if text == "/chatgpt":
                cfg.provider = "none"
                await chatgpt.close_all()
                print("When planning, Codex receives the task and the selected app's frames and UI text.")
                binary = await asyncio.to_thread(chatgpt.find_codex)
                if not binary:
                    print(chatgpt.INSTALL_HINT)
                elif await asyncio.to_thread(chatgpt.login_status, binary) != "chatgpt":
                    print(chatgpt.SIGN_IN_HINT)
                else:
                    cfg.codex_bin, cfg.provider = binary, "chatgpt:"
                    print("ChatGPT planning enabled for this console. Usage counts toward your plan.")
                continue
            if text == "/workflows":
                names = [k for k, v in local_catalog(cfg.data_dir).items() if v.target == app]
                print("Use /workflow NAME. Available:", ", ".join(names) or "none for this app")
                continue
            mode = "dry-run"
            if text.startswith("/act "):
                text = text[5:].strip()
                mode = "background"
            if text.startswith("/workflow "):
                name = " ".join(text[10:].split()).casefold()
                plan = local_catalog(cfg.data_dir).get(name)
                if not plan or plan.target != app:
                    raise ValueError("No matching workflow for this app. Try /workflows.")
            elif text.startswith("/"):
                raise ValueError("Unknown console command.")
            elif cfg.provider == "none" and not (
                instant.named_intent(text) or instant.match(text, platform="windows", app=app)
            ):
                raise ValueError("This task needs planning. Use /chatgpt to enable it, or try scroll down.")
            if mode == "background" and await prompt(f"Allow real input in {app} for this task? Type YES > ") != "YES":
                continue
            start = time.perf_counter()
            code = await run_client(client, cfg, app, text, mode)
            elapsed = time.perf_counter() - start
            print(f"{'Session ended' if not code else 'Task stopped'} in {elapsed:.2f} s. Back to dry-run.")
        except (ValueError, OSError, TimeoutError, RecursionError) as exc:
            print(str(exc) or "Timed out. Check the app before trying again.")
    return 0


async def launch():
    try:
        return await main(Path(sys.executable).resolve().parents[2] / "bin" / "freefall-windows.exe")
    finally:
        await chatgpt.close_all()


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(launch()))
    except (KeyboardInterrupt, EOFError):
        print("Closed.")
