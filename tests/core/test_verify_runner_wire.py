"""Wire format, request validation and configuration of the verify runner (plan 153, p1-wire-request)."""
import copy
import io
import json
import os

import pytest

import verify_runner_support as support
from tld_verify_runner import RUNNER_FAILED, config as cfg, request as req, wire


@pytest.fixture
def config(tmp_path):
    return cfg.load(support.write_config(tmp_path / "launcher.json", support.EXAMPLE_LAUNCHER), require_root=False)


def refused(config, data, rule):
    with pytest.raises(req.Refused) as caught:
        req.validate(data, config)
    assert rule in str(caught.value)
    return str(caught.value)


def test_runner_failed_status_is_197():
    assert RUNNER_FAILED == 197


# --- wire ---

def frames(*items):
    stream = io.BytesIO()
    for kind, payload in items:
        wire.send(stream, kind, payload)
    return io.BytesIO(stream.getvalue())


def test_frame_round_trip_and_end_of_stream():
    stream = frames((wire.HEADER, b'{"v":1}'), (wire.READY, b""), (wire.IMPORT_DATA, b"x" * wire.MAX_PAYLOAD))
    assert wire.recv(stream) == (b"H", b'{"v":1}')
    assert wire.recv(stream) == (b"K", b"")
    assert wire.recv(stream) == (b"D", b"x" * wire.MAX_PAYLOAD)
    assert wire.recv(stream) is None


def test_frame_types_follow_the_table():
    assert [wire.HEADER, wire.READY, wire.IMPORT_DATA, wire.IMPORT_END, wire.STDOUT, wire.STDERR, wire.RESULT,
            wire.EXPORT_NOW, wire.EXPORT_DATA, wire.EXPORT_END, wire.EXPORT_REFUSED, wire.CLEANED, wire.ABORT,
            wire.FAILURE] == [bytes([c]) for c in b"HKDEOXRGPQNCAF"]


@pytest.mark.parametrize("cut", [1, 4, 6])
def test_truncated_frame_is_a_protocol_error(cut):
    data = frames((wire.HEADER, b"abcdefgh")).getvalue()[:cut] if cut < 5 else frames((wire.HEADER, b"abcdefgh")).getvalue()[:5 + 2]
    with pytest.raises(wire.ProtocolError):
        wire.recv(io.BytesIO(data))


def test_oversized_frame_is_refused_before_its_payload_is_read():
    stream = io.BytesIO(b"D" + (wire.MAX_PAYLOAD + 1).to_bytes(4, "big"))
    with pytest.raises(wire.ProtocolError):
        wire.recv(stream)


def test_send_refuses_oversized_payload_and_unknown_type():
    with pytest.raises(wire.ProtocolError):
        wire.send(io.BytesIO(), wire.IMPORT_DATA, b"x" * (wire.MAX_PAYLOAD + 1))
    with pytest.raises(wire.ProtocolError):
        wire.send(io.BytesIO(), b"Z")
    with pytest.raises(wire.ProtocolError):
        wire.recv(io.BytesIO(b"Z\0\0\0\0"))


def test_frame_writer_splits_and_close_sends_nothing():
    sink = io.BytesIO()
    writer = wire.FrameWriter(sink, wire.EXPORT_DATA)
    assert writer.write(b"y" * (wire.MAX_PAYLOAD + 5)) == wire.MAX_PAYLOAD + 5
    writer.close()
    stream = io.BytesIO(sink.getvalue())
    assert [len(wire.recv(stream)[1]) for _ in range(2)] == [wire.MAX_PAYLOAD, 5]
    assert wire.recv(stream) is None


def test_frame_reader_reads_data_until_the_end_frame():
    reader = wire.FrameReader(frames((wire.IMPORT_DATA, b"abc"), (wire.IMPORT_DATA, b"def"), (wire.IMPORT_END, b"")),
                              wire.IMPORT_DATA, wire.IMPORT_END)
    assert reader.read(2) == b"ab"
    assert reader.read(10) == b"cdef"
    assert reader.read(10) == b""


