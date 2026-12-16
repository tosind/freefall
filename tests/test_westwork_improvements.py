"""Offline regression tests for the West Work fork. Never post real input."""

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from freefall import instant
from freefall.providers import chatgpt, windows_trust as win
from freefall.server import routines
from freefall.mcp import build
from test_routine_steps import BUTTON, FIELD, search, table
from test_routines import app


def test_acl_masks_and_fail_closed():
    user = "S-1-5-21-1-2-3-1001"
    other = "S-1-5-32-545"
    allow = lambda mask, sid: (0, 0, mask, sid)  # noqa: E731
    assert win.acl_trusted(user, [allow(win.MODIFY, user), allow(0x120089, other)], user)
    for bit in (0x40000000, 0x10000000, 2, 4, 16, 0x100, 0x40, 0x10000, 0x40000, 0x80000):
        assert not win.acl_trusted(user, [allow(bit, other)], user)
    assert not win.acl_trusted(other, [], user)
    assert not win.acl_trusted(user, [(5, 0, 0, other)], user)
    assert win.acl_trusted(user, [(0, win.INHERIT_ONLY, win.MODIFY, other)], user)
    assert win.acl_trusted(user, [allow(4, other)], user, ancestor=True)
    assert not win.acl_trusted(user, [allow(0x40, other)], user, ancestor=True)


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows security descriptors required")
def test_native_acl_rejects_everyone_write(tmp_path):
    import subprocess

    path = tmp_path / "codex.exe"
    path.write_bytes(b"MZ")  # ownership check only, never launch
    subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"*{win.current_sid()}:(F)"],
        check=True,
        capture_output=True,
    )
    assert win.safe_path(path)
    subprocess.run(["icacls", str(path), "/grant", "*S-1-1-0:(W)"], check=True, capture_output=True)
    assert not win.safe_path(path)
    assert not win.trusted_binary(path)


@pytest.mark.parametrize(
    "text,expected",
    [
        ('click "Search"', "press #2"),
        ('focus "Search"', "focus #1"),
        ('press "Search"', "press #2"),
        ("click Search", None),
        ('click "Search" and submit', None),
    ],
)
def test_named_target_is_explicit_and_role_aware(text, expected):
    intent = instant.named_intent(text)
    f = SimpleNamespace(seq=1, width=128, height=96)
    assert (instant.named_line(intent, table(FIELD, BUTTON), f) if intent else None) == expected


def test_named_target_rejects_stale_disabled_dialog_and_ambiguous():
    intent = instant.named_intent('click "Search"')
    f = SimpleNamespace(seq=1, width=128, height=96)
    for t in (
        table(BUTTON, seq=0),
        table(dict(BUTTON, enabled=False)),
        table(dict(BUTTON, dialog="confirm")),
        table(BUTTON, dict(BUTTON, n=9)),
        table(BUTTON, truncated=True),
    ):
        assert instant.named_line(intent, t, f) is None


def test_new_browser_shortcuts_local_only():
    for platform, expected in (("windows", "press control+l"), ("macos", "press cmd+l")):
        intent = instant.match("focus the address bar", platform=platform, app="Chrome")
        assert instant.plan(intent, 100, 100) == [expected]
        assert instant.match("focus the address bar", platform=platform, app="Notepad") is None
    assert instant.plan(instant.match("go to the bottom of the page", platform="windows", app="Edge"), 100, 100) == [
        "press control+end"
    ]


