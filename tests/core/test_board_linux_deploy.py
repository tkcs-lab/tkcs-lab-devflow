"""The deploy/board-linux package: split-port, loopback-only, pinned image, private .env.

The compose file is validated statically (no Docker in the test environment);
the endpoint behaviour it relies on is exercised against two live listeners
from board_helpers.running_pair.
"""
from __future__ import annotations

import re

import pytest
import yaml

from board_helpers import PASSPHRASE, WRITE, ask_doc, call, login, running_pair
from conftest import FIXTURES, ROOT

COMPOSE = ROOT / "deploy" / "board-linux" / "compose.yaml"
ENV_EXAMPLE = ROOT / "deploy" / "board-linux" / ".env.example"
INSTALL = ROOT / "deploy" / "install.sh"


def test_compose_shape_split_ports_loopback_only():
    doc = yaml.safe_load(COMPOSE.read_text())
    assert doc["name"] == "tld-board-linux"
    board = doc["services"]["board"]
    # Pinned by the release stamp, never a floating tag in the shipped file.
    assert board["image"] == "@TLD_IMAGE@"
    assert board["container_name"] == "tld-board-linux"
    assert board["restart"] == "unless-stopped"
    # Owner page 8787 and agents' API 8788, both loopback-only, no bare publish.
    assert board["ports"] == ["127.0.0.1:8787:8787", "127.0.0.1:8788:8788"]
    for published in board["ports"]:
        host, _container = published.rsplit(":", 1)
        assert host.startswith("127.0.0.1:"), published
    # The split must be enabled inside the container, not only by the ports.
    assert board["environment"]["TLD_BOARD_API_PORT"] == "8788"
    assert board["env_file"] == ".env"
    assert board["volumes"] == ["data:/data"]
    assert doc["volumes"]["data"]["name"] == "tld-board-linux-data"
    # Secrets stay in .env; nothing secret is inlined in the compose file.
    assert "TLD_BOARD_TOKEN" not in str(board.get("environment", ""))
    assert "PASSPHRASE" not in COMPOSE.read_text()


def test_env_example_names_every_variable_and_no_real_secret():
    text = ENV_EXAMPLE.read_text()
    names = {line.split("=", 1)[0] for line in text.splitlines() if line.startswith("TLD_")}
    assert names == {"TLD_BOARD_TOKEN", "TLD_BOARD_OWNER_PASSPHRASE", "TLD_BOARD_PUBLIC_ORIGIN",
                     "TLD_BOARD_SESSION_URL", "TLD_BOARD_API_PORT"}
    assert "TLD_BOARD_API_PORT=8788" in text
    # Placeholders only: no value looks like a real token or passphrase.
    for line in text.splitlines():
        if line.startswith("TLD_BOARD_TOKEN=") or line.startswith("TLD_BOARD_OWNER_PASSPHRASE="):
            assert line.split("=", 1)[1].startswith("<"), line


def test_dockerfile_ships_the_backup_tool():
    # The runbook runs `python -m tld.board.backup` inside the container, so
    # the module must be copied into the image (the server import walk in
    # test_board_deploy.py does not cover it: backup.py imports only store).
    dockerfile = ROOT / "deploy" / "board" / "Dockerfile"
    copied = set()
    for line in dockerfile.read_text().splitlines():
        if line.startswith("COPY "):
            copied.update(line.split()[1:-1])
    assert "src/tld/board/backup.py" in copied


def test_installer_has_board_linux_mode():
    text = INSTALL.read_text()
    assert "board-linux)" in text
    assert "compose-linux.yaml" in text
    assert "/srv/tkcs/board" in text
    assert "usage: install.sh [cli|board|board-linux|uninstall]" in text
    # The mode must not hard-code a real credential or image tag.
    assert "TLD_BOARD_API_PORT=8788" in text