def test_frame_reader_reads_everything_without_a_size():
    reader = wire.FrameReader(frames((wire.IMPORT_DATA, b"ab"), (wire.IMPORT_DATA, b"cd"), (wire.IMPORT_END, b"")),
                              wire.IMPORT_DATA, wire.IMPORT_END)
    assert reader.read() == b"abcd"


@pytest.mark.parametrize("kind", [wire.FAILURE, wire.ABORT, wire.RESULT])
def test_frame_reader_raises_on_failure_abort_or_a_foreign_frame(kind):
    reader = wire.FrameReader(frames((wire.IMPORT_DATA, b"a"), (kind, b"")), wire.IMPORT_DATA, wire.IMPORT_END)
    with pytest.raises(wire.ProtocolError):
        reader.read(10)


def test_frame_reader_raises_when_the_stream_ends_without_the_end_frame():
    reader = wire.FrameReader(frames((wire.IMPORT_DATA, b"a")), wire.IMPORT_DATA, wire.IMPORT_END)
    with pytest.raises(wire.ProtocolError):
        reader.read(10)


# --- request: accepted shapes ---

@pytest.mark.parametrize("build,shape", [(support.verify_request, "tree"), (support.retire_request, "tree"),
                                         (lambda: support.retire_request("final"), "tree"),
                                         (support.worktree_request, "worktree")])
def test_each_call_shape_of_the_controller_is_accepted(config, build, shape):
    request = req.validate(build(), config)
    assert request.shape == shape
    assert isinstance(request.argv, tuple)


def test_request_is_frozen_and_holds_the_header_fields(config):
    request = req.validate(support.verify_request(), config)
    with pytest.raises(Exception):
        request.shape = "worktree"
    with pytest.raises(TypeError):
        request.env["HOME"] = "/"
    assert request.limits == req.Limits(**support.LIMITS)


def test_default_log_bytes_of_the_native_configuration_is_accepted(config):
    data = support.verify_request()
    data["limits"]["log_bytes"] = 16777216
    assert req.validate(data, config).limits.log_bytes == 16777216


# --- request: one refusal per rule ---

def mutated(build, change):
    data = build()
    change(data)
    return data


def test_unknown_or_missing_header_key_is_refused(config):
    refused(config, mutated(support.verify_request, lambda d: d.update(extra=1)), "header")
    refused(config, mutated(support.verify_request, lambda d: d.pop("env")), "header")
    refused(config, ["not", "an", "object"], "header")


def test_unsupported_version_and_shape_are_refused(config):
    refused(config, mutated(support.verify_request, lambda d: d.update(v=2)), "version")
    refused(config, mutated(support.verify_request, lambda d: d.update(v=True)), "version")
    refused(config, mutated(support.verify_request, lambda d: d.update(shape="shell")), "shape")


@pytest.mark.parametrize("bad", ["tld-verify-ab/project", "/tmp/tld-verify-a,b/project", "/tmp/tld-verify-ab/../project",
                                 "/tmp//tld-verify-ab/project", "/tmp/tld-verify-a b/project", "/tmp/tld-verify-ab/project/", "/tmp/tld-verify-ab/project\n", "//tmp/tld-verify-ab/project"])
def test_a_path_that_is_not_safe_is_refused(config, bad):
    data = support.verify_request()
    data["project"] = bad
    reason = refused(config, data, "project")
    assert bad not in reason


def test_a_path_holding_a_comma_is_refused_by_charset(config):
    data = support.worktree_request()
    data["project"] = f"{support.WORKTREES}/run1/ma,in"
    refused(config, data, "character outside")


def test_a_path_holding_dotdot_is_refused(config):
    data = support.worktree_request()
    data["project"] = f"{support.WORKTREES}/run1/../main"
    refused(config, data, "not an absolute normalized path")


