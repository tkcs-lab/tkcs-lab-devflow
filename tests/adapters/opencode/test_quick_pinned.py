"""Probe the pinned v1 tool lifecycle through fake local inference and native Question replies."""
import json
import os
import socket
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import URLError
from urllib.request import Request, urlopen

import pytest

from test_foundation import pinned_binary  # noqa: F401
from test_quick import quick_repo  # noqa: F401
from install import ADAPTER, runtime_environment, session_config
from quick_bridge import Bridge, serve
from quick import edit_permissions
from tld.guard.quick import Scope


def call(port, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = Request(f"http://127.0.0.1:{port}{path}", data=data,
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=3) as response:
        return json.loads(response.read() or "null")


def wait_for(get, seconds=15):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            if value := get():
                return value
        except (URLError, TimeoutError):
            pass
        time.sleep(0.1)
    raise AssertionError("timed out waiting for the pinned runtime")


@pytest.mark.slow
def test_native_before_and_question_after(pinned_binary, quick_repo, tmp_path):
    project, (main, base), profile = quick_repo
    file = project / "hello.txt"
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt"}), profile)
    bridge = Bridge(scope, 14, "Update the fixture and retain the trailing newline", lambda: 14)
    authorize = bridge.question()
    bridge.stage = "finish"
    finish = bridge.question()
    bridge.stage = "authorize"
    calls = [
        ("write", {"filePath": str(file), "content": "premature\n"}),
        ("question", authorize),
        ("edit", {"filePath": str(file), "oldString": "before", "newString": "after"}),
        ("question", finish),
    ]
    seen = []

    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(payload)
            names = {tool["function"]["name"] for tool in payload.get("tools", [])}
            if calls and calls[0][0] in names:
                name, args = calls.pop(0)
                tool = {"index": 0, "id": f"call_{len(seen)}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)}}
                events = [({"role": "assistant", "tool_calls": [tool]}, None), ({}, "tool_calls")]
            else:
                events = [({"role": "assistant", "content": "done"}, None), ({}, "stop")]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, reason in events:
                chunk = {"id": f"request_{len(seen)}", "object": "chat.completion.chunk", "created": 1,
                         "model": payload["model"], "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    with (ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as gateway,
          socket.socket() as reservation):
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
        reservation.close()
        models = json.loads((ADAPTER / "bifrost.example.json").read_text().replace(
            "REPLACE_WITH_LOCAL_MODEL", "fixture-model").replace(":8080/", f":{gateway.server_port}/"))
        contract = json.loads(session_config((ADAPTER / "permissions.json").read_bytes(), models))
        contract.update(formatter=False, default_agent="build", plugin=[(ADAPTER / "quick_plugin.mjs").as_uri()])
        contract["permission"]["edit"] = edit_permissions(scope)
        home = tmp_path / "home"
        home.mkdir()
        guard = tmp_path / "q.sock"
        env = runtime_environment(home)
        env.update(OPENCODE_CONFIG_CONTENT=json.dumps(contract), OPENCODE_ENABLE_QUESTION_TOOL="1",
                   TLD_QUICK_SOCKET=str(guard), GIT_DIR=str(home / "git-disabled"))
        thread = Thread(target=gateway.serve_forever, daemon=True)
        thread.start()
        logfile = tmp_path / "opencode.log"
        try:
            with serve(guard, bridge), logfile.open("w") as log:
                process = subprocess.Popen([pinned_binary, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                                           cwd=project, env=env, stdout=log, stderr=subprocess.STDOUT)
                try:
                    wait_for(lambda: call(port, "/global/health"))
                    sid = call(port, "/session", {})["id"]
                    call(port, f"/session/{sid}/prompt_async",
                         {"agent": "build", "parts": [{"type": "text", "text": "Run the fixture tools."}]})
                    questions = wait_for(lambda: call(port, "/question"))
                    assert file.read_text() == "before\n"
                    assert questions[0]["questions"] == authorize["questions"]
                    call(port, f"/question/{questions[0]['id']}/reply", {"answers": [["Authorize"]]})
                    questions = wait_for(lambda: [q for q in call(port, "/question")
                                                  if q["questions"] == finish["questions"]])
                    assert bridge.grant is not None, (bridge.stage, bridge.pending)
                    assert bridge.grant.session == sid
                    assert file.read_text() == "after\n"
                    call(port, f"/question/{questions[0]['id']}/reply", {"answers": [["Finish"]]})
                    wait_for(lambda: bridge.stage == "finished")
                    assert not calls
                except AssertionError as error:
                    error.add_note(logfile.read_text())
                    error.add_note(str([m for m in seen[-1]["messages"] if m.get("role") == "tool"]))
                    raise
                finally:
                    process.terminate()
                    process.wait(timeout=10)
        finally:
            gateway.shutdown()
            thread.join()
