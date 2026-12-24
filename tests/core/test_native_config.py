import copy
import json
import os
import stat

import pytest

from tld.plan.local import Invalid, unique
from tld.workers import native_config
from tld.workers.repository import Blocked

EXAMPLE = {
    "version": 1, "server": "http://127.0.0.1:4096", "executable": "/home/coder/.opencode/bin/opencode",
    "opencode_version": "2.6.4",
    "models": {"fast": "bifrost/local-coder", "standard": "bifrost/local-coder", "strong": "bifrost/local-coder"},
    "local_models": ["bifrost/local-coder"],
    "agents": {"implement": "tld-implementer", "review": "tld-code-reviewer"},
    "worktree_root": "/workspace/tld-worktrees", "assets_dir": "/home/coder/.config/opencode",
    "verify_path": "/opt/tkcs-python/bin:/usr/local/bin:/usr/bin:/bin",
    "deadline_seconds": 3600, "stall_seconds": 1800, "verify_seconds": 1800, "output_bytes": 16777216,
    "max_parallel": 1, "dir_flag": False, "runner": "/usr/local/libexec/tld-worker-runner",
}
REV = "a" * 40


@pytest.fixture
def dirs(tmp_path):
    project, state, outside = tmp_path / "project", tmp_path / "state", tmp_path / "outside"
    for item in (project, state, outside):
        item.mkdir()
    return project, state, outside


def write(path, data, raw=None):
    path.write_text(raw if raw is not None else json.dumps(data))
    return path


def load(path, dirs):
    return native_config.load(path, project=dirs[0], state=dirs[1])


def test_native_config_loads(dirs):
    config = load(write(dirs[2] / "c.json", EXAMPLE), dirs)
    assert config.server == "http://127.0.0.1:4096"
    assert config.models["strong"] == "bifrost/local-coder"
    assert config.local_models == ("bifrost/local-coder",)
    assert config.agents == {"implement": "tld-implementer", "review": "tld-code-reviewer"}
    assert config.worktree_root == native_config.Path("/workspace/tld-worktrees")
    assert (config.version, config.max_parallel, config.output_bytes, config.dir_flag) == (1, 1, 16777216, False)
    assert config.runner == native_config.Path("/usr/local/libexec/tld-worker-runner")
    short = {k: v for k, v in EXAMPLE.items() if k not in ("output_bytes", "max_parallel", "dir_flag")}
    assert load(write(dirs[2] / "d.json", short), dirs).output_bytes == 16777216


def test_native_config_accepts_localhost(dirs):
    config = load(write(dirs[2] / "c.json", case(server="http://localhost:4096")), dirs)
    assert config.server == "http://localhost:4096"


def test_native_config_refuses_unlisted_model(dirs):
    data = copy.deepcopy(EXAMPLE)
    data["models"]["standard"] = "cloud/big"
    with pytest.raises(Blocked) as error:
        load(write(dirs[2] / "c.json", data), dirs)
    assert str(error.value) == "native config: model cloud/big for level standard is not listed in local_models"


def case(**changes):
    data = copy.deepcopy(EXAMPLE)
    data.update(changes)
    return data


RUNNER_MSG = ("native config: runner must be an absolute path outside the checkout, the controller state and the "
              "worktree root")