def test_tree_project_outside_the_scratch_root_is_refused(config):
    data = support.verify_request()
    data["project"] = "/var/tld-verify-ab12_cd/project"
    refused(config, data, "project: not a tree path")
    data = support.verify_request()
    data["project"] = f"{support.SCRATCH}/other/project"
    refused(config, data, "project: not a tree path")


def test_tree_home_must_be_the_runtime_sibling_or_an_offline_home(config):
    data = support.verify_request()
    data["home"] = f"{support.SCRATCH}/tld-verify-ab12_cd/elsewhere"
    data["env"] = support.env_for(data["home"])
    refused(config, data, "home: not the home of a tree request")
    data = support.retire_request()
    data["home"] = f"{support.SCRATCH}/tld-retire-xy_9/runtime"
    data["env"] = support.env_for(data["home"])
    refused(config, data, "home: not the home of a tree request")


def test_worktree_project_needs_exactly_two_components_under_the_root(config):
    for bad in (f"{support.WORKTREES}/run1", f"{support.WORKTREES}/run1/a/b", "/elsewhere/run1/main"):
        data = support.worktree_request()
        data["project"] = bad
        data["argv"][4] = bad
        refused(config, data, "project: not a worktree path")


def test_worktree_home_must_be_a_seed_scratch_directory(config):
    data = support.worktree_request()
    data["home"] = f"{support.SCRATCH}/tld-offline-k3j4"
    data["env"] = support.env_for(data["home"])
    refused(config, data, "home: not the home of a worktree request")


def test_worktree_argv_must_be_the_preparation_call(config):
    data = support.worktree_request()
    data["argv"][5] = "/bin/evil"
    refused(config, data, "argv: not the worktree preparation call")
    data = support.worktree_request()
    data["argv"][2] = "exec evil"
    refused(config, data, "argv: not the worktree preparation call")


@pytest.mark.parametrize("argv,rule", [([], "wrong number"), (["x"] * 1001, "wrong number"), ("ls", "wrong number"),
                                       (["ls", 1], "not a list of strings"), (["ls", "a\0b"], "NUL"),
                                       (["ls", "x" * 131072], "too large"), (["A=b", "c"], "first argument")])
def test_argv_rules(config, argv, rule):
    data = support.verify_request()
    data["argv"] = argv
    refused(config, data, rule)


def test_an_equals_sign_after_argv0_is_allowed(config):
    data = support.verify_request()
    data["argv"] = ["ls", "A=b"]
    assert req.validate(data, config).argv == ("ls", "A=b")


def test_env_name_outside_the_list_is_refused(config):
    data = support.verify_request()
    data["env"]["LD_PRELOAD"] = "/x.so"
    reason = refused(config, data, "env: name outside")
    assert "LD_PRELOAD" not in reason


def test_env_value_with_a_lone_surrogate_is_refused_not_raised(config):
    data = support.verify_request()
    data["env"]["LANG"] = "\ud800"
    refused(config, data, "env: value not encodable")
    data = support.verify_request()
    data["argv"] = ["ls", "\ud800"]
    refused(config, data, "argv: not encodable")


def test_env_without_home_or_tmpdir_is_refused(config):
    data = support.verify_request()
    del data["env"]["TMPDIR"]
    refused(config, data, "HOME and TMPDIR")


def test_short_writes_are_completed_and_a_stuck_stream_is_an_error():
    class Slow(io.BytesIO):
        def write(self, data):
            return super().write(bytes(data[:3]))

    slow = Slow()
    wire.send(slow, wire.HEADER, b"abcdefgh")
    assert wire.recv(io.BytesIO(slow.getvalue())) == (b"H", b"abcdefgh")

    class Stuck(io.BytesIO):
        def write(self, data):
            return 0

    with pytest.raises(wire.ProtocolError):
        wire.send(Stuck(), wire.HEADER, b"x")

    class Blocked(io.BytesIO):
        def write(self, data):
            return None

    with pytest.raises(wire.ProtocolError):
        wire.send(Blocked(), wire.HEADER, b"x")