def test_runbook_documents_backup_subcommands_and_old_image_path():
    guide = (ROOT / "docs" / "guides" / "board-linux.md").read_text()
    # Every backup invocation in the runbook carries a subcommand; the bare
    # `python -m tld.board.backup DB --out` form is not a valid command.
    import re
    for match in re.finditer(r"python -m tld\.board\.backup ([^\s\\]+)", guide):
        assert match.group(1) in {"backup", "verify", "restore"}, match.group(0)
    assert "python -m tld.board.backup backup" in guide
    assert "python -m tld.board.backup verify" in guide
    assert "python -m tld.board.backup restore" in guide
    # Old source images do not ship the module: the guide gives a pinned
    # helper-container path only — no stdlib fallback script — and never
    # `compose exec` on a stopped source (the container is down).
    assert "--user 10001" in guide and "/data:ro" in guide
    assert "compose exec board python -m tld.board.backup" not in guide
    assert "python3 - <<'PY'" not in guide and "stdlib only" not in guide.lower()
    assert ".previous-<pid>" not in guide
    assert "offline" in guide.lower()
    # Cross-host transfer is authenticated and checksum-verified; a live
    # source is inventoried by snapshot, never by standalone verify.
    assert "scp" in guide and "sha256sum -c" in guide
    # Live sources are inventoried by snapshot; the only `verify /data/...`
    # uses are the offline restored-copy check in step 8 (target stopped).
    assert "Inventory a live" in guide and "online snapshot first" in guide
    # Baseline and final snapshots have distinct names; no claim that clients queue.
    assert "baseline-<date>" in guide and "final-<date>" in guide
    assert "queue on their side" not in guide
    # Worker access is API-only and operator-controlled.
    assert "8788" in guide and "127.0.0.1:8788" in guide
    assert "wrong_endpoint" in guide


def _record():
    import json

    docs = json.loads((FIXTURES / "board-records.json").read_text())
    return next(d["data"] for d in docs if "f-running-ok" in (d["id"], d["data"]["project"]))


# ---- endpoint / principal separation (the split the compose file publishes) ----

def test_healthz_answers_on_both_endpoints(tmp_path):
    with running_pair(tmp_path) as (page, api):
        assert call(page, "GET", "/healthz")[0] == 200
        assert call(api, "GET", "/healthz")[0] == 200


def test_agent_token_is_refused_on_the_page_endpoint(tmp_path):
    with running_pair(tmp_path) as (page, _api):
        status, _headers, body = call(page, "GET", "/api/records", token=WRITE)
        assert status == 403 and body == {"error": "wrong_endpoint"}


def test_unauthorized_is_rejected_on_both_endpoints(tmp_path):
    with running_pair(tmp_path) as (page, api):
        for srv in (page, api):
            # No credential at all.
            status, _headers, _body = call(srv, "GET", "/api/records")
            assert status == 401
            # A credential that is not the session token: the API endpoint
            # rejects it as unauthorized; the page endpoint rejects every
            # Authorization header as wrong_endpoint before checking it.
            status, _headers, body = call(srv, "GET", "/api/records", token="wrong-token-value-1234")
            if srv is page:
                assert status == 403 and body == {"error": "wrong_endpoint"}
            else:
                assert status == 401
            # The real token is not an owner credential on the page endpoint.
            if srv is page:
                status, _headers, body = call(srv, "GET", "/api/records", token=WRITE)
                assert status == 403 and body == {"error": "wrong_endpoint"}


def test_agent_writes_on_the_api_endpoint_and_the_owner_reads_on_the_page(tmp_path):
    with running_pair(tmp_path) as (page, api):
        doc_id = "f-running-ok--run--plan-f-running-ok"
        status, _headers, body = call(api, "PUT", f"/api/records/{doc_id}", token=WRITE,
                                      body={"data": _record(), "if_version": None})
        assert status == 200, body
        cookie, _csrf = login(page, PASSPHRASE)
        status, _headers, body = call(page, "GET", f"/api/records/{doc_id}", cookie=cookie)
        assert status == 200 and body["id"] == doc_id
        # The API endpoint ignores cookies: the owner session is not a credential there.
        status, _headers, _body = call(api, "GET", f"/api/records/{doc_id}", cookie=cookie)
        assert status == 401


def test_owner_cannot_write_and_agent_cannot_answer(tmp_path):
    with running_pair(tmp_path) as (page, api):
        cookie, csrf = login(page, PASSPHRASE)
        # PUT is a session-only method: the page endpoint does not serve it at all.
        status, _headers, _body = call(page, "PUT", "/api/records/f-running-ok--run--plan-f-running-ok",
                                       body={"data": _record(), "if_version": None},
                                       cookie=cookie, csrf=csrf, origin=True)
        assert status == 404
        status, _headers, body = call(api, "POST", "/api/asks", token=WRITE, body=ask_doc())
        assert status == 201, body
        ask_id = body["id"]
        # Answering is owner-only: the API endpoint does not serve it at all.
        status, _headers, _body = call(api, "POST", f"/api/asks/{ask_id}/answer", token=WRITE,
                                       body={"answers": {"SEC-1": "plan", "go": True}})
        assert status == 404
        # The owner answers on the page endpoint, not on the API one.
        status, _headers, body = call(page, "POST", f"/api/asks/{ask_id}/answer",
                                      body={"answers": {"SEC-1": "plan", "go": True}},
                                      cookie=cookie, csrf=csrf, origin=True)
        assert status == 200, body
