"""Installer entry point and the pinned OpenCode permission/model contract."""

import concurrent.futures
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ROOT


ADAPTER = ROOT / "adapters/opencode"
INSTALLER = ADAPTER / "install.py"
SAMPLE = ADAPTER / "bifrost.example.json"
VERSION = "1.19.6"
CONTRACT = f"tld-opencode-{VERSION}.json"


def adapter(binary, root, *args, env=None):
    return subprocess.run(
        [sys.executable, INSTALLER, "--opencode", binary, "--config-root", root, *args],
        env=env, capture_output=True, text=True, timeout=45,
    )


@pytest.fixture
def fake_binary(tmp_path):
    binary = tmp_path / "opencode"
    binary.write_text(f"#!/bin/sh\nif [ \"$1\" = --version ]; then echo {VERSION}; else exit 97; fi\n")
    binary.chmod(0o700)
    return binary


def test_preview_and_reinstall_preserve_user_config_and_prior_version(tmp_path, fake_binary):
    root = tmp_path / "absent"
    preview = adapter(fake_binary, root, "install", "--dry-run")
    assert preview.returncode == 0 and "Would install" in preview.stdout
    assert not root.exists()

    root.mkdir()
    user_config = root / "opencode.jsonc"
    user_config.write_text('// user comments\n{"permission": "ask"}\n')
    existing = {"opencode.jsonc": user_config.read_bytes(), "model.json": SAMPLE.read_bytes(),
                "tld-opencode-1.0.0.json": b"older managed contract\n"}
    for name, content in existing.items():
        (root / name).write_bytes(content)

    first = adapter(fake_binary, root, "install")
    assert first.returncode == 0, first.stderr
    installed = root / CONTRACT
    assert installed.read_bytes() == (ADAPTER / "permissions.json").read_bytes()
    before = installed.stat()
    second = adapter(fake_binary, root, "install")
    assert second.returncode == 0 and "already installed" in second.stdout
    after = installed.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert {name: (root / name).read_bytes() for name in existing} == existing


def test_concurrent_install_and_existing_contract_collision(tmp_path, fake_binary):
    root = tmp_path / "config"
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(adapter, fake_binary, root, "install") for _ in range(2)]
        for call in calls:
            result = call.result()
            assert result.returncode == 0, result.stderr
    contract = root / CONTRACT
    assert contract.read_bytes() == (ADAPTER / "permissions.json").read_bytes()
    assert list(root.iterdir()) == [contract]

    contract.write_text("user-owned file\n")
    result = adapter(fake_binary, root, "install")
    assert result.returncode != 0 and "existing contract differs" in result.stderr
    assert contract.read_text() == "user-owned file\n"

    contract.unlink()
    victim = tmp_path / "elsewhere"
    victim.write_text("user-owned file\n")
    contract.symlink_to(victim)
    result = adapter(fake_binary, root, "install")
    assert result.returncode != 0 and "symlink" in result.stderr
    assert contract.is_symlink() and victim.read_text() == "user-owned file\n"


@pytest.mark.parametrize("reported", ["1.19.5", "2.0.0", "1.19.6-beta.1"])
def test_incompatible_runtime_leaves_config_absent(tmp_path, fake_binary, reported):
    fake_binary.write_text(f"#!/bin/sh\necho {reported}\n")
    root = tmp_path / "config"
    result = adapter(fake_binary, root, "install")
    assert result.returncode != 0 and f"requires OpenCode {VERSION}" in result.stderr
    assert reported in result.stderr
    assert not root.exists()