def test_a_path_longer_than_4096_bytes_is_refused(config):
    data = support.verify_request()
    data["project"] = f"{support.SCRATCH}/tld-verify-" + "a" * 5000 + "/project"
    refused(config, data, "project: too long")


def test_payload_on_an_empty_frame_type_and_empty_data_frame_are_protocol_errors():
    with pytest.raises(wire.ProtocolError):
        wire.recv(io.BytesIO(b"E\0\0\0\x03abc"))
    reader = wire.FrameReader(frames((wire.IMPORT_DATA, b"")), wire.IMPORT_DATA, wire.IMPORT_END)
    with pytest.raises(wire.ProtocolError):
        reader.read(1)


@pytest.mark.parametrize("bad", ["//tmp", "/tmp/x\n", "/tmp/\u0661"])
def test_launcher_config_refuses_paths_that_are_not_canonical(tmp_path, bad):
    with pytest.raises(cfg.ConfigError):
        cfg.load(support.write_config(tmp_path / "c.json", support.launcher_config(scratch_root=bad)), require_root=False)


def test_launcher_config_refuses_uid_zero_and_deep_nesting(tmp_path):
    with pytest.raises(cfg.ConfigError):
        cfg.load(support.write_config(tmp_path / "c.json", support.launcher_config(workload_uid=0)), require_root=False)
    path = tmp_path / "deep.json"
    path.write_text("[" * 100000)
    path.chmod(0o644)
    with pytest.raises(cfg.ConfigError):
        cfg.load(path, require_root=False)


def test_env_values_and_home_rules(config):
    data = support.verify_request()
    data["env"]["PATH"] = "a\0b"
    refused(config, data, "env: value")
    data = support.verify_request()
    data["env"]["PATH"] = "p" * 4097
    refused(config, data, "env: value too large")
    data = support.verify_request()
    data["env"]["HOME"] = "/root"
    refused(config, data, "HOME and TMPDIR")
    data = support.verify_request()
    data["env"]["TMPDIR"] = "/tmp"
    refused(config, data, "HOME and TMPDIR")
    data = support.verify_request()
    data["env"] = ["HOME"]
    refused(config, data, "env: not an object")


def test_limit_above_the_maximum_is_refused(config):
    for key in ("seconds", "log_bytes", "scratch_bytes"):
        data = support.verify_request()
        data["limits"][key] = getattr(config.max, key) + 1
        refused(config, data, f"{key} above the configured maximum")


def test_limit_differing_from_the_unit_is_refused_even_when_lower(config):
    for key in ("memory_bytes", "processes", "cpus"):
        for value in {getattr(config.unit, key) + 1, max(1, getattr(config.unit, key) - 1)} - {getattr(config.unit, key)}:
            data = support.verify_request()
            data["limits"][key] = value
            refused(config, data, f"{key} differs from the configured unit")


def test_scratch_below_the_minimum_and_non_positive_limits_are_refused(config):
    data = support.verify_request()
    data["limits"]["scratch_bytes"] = 64 * support.MIB - 1
    refused(config, data, "below the minimum")
    for bad in (0, -1, True, 1.5, "1"):
        data = support.verify_request()
        data["limits"]["seconds"] = bad
        refused(config, data, "not positive integers")


def test_limits_keys_must_be_exactly_the_six(config):
    data = support.verify_request()
    data["limits"]["extra"] = 1
    refused(config, data, "limits: unknown or missing keys")
    data = support.verify_request()
    del data["limits"]["cpus"]
    refused(config, data, "limits: unknown or missing keys")


def test_validation_does_not_change_the_request_data(config):
    data = support.verify_request()
    before = copy.deepcopy(data)
    req.validate(data, config)
    assert data == before


# --- configuration ---

def test_launcher_config_loads_every_key(tmp_path):
    config = cfg.load(support.write_config(tmp_path / "c.json", support.EXAMPLE_LAUNCHER), require_root=False)
    assert config.unit == cfg.Unit(2 * support.GIB, 64, 1)
    assert config.max == cfg.Max(7200, 64 * support.MIB, 512 * support.MIB)
    assert config.ro_mounts == (cfg.Mount("/opt/tools", "/opt/tools"),)
    assert config.accept_piped_core is False


