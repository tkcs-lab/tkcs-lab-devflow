"""OpenCode worker contract tests. Real pinned inference is simulated over loopback."""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from test_foundation import pinned_binary  # noqa: F401
from test_plan import BRANCH, PLAN, candidate, repo  # noqa: F401
from test_quick import quick_repo  # noqa: F401

from install import ADAPTER
from plan import context, write_private
from tld.plan import local
from tld.workers.local import Controller, Job, Kind, State
from tld.workers.repository import Blocked, Repository
from worker import OpenCode, open_phase


def runner_fixture(root):
    runner = root / "runner"
    runner.write_text("""#!/bin/sh
set -eu
[ "$4" = "-" ]
[ "$6" = "--" ]
project="$2"
shift 6
cd "$project"
exec "$@"
""")
    runner.chmod(0o700)
    return runner


def model_file(root, port, name="fixture"):
    path = root / f"{name}.json"
    path.write_text((ADAPTER / "bifrost.example.json").read_text().replace(
        "REPLACE_WITH_LOCAL_MODEL", name).replace(":8080/", f":{port}/"))
    return path


@pytest.mark.slow
@pytest.mark.parametrize("target", ["hello.txt", "private.txt"])
def test_pinned_local_edit_and_fresh_review(pinned_binary, quick_repo, tmp_path, target):
    project, (_, base), profile = quick_repo
    requests = []
    primary = []

    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(payload)
            if payload.get("tools"):
                primary.append(payload)
            if payload.get("tools") and len(primary) == 1:
                name, args = "write", {"filePath": target, "content": "after\n"}
            elif payload.get("tools") and len(primary) == 3:
                name, args = "read", {"filePath": "hello.txt"}
            else:
                name, args = None, None
            if name:
                call = {"index": 0, "id": f"tool_{len(requests)}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)}}
                events = [({"role": "assistant", "tool_calls": [call]}, None), ({}, "tool_calls")]
            else:
                events = [({"role": "assistant", "content": "Finished the fixture task."}, None), ({}, "stop")]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, reason in events:
                chunk = {"id": f"request_{len(requests)}", "object": "chat.completion.chunk", "created": 1,
                         "model": payload["model"], "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as gateway:
        thread = Thread(target=gateway.serve_forever, daemon=True)
        thread.start()
        try:
            models = {level: model_file(tmp_path, gateway.server_port, level)
                      for level in ("fast", "standard", "strong")}
            runtime = OpenCode(project, models, executable=pinned_binary)
            repo = Repository(project, profile)
            with Controller(repo, runtime, runner_fixture(tmp_path), parallelism=1) as controller:
                edited = controller.execute(Job(Kind.IMPLEMENT, base, "Update the greeting.", "standard",
                                                frozenset({"hello.txt"})))
                if target == "private.txt":
                    events = [json.loads(line) for line in edited.exit.stdout.splitlines()]
                    assert any(event["type"] == "tool_use" and event["part"]["state"]["status"] == "error"
                               for event in events), edited.exit
                    assert edited.exit.state == State.FAILED and edited.commit is None
                    return
                assert edited.exit.state == State.COMPLETED, (
                    edited.exit.reason, edited.exit.stdout.decode(), edited.exit.stderr.decode(),
                    [[tool["function"]["name"] for tool in request.get("tools", [])] for request in requests],
                )
                reviewed = controller.execute(Job(Kind.REVIEW, edited.commit, "Review the greeting.", "strong",
                                                  against=base))
                assert reviewed.exit.state == State.COMPLETED, reviewed.exit
                assert reviewed.commit is None
            assert edited.changes[0].after.data == b"after\n"
            assert (project / "hello.txt").read_text() == "before\n"
            assert [request["model"] for request in primary] == ["ollama/standard"] * 2 + ["ollama/strong"] * 2
            assert {request["model"] for request in requests} == {"ollama/standard", "ollama/strong"}
            tools = [{tool["function"]["name"] for tool in request["tools"]} for request in primary]
            assert "write" in tools[0] and "write" not in tools[2]
            assert not any({"bash", "question", "task"} & names for names in tools)
            assert "after" in json.dumps(primary[3]["messages"][-1])
        finally:
            gateway.shutdown()
            thread.join()


@pytest.mark.parametrize("bad", [
    b'{"approval":"granted"}',
    b'{"type":"error","sessionID":"s"}',
    b'{"type":"text","sessionID":"s","part":{"type":"text","sessionID":"s","messageID":"m","text":"done"}}',
    b'{"type":"step_start","sessionID":"s","part":null}',
    b'{"type":"step_start","sessionID":"s","sessionID":"t","part":{}}',
])
def test_open_code_rejects_malformed_or_incomplete_events(bad):
    runtime = object.__new__(OpenCode)
    with pytest.raises(Blocked):
        runtime.report(bad)


def approved(root, project, plan):
    approval_id = "1" * 32
    root.mkdir(mode=0o700)
    key = b"x" * 32
    write_private(root / "approval.key", key)
    binding, _ = context(project, BRANCH, False, False)
    body = candidate(plan)
    record = {"version": local.VERSION, "id": approval_id, "decision": "approved",
              "operator_uid": 0, "approved_at": int(time.time()), "binding": binding,
              "digest": local.digest(body), "candidate": body, "plan_path": "docs/plans/local-plan/plan.md",
              "role_reports": {}}
    write_private(root / f"{approval_id}.json", local.encode(local.seal(record, key)))
    return approval_id, record


def test_open_phase_consumes_approved_bundle_once(repo, tmp_path):
    project, (_, base) = repo
    root = tmp_path / "store"
    plan = PLAN.replace("""manual_before:
  - id: mb1-check-access
    title: Check example access
    why: The example update needs access
    done_when: The example opens
""", "")
    approval_id, record = approved(root, project, plan)
    with pytest.raises(Blocked, match="within the approved phase"):
        open_phase(project, root, approval_id, BRANCH, "example", frozenset({"outside.txt"}))
    with pytest.raises(Blocked, match="dependency"):
        open_phase(project, root, approval_id, BRANCH, "retire", frozenset({"guide.md"}))
    source, job = open_phase(project, root, approval_id, BRANCH, "example", frozenset({"hello.txt"}))
    assert source.git("rev-parse", BRANCH).decode().strip() == job.base
    assert source.git("rev-parse", f"{job.base}^").decode().strip() == base
    assert source.git("show", f"{job.base}:{record['plan_path']}") == plan.encode()
    assert source.git("rev-parse", "HEAD").decode().strip() == base
    with pytest.raises(Blocked, match="update-ref"):
        open_phase(project, root, approval_id, BRANCH, "example", frozenset({"hello.txt"}))


def test_open_phase_stops_at_manual_step(repo, tmp_path):
    project, _ = repo
    root = tmp_path / "store"
    approval_id, _ = approved(root, project, PLAN)
    with pytest.raises(Blocked, match="manual-before"):
        open_phase(project, root, approval_id, BRANCH, "example", frozenset({"hello.txt"}))