PATH_MSG = "native config: {} must be an absolute path outside the checkout and the controller state"
CASES = {
    "relative": (case(worktree_root="tree"), PATH_MSG.format("worktree_root")),
    "inside_project": (case(assets_dir="@project/assets"), PATH_MSG.format("assets_dir")),
    "inside_state": (case(executable="@state/bin/opencode"), PATH_MSG.format("executable")),
    "unknown_key": (case(extra=1), "native config: extra is missing or invalid"),
    "missing_key": ({k: v for k, v in EXAMPLE.items() if k != "agents"}, "native config: agents is missing or invalid"),
    "non_loopback": (case(server="http://10.0.0.1:4096"), "native config: the server must be an http loopback address"),
    "no_port": (case(server="http://127.0.0.1"), "native config: the server must be an http loopback address"),
    "server_path": (case(server="http://localhost:4096/x"), "native config: the server must be an http loopback address"),
    "https": (case(server="https://127.0.0.1:4096"), "native config: the server must be an http loopback address"),
    "host_suffix": (case(server="http://127.0.0.1.evil.example:4096"), "native config: the server must be an http loopback address"),
    "userinfo_host": (case(server="http://127.0.0.1:4096@evil.example"), "native config: the server must be an http loopback address"),
    "userinfo_pass": (case(server="http://u:p@127.0.0.1:4096"), "native config: the server must be an http loopback address"),
    "ipv6_loopback": (case(server="http://[::1]:4096"), "native config: the server must be an http loopback address"),
    "upper_host": (case(server="http://LOCALHOST:4096"), "native config: the server must be an http loopback address"),
    "trailing_slash": (case(server="http://127.0.0.1:4096/"), "native config: the server must be an http loopback address"),
    "ancestor": (case(worktree_root="/"), PATH_MSG.format("worktree_root")),
    "verify_in_project": (case(verify_path="@project/bin:/usr/bin"), "native config: verify_path is missing or invalid"),
    "port_zero": (case(server="http://127.0.0.1:0"), "native config: the server must be an http loopback address"),
    "seconds_low": (case(stall_seconds=59), "native config: stall_seconds is missing or invalid"),
    "seconds_high": (case(deadline_seconds=14401), "native config: deadline_seconds is missing or invalid"),
    "seconds_bool": (case(verify_seconds=True), "native config: verify_seconds is missing or invalid"),
    "output_low": (case(output_bytes=1048575), "native config: output_bytes is missing or invalid"),
    "output_high": (case(output_bytes=67108865), "native config: output_bytes is missing or invalid"),
    "parallel": (case(max_parallel=3), "native config: max_parallel is missing or invalid"),
    "dir_flag": (case(dir_flag=1), "native config: dir_flag is missing or invalid"),
    "dir_flag_unsupported": (case(dir_flag=True),
                             "native config: dir_flag is not supported by OpenCode 2.6.4 (it has no --dir)"),
    "verify_path": (case(verify_path="/bin:bin"), "native config: verify_path is missing or invalid"),
    "missing_level": (case(models={"fast": "bifrost/local-coder"}), "native config: models is missing or invalid"),
    "no_runner": ({k: v for k, v in EXAMPLE.items() if k != "runner"}, "native config: runner is missing or invalid"),
    "runner_null": (case(runner=None), RUNNER_MSG),
    "runner_relative": (case(runner="bin/runner"), RUNNER_MSG),
    "runner_in_project": (case(runner="@project/runner"), RUNNER_MSG),
    "runner_in_state": (case(runner="@state/runner"), RUNNER_MSG),
    "runner_in_worktree_root": (case(runner="/workspace/tld-worktrees/runner"), RUNNER_MSG),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_native_config_rejects_paths_and_keys(dirs, name):
    data, message = CASES[name]
    text = json.dumps(data).replace("@project", str(dirs[0])).replace("@state", str(dirs[1]))
    with pytest.raises(Blocked) as error:
        load(write(dirs[2] / "c.json", None, text), dirs)
    assert str(error.value) == message


def test_native_config_rejects_file_placement(dirs):
    for place in (dirs[1], dirs[0]):
        with pytest.raises(Blocked, match="outside the checkout and the controller state"):
            load(write(place / "c.json", EXAMPLE), dirs)


def test_native_config_rejects_duplicate_key(dirs):
    raw = json.dumps(EXAMPLE)[:-1] + ', "version": 1}'
    with pytest.raises(Invalid):
        json.loads(raw, object_pairs_hook=unique)
    with pytest.raises(Blocked, match="unique keys"):
        load(write(dirs[2] / "c.json", None, raw), dirs)


def test_native_config_rejects_symlink_and_size(dirs):
    target = write(dirs[2] / "real.json", EXAMPLE)
    link = dirs[2] / "link.json"
    link.symlink_to(target)
    with pytest.raises(Blocked):
        load(link, dirs)
    big = write(dirs[2] / "big.json", None, " " * 65537)
    with pytest.raises(Blocked, match="65536"):
        load(big, dirs)


def record(**extra):
    return {"v": 1, "ts": 1, "event": "turn.start", "run": "r1", "task": "p1", "attempt": 1, "role": "implement",
            "session": None, "phase": "implement", "outcome": None, "revision": REV, **extra}


def test_native_journal_append_only(tmp_path):
    path = tmp_path / "native-journal.jsonl"
    assert native_config.read(path) == []
    native_config.append(path, record())
    native_config.append(path, record(event="turn.end", outcome="completed", ts=2))
    assert len(path.read_text().splitlines()) == 2
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    native_config.append(path, record(event="worktree", worktree="/workspace/w/r1/p1"))
    rows = native_config.read(path)
    assert [r["event"] for r in rows] == ["turn.start", "turn.end", "worktree"]
    with pytest.raises(Blocked):
        native_config.append(path, record(prompt="secret"))
    with pytest.raises(Blocked):
        native_config.append(path, record(v=2))
    with pytest.raises(Blocked):
        native_config.append(path, record(event="other"))
    with pytest.raises(Blocked):
        native_config.append(path, record(task="bad\x00text"))
    assert len(path.read_text().splitlines()) == 3
    with pytest.raises(Blocked):
        native_config.append(path, record(outcome="free prose, not a typed word"))
    wide = tmp_path / "wide.jsonl"
    wide.write_text("")
    wide.chmod(0o644)
    native_config.append(wide, record())
    assert stat.S_IMODE(os.stat(wide).st_mode) == 0o600
    link = tmp_path / "link.jsonl"
    link.symlink_to(path)
    with pytest.raises(Blocked):
        native_config.append(link, record())
    with pytest.raises(Blocked):
        native_config.read(link)
    path.write_text(path.read_text() + "not json\n")
    with pytest.raises(Blocked, match="native journal: malformed line 4"):
        native_config.read(path)


SHA = "ab" * 32


def seeded(dirs, **changes):
    return case(verify_seed=str(dirs[2] / "seed"), verify_seed_sha256=SHA, **changes)


def test_native_config_seed_defaults_to_none(dirs):
    config = load(write(dirs[2] / "c.json", EXAMPLE), dirs)
    assert config.verify_seed is None and config.verify_seed_sha256 is None


def test_native_config_loads_a_seed(dirs):
    config = load(write(dirs[2] / "c.json", seeded(dirs)), dirs)
    assert config.verify_seed == dirs[2] / "seed" and config.verify_seed_sha256 == SHA


@pytest.mark.parametrize("name", ["only_path", "only_sha", "relative", "inside_project", "inside_state", "inside_worktree_root",
                                  "inside_verify_path", "ancestor_of_state", "bad_sha", "upper_sha", "not_text"])
def test_native_config_rejects_seed_keys(dirs, name):
    seed = str(dirs[2] / "seed")
    data = {
        "only_path": case(verify_seed=seed),
        "only_sha": case(verify_seed_sha256=SHA),
        "relative": case(verify_seed="seed", verify_seed_sha256=SHA),
        "inside_project": case(verify_seed=str(dirs[0] / "seed"), verify_seed_sha256=SHA),
        "inside_state": case(verify_seed=str(dirs[1] / "seed"), verify_seed_sha256=SHA),
        "inside_worktree_root": case(verify_seed="/workspace/tld-worktrees/seed", verify_seed_sha256=SHA),
        "inside_verify_path": case(verify_seed="/opt/tkcs-python/bin/seed", verify_seed_sha256=SHA),
        "ancestor_of_state": case(verify_seed=str(dirs[1].parent), verify_seed_sha256=SHA),
        "bad_sha": case(verify_seed=seed, verify_seed_sha256="abc"),
        "upper_sha": case(verify_seed=seed, verify_seed_sha256=SHA.upper()),
        "not_text": case(verify_seed=7, verify_seed_sha256=SHA),
    }[name]
    with pytest.raises(Blocked, match="native config: verify_seed"):
        load(write(dirs[2] / "c.json", data), dirs)


# -- the supervision key (plan 150, section 3.6) ------------------------------------------------------------


def test_native_config_supervision_defaults_to_none(dirs):
    assert load(write(dirs[2] / "c.json", EXAMPLE), dirs).supervision is None


def test_native_config_loads_supervision_in_record_mode(dirs):
    keys = {"mode": "record", "no_progress_requests": 20, "no_progress_seconds": 600, "repeat_reads": 5,
            "repeat_failures": 3, "assess_seconds": 3600, "inspect_requests": 200, "inspect_compactions": 4,
            "oversized_read_bytes": 50000, "phase_max_requests": 300, "phase_max_seconds": 7200,
            "phase_max_output_tokens": 100000}
    limits = load(write(dirs[2] / "c.json", case(supervision=keys)), dirs).supervision
    assert limits.mode == "record" and not limits.enforce
    assert (limits.no_progress_requests, limits.phase_max_seconds, limits.oversized_read_bytes) == (20, 7200, 50000)
    # an empty object is the defaults: record mode, every rule inert
    empty = load(write(dirs[2] / "d.json", case(supervision={})), dirs).supervision
    assert empty.mode == "record" and empty.phase_max_requests is None and empty.oversized_read_bytes == 40000


def test_native_config_enforce_needs_the_probed_version(dirs):
    refused = "native config: supervision mode enforce needs probed_opencode_version equal to opencode_version"
    for supervision in ({"mode": "enforce"}, {"mode": "enforce", "probed_opencode_version": "2.6.3"}):
        with pytest.raises(Blocked) as error:
            load(write(dirs[2] / "c.json", case(supervision=supervision)), dirs)
        assert str(error.value) == refused
    ok = load(write(dirs[2] / "d.json", case(supervision={"mode": "enforce", "probed_opencode_version": "2.6.4"})), dirs)
    assert ok.supervision.enforce
    # the probed version alone does not enable anything
    assert not load(write(dirs[2] / "e.json", case(supervision={"probed_opencode_version": "2.6.4"})), dirs).supervision.enforce


@pytest.mark.parametrize("supervision, key", [
    ("record", "supervision"), ([], "supervision"), ({"surprise": 1}, "supervision.surprise"),
    ({"mode": "warn"}, "supervision.mode"), ({"mode": 1}, "supervision.mode"),
    ({"probed_opencode_version": 264}, "supervision.probed_opencode_version"),
    ({"probed_opencode_version": " 2.6.4"}, "supervision.probed_opencode_version"),
    ({"repeat_reads": 0}, "supervision.repeat_reads"), ({"repeat_reads": -1}, "supervision.repeat_reads"),
    ({"phase_max_requests": True}, "supervision.phase_max_requests"),
    ({"assess_seconds": 1.5}, "supervision.assess_seconds"), ({"inspect_requests": "9"}, "supervision.inspect_requests"),
])
def test_native_config_rejects_supervision_keys(dirs, supervision, key):
    with pytest.raises(Blocked) as error:
        load(write(dirs[2] / "c.json", case(supervision=supervision)), dirs)
    assert str(error.value) == f"native config: {key} is missing or invalid"


def test_native_journal_accepts_the_supervision_event(tmp_path):
    path = tmp_path / "native-journal.jsonl"
    native_config.append(path, record(event="supervision", phase="rule", outcome="capability"))
    assert [row["event"] for row in native_config.read(path)] == ["supervision"]