def test_named_route_no_planner(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            result = await client.ask('click "Search"')
            assert result["state"] == "done"
            assert client.lines == ["press #2"]

    asyncio.run(run())


def test_local_workflows_for_windows_or_mac(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, enabled=False) as client:
            path = tmp_path / "workflows.json"
            path.write_text(
                json.dumps({"routines": [{"name": "search", "plan": search().candidate("done").payload()}]})
            )
            path.chmod(0o600)
            assert await client.session.call("routines") == [{"name": "search", "target": "FixtureApp", "steps": 2}]
            task = await client.session.call("run_routine", name="search")
            await client.session.job
            assert (await client.session.call("task_status", id=task["task_id"]))["state"] == "done"
            assert client.lines == ['type #1 "Jev"', "press #2"]
            with pytest.raises(ValueError):
                await client.session.call("run_routine", name="search", mode="drive")

    asyncio.run(run())


def test_workflow_manifest_rejects_model_fallback(tmp_path):
    doc = search().candidate("done").payload()
    doc["steps"] = [{"action": "plan"}]
    (tmp_path / "workflows.json").write_text(json.dumps({"routines": [{"name": "unsafe", "plan": doc}]}))
    with pytest.raises(ValueError, match="explicit"):
        routines.local_catalog(str(tmp_path))


def test_strict_routine_stops_on_changed_target(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            await client.register()
            client.frame(FIELD, dict(BUTTON, title="Different"))
            task = await client.session.call("run_routine", name="weekly report")
            await client.session.job
            assert (await client.session.call("task_status", id=task["task_id"]))["state"] == "stopped"
            assert client.lines == ['type #1 "Jev"']

    asyncio.run(run())


def test_warm_verified_process_skips_second_launch(monkeypatch):
    async def run():
        calls = []

        class Client:
            closed = False
            account = {"type": "chatgpt"}
            loop = asyncio.get_running_loop()

            async def refresh_account(self):
                pass

        client = Client()

        async def shared(argv, cwd, factory):
            calls.append("shared")
            return client

        def launch(binary):
            calls.append("launch")
            return [binary, "app-server"]

        monkeypatch.setattr(chatgpt, "launch_argv", launch)
        monkeypatch.setattr(chatgpt, "shared_client", shared)
        try:
            await chatgpt.ChatGPTProvider(codex_bin="/trusted/codex").warm()
            assert await chatgpt.ChatGPTProvider(codex_bin="/trusted/codex")._client() is client
            assert calls == ["launch", "shared"]
            client.closed = True
            await chatgpt.ChatGPTProvider(codex_bin="/trusted/codex")._client()
            assert calls == ["launch", "shared", "launch", "shared"]
        finally:
            chatgpt._WARM.clear()

    asyncio.run(run())


def test_mcp_wait_no_screen():
    class Bridge:
        async def call(self, op, **args):
            assert op == "task_status" and args == {"id": 2}
            return {"task_id": 2, "state": "done"}

        async def close(self):
            pass

    async def run():
        server = build(Bridge())
        result = await server.call_tool("freefall_wait_task", {"id": 2})
        assert "done" in str(result)

    asyncio.run(run())


def test_private_quoted_target_never_falls_back_to_vision(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch) as client:
            client.frame(BUTTON, dict(BUTTON, n=7))
            assert (await client.ask('click "Search"'))["state"] == "stopped"
            assert client.lines == []

    asyncio.run(run())


def test_console_exact_workflow_stops_if_element_changed(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, enabled=False) as client:
            (tmp_path / "workflows.json").write_text(
                json.dumps({"routines": [{"name": "weekly", "plan": search().candidate("done").payload()}]})
            )
            client.frame(FIELD, dict(BUTTON, title="Other"))
            assert (await client.ask("/workflow weekly"))["state"] == "stopped"
            assert client.lines == ['type #1 "Jev"']
            with pytest.raises(ValueError, match="unknown routine"):
                await client.ask("/workflow deleted")

    asyncio.run(run())


def test_requests_dont_leak_pending_futures_on_stalled_send():
    class Slow:
        async def send(self, msg):
            await asyncio.sleep(5)

    async def run():
        c = chatgpt.CodexClient(Slow())
        with pytest.raises(chatgpt.ProviderError, match="did not answer"):
            await c.request("ping", {}, timeout=0.01)
        assert not c._pending

    asyncio.run(run())


def test_warm_up_race_and_account_change(monkeypatch):
    async def run():
        calls = []

        class Client:
            closed = False
            account = {"type": "chatgpt"}
            loop = asyncio.get_running_loop()

            async def refresh_account(self):
                calls.append("refresh")

        client = Client()

        async def shared(*args):
            await asyncio.sleep(0.01)
            return client

        def argv(binary):
            calls.append("launch")
            return [binary]

        monkeypatch.setattr(chatgpt, "shared_client", shared)
        monkeypatch.setattr(chatgpt, "launch_argv", argv)
        a, b = [chatgpt.ChatGPTProvider(codex_bin="/trusted/cli") for _ in range(2)]
        try:
            await asyncio.gather(a.warm(), b.warm())
            assert calls == ["launch", "refresh"]
            client.account = {"type": "apiKey"}
            with pytest.raises(chatgpt.ProviderError, match="requires a ChatGPT sign-in"):
                await a._client()
        finally:
            chatgpt._WARM.clear()
            chatgpt._STARTS.clear()

    asyncio.run(run())


def test_preview_no_task_on_command_line_and_no_full_screen(tmp_path):
    from freefall.windows_preview import command

    text = 'click "Café & テスト"'
    args, raw = command(tmp_path / "client.exe", 4545, "notepad.exe", text, "dry-run")
    assert args[1] == "--text-stdin" and raw.decode() == text and text not in args
    assert args[args.index("--private") + 1] == "notepad"
    for app_name in ("", "--fake", "C:/windows", "f\no"):
        with pytest.raises(ValueError):
            command(tmp_path / "client.exe", 4545, app_name, text, "dry-run")
    with pytest.raises(ValueError):
        command(tmp_path / "client.exe", 4545, "app", text, "drive")


def test_preview_one_use_secret():
    from freefall.windows_preview import authorize
    from websockets.datastructures import Headers

    s = "a" * 64
    check = authorize(s)
    c = SimpleNamespace(respond=lambda code, message: code)

    def attempt(values):
        h = Headers()
        for v in values:
            h["x-freefall-preview"] = v
        return check(c, SimpleNamespace(path="/v1/session", headers=h))

    assert attempt([]) == attempt(["wrong"]) == attempt([s, s]) == 403
    assert attempt([s]) is None
    assert attempt([s]) == 403


def test_windows_remote_and_device_paths_rejected_before_access(monkeypatch):
    from pathlib import PureWindowsPath

    monkeypatch.setattr(win, "_api", lambda: pytest.fail("must not inspect a nonlocal path"))
    for path in (r"\\server\share\codex.exe", r"\\?\C:\codex.exe", r"C:\file:stream.exe", r".\codex.exe"):
        assert not win._fixed(PureWindowsPath(path))