def test_launcher_config_owner_check_refuses_a_file_not_owned_by_root(tmp_path):
    path = support.write_config(tmp_path / "c.json", support.EXAMPLE_LAUNCHER)
    if os.getuid() == 0:
        assert cfg.load(path).image.startswith("sha256:")
        os.chown(path, 1234, -1)
    with pytest.raises(cfg.ConfigError, match="owned by root"):
        cfg.load(path)
    assert cfg.load(path, require_root=False).image.startswith("sha256:")


@pytest.mark.parametrize("mode", [0o664, 0o646, 0o666])
def test_launcher_config_that_is_group_or_world_writable_is_refused(tmp_path, mode):
    path = support.write_config(tmp_path / "c.json", support.EXAMPLE_LAUNCHER, mode)
    with pytest.raises(cfg.ConfigError, match="writable"):
        cfg.load(path, require_root=False)


def test_launcher_config_unknown_or_missing_key_is_refused(tmp_path):
    for data in ({**support.EXAMPLE_LAUNCHER, "extra": 1},
                 {k: v for k, v in support.EXAMPLE_LAUNCHER.items() if k != "docker"},
                 support.launcher_config(unit={"memory_bytes": 1, "processes": 1}),
                 support.launcher_config(max={"seconds": 1, "log_bytes": 1, "scratch_bytes": 1, "x": 1})):
        with pytest.raises(cfg.ConfigError, match="keys"):
            cfg.load(support.write_config(tmp_path / "c.json", data), require_root=False)


@pytest.mark.parametrize("change", [{"image": "sha256:abc"}, {"image": "latest"}, {"slice": "a-b.slice"},
                                    {"slice": "tld"}, {"accept_piped_core": "no"}, {"workload_uid": True},
                                    {"scratch_root": "/tmp/../etc"}, {"docker": "docker"},
                                    {"ro_mounts": [{"source": "/a,b", "target": "/a"}]}, {"ro_mounts": "x"},
                                    {"compose_project": "a b"}, {"max": {"seconds": 1, "log_bytes": 1, "scratch_bytes": 1}}])
def test_launcher_config_invalid_values_are_refused(tmp_path, change):
    with pytest.raises(cfg.ConfigError):
        cfg.load(support.write_config(tmp_path / "c.json", support.launcher_config(**change)), require_root=False)


def test_launcher_config_that_is_not_json_or_a_link_is_refused(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("[1]")
    with pytest.raises(cfg.ConfigError):
        cfg.load(path, require_root=False)
    path.write_text("{")
    with pytest.raises(cfg.ConfigError):
        cfg.load(path, require_root=False)
    real = support.write_config(tmp_path / "real.json", support.EXAMPLE_LAUNCHER)
    link = tmp_path / "link.json"
    link.symlink_to(real)
    with pytest.raises(cfg.ConfigError):
        cfg.load(link, require_root=False)
    with pytest.raises(cfg.ConfigError):
        cfg.load(tmp_path / "missing.json", require_root=False)


CLIENT = {"socket": "/run/runner/launcher.sock", "worktree_root": "/srv/worktrees", "scratch_root": "/tmp",
          "interpreters": ["/usr/bin/python3.11"]}


def test_client_config_loads_and_refuses_unknown_or_missing_keys(tmp_path):
    path = tmp_path / "client.json"
    path.write_text(json.dumps(CLIENT))
    assert cfg.load_client(path).interpreters == ("/usr/bin/python3.11",)
    for data in ({**CLIENT, "extra": 1}, {k: v for k, v in CLIENT.items() if k != "socket"},
                 {**CLIENT, "interpreters": "python3"}, {**CLIENT, "interpreters": ["python3"]}):
        path.write_text(json.dumps(data))
        with pytest.raises(cfg.ConfigError):
            cfg.load_client(path)