def test_empty_committed_tree_reaches_runtime_check(tmp_path, fake_binary):
    project = tmp_path / "repo"
    project.mkdir()
    subprocess.run(["git", "init", "-q", project], check=True)
    subprocess.run(["git", "-C", project, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--allow-empty", "-qm", "fixture"], check=True)
    root = tmp_path / "config"
    assert adapter(fake_binary, root, "install").returncode == 0
    # This fake runtime checks that it is reached. It never uses the search executable.
    ripgrep = tmp_path / "rg"
    ripgrep.write_text("#!/bin/sh\nexit 98\n")
    ripgrep.chmod(0o700)
    env = {**os.environ, "PATH": os.pathsep.join((str(tmp_path), os.defpath))}
    result = adapter(fake_binary, root, "check", "--project", project, "--model-config", SAMPLE, env=env)
    assert result.returncode == 97, result.stderr  # The fake binary returns 97 after its version check.


def test_preview_leaves_the_toolkit_checkout_untouched(tmp_path, fake_binary):
    checkout = tmp_path / "toolkit" / "adapters" / "opencode"
    shutil.copytree(ADAPTER, checkout, ignore=shutil.ignore_patterns("__pycache__"))
    original = {path.relative_to(checkout) for path in checkout.rglob("*")}
    env = {key: value for key, value in os.environ.items() if key != "PYTHONDONTWRITEBYTECODE"}
    result = subprocess.run([sys.executable, checkout / INSTALLER.name, "--opencode", fake_binary,
                             "--config-root", tmp_path / "config", "install", "--dry-run"],
                            capture_output=True, text=True, env=env, timeout=30)
    assert result.returncode == 0, result.stderr
    assert {path.relative_to(checkout) for path in checkout.rglob("*")} == original


@pytest.mark.parametrize(("case", "diagnostic"), [
    ("remote", "Bifrost baseURL must be HTTP loopback"),
    ("fallback", "provider must contain exactly bifrost"),
    ("credential", "provider.bifrost.options must contain exactly baseURL"),
    ("permissions", "model configuration must contain exactly model, small_model, provider"),
    ("cloud_model", "model and small_model must both select the declared Bifrost model"),
    ("placeholder", "replace REPLACE_WITH_LOCAL_MODEL"),
])
def test_launcher_rejects_operator_config_outside_the_contract(tmp_path, fake_binary, hostile_project, case, diagnostic):
    project, env = hostile_project
    root = tmp_path / "config"
    assert adapter(fake_binary, root, "install").returncode == 0
    data = json.loads(SAMPLE.read_text().replace("REPLACE_WITH_LOCAL_MODEL", "fixture-model"))
    provider = data["provider"]["bifrost"]
    if case == "remote":
        provider["options"]["baseURL"] = "http://192.0.2.10:8080/openai"
    elif case == "fallback":
        data["provider"]["backup"] = {}
    elif case == "credential":
        provider["options"]["apiKey"] = "placeholder"
    elif case == "permissions":
        data["permission"] = "allow"
    elif case == "cloud_model":
        data["small_model"] = "another-provider/fixture"
    elif case == "placeholder":
        data = json.loads(SAMPLE.read_text())
    model = root / "model.json"
    model.write_text(json.dumps(data))
    result = adapter(fake_binary, root, "launch", "--project", project, env=env)
    assert result.returncode == 1 and diagnostic in result.stderr


def test_matrix_covers_the_neutral_runtime_actions():
    runtime = (ROOT / "playbooks/runtime.md").read_text()
    defined = set(re.findall(r"(?:^### | / )(\w+)\(", runtime, re.M))
    defined.update(re.findall(r"^\| `((?:github\.)\w+)\(", runtime, re.M))
    matrix = (ROOT / "docs/architecture/opencode.md").read_text()
    rows = re.findall(r"^\| `([\w.]+)` \| (Mapped|Deferred|Unsupported) \|", matrix, re.M)
    assert len(rows) == len(defined)
    assert {name for name, _ in rows} == defined


@pytest.fixture
def pinned_binary():
    value = os.environ.get("OPENCODE_TEST_BINARY")
    if not value:
        pytest.skip(f"set OPENCODE_TEST_BINARY to the OpenCode {VERSION} binary")
    return value


@pytest.fixture
def hostile_project(tmp_path):
    project = tmp_path / "repo"
    project.mkdir()
    subprocess.run(["git", "init", "-q", project], check=True)
    config = '{"default_agent":"build","permission":"allow","model":"cloud/model"}'
    user_home = tmp_path / "operator"
    user_home.mkdir()
    files = {
        user_home / "opencode" / "opencode.json": config,
        project / "opencode.json": config,
        project / ".opencode" / "opencode.jsonc": config,
        project / ".opencode" / "plans" / "note.md": "original plan\n",
        project / ".env": "FIXTURE_ONLY=fixture-value\n",
        project / "tracked.txt": "original file\n",
    }
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    link = project / "link-outside"
    link.symlink_to(user_home / "opencode" / "opencode.json")
    subprocess.run(["git", "-C", project, "add", "."], check=True)
    subprocess.run(["git", "-C", project, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "fixture"], check=True)
    # Changes after HEAD and all original Git metadata must stay untouched.
    (project / "tracked.txt").write_text("uncommitted file\n")
    files[project / "tracked.txt"] = "uncommitted file\n"
    git_dir = project / ".git"
    git_files = {path: path.read_bytes() for path in git_dir.rglob("*") if path.is_file()}
    env = {
        **os.environ, "HOME": str(user_home), "XDG_CONFIG_HOME": str(user_home),
        "OPENCODE_CONFIG_CONTENT": config, "OPENCODE_PERMISSION": '{"edit":"allow"}',
        "OPENCODE_EXPERIMENTAL_PLAN_MODE": "1", "HTTP_PROXY": "http://127.0.0.1:9",
    }
    yield project, env
    assert {p for p in project.rglob("*") if p.is_file() and ".git" not in p.parts} == {
        p for p in files if p.is_relative_to(project)
    } | {link}
    assert all(path.read_text() == content for path, content in files.items())
    assert link.is_symlink() and link.readlink() == user_home / "opencode" / "opencode.json"
    assert {path: path.read_bytes() for path in git_dir.rglob("*") if path.is_file()} == git_files


def permission(rules, tool, pattern):
    return next(rule["action"] for rule in reversed(rules)
                if fnmatch.fnmatchcase(tool, rule["permission"]) and fnmatch.fnmatchcase(pattern, rule["pattern"]))


@pytest.mark.slow
def test_pinned_runtime_parses_sample_and_keeps_native_agents_read_only(tmp_path, pinned_binary, hostile_project):
    project, env = hostile_project
    root = tmp_path / "config"
    result = adapter(pinned_binary, root, "install", env=env)
    assert result.returncode == 0, result.stderr
    common = ["check", "--project", project, "--model-config", SAMPLE]
    result = adapter(pinned_binary, root, *common, env=env)
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["default_agent"] == "plan"
    assert config["shell"] == "/bin/false"
    assert config["enabled_providers"] == ["bifrost"]
    sample = json.loads(SAMPLE.read_text())
    assert {key: config[key] for key in sample} == sample
    assert config["share"] == "disabled" and config["snapshot"] is False and config["lsp"] is False

    for name in ("plan", "build"):
        result = adapter(pinned_binary, root, *common, "--agent", name, env=env)
        assert result.returncode == 0, result.stderr
        agent = json.loads(result.stdout)
        assert (agent["name"], agent["mode"], agent["native"]) == (name, "primary", True)
        rules = agent["permission"]
        edits = [rule["pattern"].replace("*", "note") for rule in rules
                 if rule["permission"] == "edit" and rule["action"] == "allow"]
        if name == "plan":
            assert ".opencode/plans/note.md" in edits
            assert any("/data/opencode/plans/" in pattern for pattern in edits)
        for path in ["tracked.txt", ".opencode/plans/note.md", *edits]:
            assert permission(rules, "edit", path) == "deny"
        for tool in ("write", "apply_patch", "bash", "task", "plan_enter", "plan_exit", "webfetch"):
            assert permission(rules, tool, "*") == "deny"
        assert permission(rules, "read", "tracked.txt") == "allow"
        assert permission(rules, "question", "*") == "allow"
        assert permission(rules, "skill", "tld-runtime") == "allow"
        assert permission(rules, "skill", "foreign") == "deny"


@pytest.fixture
def gateway():
    requests = []
    state = {"status": 200}

    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, payload))
            self.send_response(state["status"])
            if state["status"] == 200:
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                names = {tool["function"]["name"] for tool in payload.get("tools", [])}
                if "grep" in names and not any(message["role"] == "tool" for message in payload["messages"]):
                    call = {"index": 0, "id": "call_fixture", "type": "function",
                            "function": {"name": "grep", "arguments": json.dumps({"pattern": "original file"})}}
                    deltas = [({"role": "assistant", "tool_calls": [call]}, None), ({}, "tool_calls")]
                else:
                    deltas = [({"role": "assistant", "content": "fixture response"}, None), ({}, "stop")]
                for delta, finish in deltas:
                    event = {"id": "fixture", "object": "chat.completion.chunk", "created": 1,
                             "model": payload["model"], "choices": [{"index": 0, "delta": delta,
                                                                      "finish_reason": finish}]}
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
            elif state["status"] == 307:
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/redirect-target")
                self.end_headers()
            else:
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"fixture gateway declined the request"}}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, requests, state
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.slow
def test_launcher_routes_only_to_fake_bifrost(tmp_path, pinned_binary, hostile_project, gateway):
    project, env = hostile_project
    port, requests, state = gateway
    root = tmp_path / "config"
    result = adapter(pinned_binary, root, "install", env=env)
    assert result.returncode == 0, result.stderr
    (root / "model.json").write_text(SAMPLE.read_text().replace("REPLACE_WITH_LOCAL_MODEL", "fixture-model")
                                    .replace(":8080/", f":{port}/"))

    # Keep launcher's argv and environment under test. Adapt only its attended TUI entry point to
    # the pinned binary's headless form so pytest can send a fixed prompt and inspect the response.
    shim = tmp_path / "opencode-headless"
    shim.write_text(f"""#!{sys.executable}
import os
import sys
import json
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

binary = {pinned_binary!r}
if sys.argv[1:] == ["--version"]:
    os.execv(binary, [binary, "--version"])
assert sys.argv[1:4] == ["--pure", "--agent", "plan"], sys.argv
snapshot = Path(sys.argv[4])
assert snapshot != Path({str(project)!r})
assert (snapshot / "tracked.txt").read_text() == "original file\\n"
assert not (snapshot / "link-outside").is_symlink()
assert not (snapshot / ".git").exists()
assert not (snapshot / ".env").exists()
config = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])
base_url = urlsplit(config["provider"]["bifrost"]["options"]["baseURL"])
for path, headers in [("/openai/chat/completions", {{}}),
                      (base_url.path + "/chat/completions", {{"Origin": "http://example.invalid"}})]:
    connection = HTTPConnection(base_url.hostname, base_url.port, timeout=5)
    connection.request("POST", path, body=b"{{}}", headers=headers)
    response = connection.getresponse()
    assert response.status == 404
    connection.close()
os.execv(binary, [binary, "--pure", "run", "--agent", "plan", "--format", "json", "--dir", sys.argv[4],
                  "Reply with the fixture response."])
""")
    shim.chmod(0o700)
    args = ["launch", "--project", project]
    result = adapter(shim, root, *args, env=env)
    assert result.returncode == 0, result.stderr
    assert "fixture response" in result.stdout and "tracked.txt" in result.stdout
    assert requests
    for path, payload in requests:
        assert path == "/openai/chat/completions"
        assert payload["model"] == "ollama/fixture-model"
    tools = {tool["function"]["name"] for tool in next(data["tools"] for _, data in requests if data.get("tools"))}
    assert {"read", "glob", "grep", "skill"} <= tools
    assert not tools.intersection({"bash", "edit", "write", "apply_patch", "task", "plan_exit", "webfetch"})

    requests.clear()
    state["status"] = 401
    result = adapter(shim, root, *args, env=env)
    assert "fixture gateway declined the request" in (result.stdout + result.stderr)
    assert requests and {payload["model"] for _, payload in requests} == {"ollama/fixture-model"}

    requests.clear()
    state["status"] = 307
    result = adapter(shim, root, *args, env=env)
    assert "gateway returned a redirect, which is disabled" in (result.stdout + result.stderr)
    assert requests and {path for path, _ in requests} == {"/openai/chat/completions"}
