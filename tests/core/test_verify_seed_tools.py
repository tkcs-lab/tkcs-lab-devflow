"""The verification seed scripts and the check command (plan 150, section 3.2). No network: stubs and a tiny wheel."""
import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools" / "verify-seed"
PYTHON3 = sys.executable


def run(argv, cwd, env=None, check=True):
    done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    if check:
        assert done.returncode == 0, done.stdout + done.stderr
    return done


def git(where, *args):
    return subprocess.check_output(["git", "-C", str(where), *args], text=True).strip()


def closed_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def tiny_wheel(directory, name="tinypkg", version="1.0"):
    """A pure Python wheel written by hand, so that no build backend and no network is needed."""
    directory.mkdir(parents=True, exist_ok=True)
    dist = f"{name}-{version}.dist-info"
    files = {
        f"{name}.py": "VALUE = 7\n",
        f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{dist}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = "".join(
        f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b'=').decode()},"
        f"{len(text.encode())}\n" for path, text in files.items()) + f"{dist}/RECORD,,\n"
    files[f"{dist}/RECORD"] = record
    target = directory / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(target, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
    return target


def hostile_env(tmp, **extra):
    """Proxies point at a closed port: any attempt to reach an index fails instead of succeeding."""
    proxy = f"http://127.0.0.1:{closed_port()}"
    env = {"PATH": f"{Path(PYTHON3).parent}:/usr/bin:/bin", "HOME": str(tmp / "home"), "LANG": "C.UTF-8",
           "HTTPS_PROXY": proxy, "HTTP_PROXY": proxy, "https_proxy": proxy, "http_proxy": proxy,
           "PIP_RETRIES": "0", "PIP_TIMEOUT": "2", "PIP_DISABLE_PIP_VERSION_CHECK": "1", **extra}
    (tmp / "home").mkdir(exist_ok=True)
    return env


def make_tree(path, requirements="tinypkg==1.0\n", ignore=".venv/\n"):
    path.mkdir(parents=True)
    (path / "tests").mkdir()
    if requirements is not None:
        (path / "tests" / "requirements.txt").write_text(requirements)
    if ignore is not None:
        (path / ".gitignore").write_text(ignore)
    run(["git", "init", "-q", "-b", "main"], path)
    return path


def make_seed(tmp):
    seed = tmp / "seed"
    (seed / "bin").mkdir(parents=True)
    for name in ("prepare-repo", "prepare-env"):
        shutil.copy(TOOLS / name, seed / "bin" / name)
    tiny_wheel(seed / "wheels")
    (seed / "cache").mkdir()
    (seed / "base").mkdir()
    return seed


@pytest.fixture
def tmp(tmp_path):
    return tmp_path


# -- the scripts --------------------------------------------------------------------------------------------------


def test_verify_seed_tools_scripts_are_posix_sh_executables_with_set_eu():
    for name in ("build", "prepare-repo", "prepare-env"):
        path = TOOLS / name
        assert os.access(path, os.X_OK) and (path.stat().st_mode & 0o777) == 0o755
        lines = path.read_text().splitlines()
        assert lines[0] == "#!/bin/sh" and "set -eu" in lines
        text = path.read_text()
        assert "bash" not in text and "nohup" not in text and "&\n" not in text.replace("&&\n", "")


@pytest.mark.slow
def test_verify_seed_tools_prepare_env_installs_a_wheel_offline_and_writes_pip_conf(tmp):
    seed = make_seed(tmp)
    tree = make_tree(tmp / "tree")
    env = hostile_env(tmp, TLD_VERIFY_SEED=str(seed))
    run([str(seed / "bin" / "prepare-env")], tree, env)
    conf = (tree / ".venv" / "pip.conf").read_text()
    assert "no-index = true" in conf and f"find-links = {tree.resolve()}/.venv/seed/wheels" in conf
    assert (tree / ".venv" / "seed" / "wheels" / "tinypkg-1.0-py3-none-any.whl").is_file()
    run([str(tree / ".venv/bin/python"), "-c", "import tinypkg; assert tinypkg.VALUE == 7"], tree)
    # the trusted command of the profile then works with no variable and with proxies to a closed port
    plain = {k: v for k, v in hostile_env(tmp).items() if not k.startswith("PIP_")}
    command = ("python3 -m venv --upgrade-deps .venv && .venv/bin/python -m pip install -q -r tests/requirements.txt "
               "&& .venv/bin/python -c 'import tinypkg'")
    run(["/bin/sh", "-ec", command], tree, plain)
    # without pip.conf the same command needs the index and fails
    (tree / ".venv" / "pip.conf").unlink()
    (tree / "tests" / "requirements.txt").write_text("tinypkg==1.0\nothers==2.0\n")
    failed = run(["/bin/sh", "-ec", command], tree, plain, check=False)
    assert failed.returncode != 0


@pytest.mark.slow
def test_verify_seed_tools_prepare_env_needs_the_wheel_not_only_the_pin(tmp):
    seed = make_seed(tmp)
    tree = make_tree(tmp / "tree", requirements="tinypkg==1.0\n")
    plain = {k: v for k, v in hostile_env(tmp).items() if not k.startswith("PIP_")}
    plain["PIP_RETRIES"], plain["PIP_TIMEOUT"] = "0", "2"
    # the wheel is available only through pip.conf: removing it makes the same install fail
    run([str(seed / "bin" / "prepare-env")], tree, {**plain, "TLD_VERIFY_SEED": str(seed)})
    (tree / ".venv" / "pip.conf").unlink()
    (tree / ".venv" / "seed" / "wheels" / "tinypkg-1.0-py3-none-any.whl").unlink()
    done = run([str(tree / ".venv/bin/python"), "-m", "pip", "install", "-q", "--force-reinstall", "-r",
                "tests/requirements.txt"], tree, plain, check=False)
    assert done.returncode != 0


def test_verify_seed_tools_prepare_env_fails_when_venv_is_not_ignored(tmp):
    seed = make_seed(tmp)
    tree = make_tree(tmp / "tree", ignore=None)
    done = run([str(seed / "bin" / "prepare-env")], tree, hostile_env(tmp, TLD_VERIFY_SEED=str(seed)), check=False)
    assert done.returncode != 0 and ".venv is not ignored" in done.stderr
    assert not (tree / ".venv").exists()


@pytest.mark.slow
def test_verify_seed_tools_prepare_env_fails_when_a_wheel_is_missing(tmp):
    seed = make_seed(tmp)
    (seed / "wheels" / "tinypkg-1.0-py3-none-any.whl").unlink()
    tree = make_tree(tmp / "tree")
    env = hostile_env(tmp, TLD_VERIFY_SEED=str(seed))
    done = run([str(seed / "bin" / "prepare-env")], tree, env, check=False)
    assert done.returncode != 0
    shutil.rmtree(seed / "wheels")
    shutil.rmtree(tree / ".venv")
    done = run([str(seed / "bin" / "prepare-env")], tree, env, check=False)
    assert done.returncode != 0 and "wheels" in done.stderr
    done = run([str(seed / "bin" / "prepare-env")], tree, {**env, "TLD_VERIFY_SEED": ""}, check=False)
    assert done.returncode != 0 and "TLD_VERIFY_SEED" in done.stderr


@pytest.mark.parametrize("line", ["evil @ http://127.0.0.1:1/evil-1.0-py3-none-any.whl", "--find-links http://x/",
                                  "-r other.txt", "./local", "evil --hash=sha256:00", "a==1 ; python_version>'2' @ x"])
def test_verify_seed_tools_prepare_env_refuses_requirements_that_are_not_plain(tmp, line):
    seed = make_seed(tmp)
    tree = make_tree(tmp / "tree", requirements=f"tinypkg==1.0\n# comment\n\n{line}\n")
    done = run([str(seed / "bin" / "prepare-env")], tree, hostile_env(tmp, TLD_VERIFY_SEED=str(seed)), check=False)
    assert done.returncode != 0 and "plain name and version" in done.stderr
    assert not (tree / ".venv").exists()


@pytest.mark.parametrize("text", [
    "# note\revil @ http://127.0.0.1:1/evil-1.0-py3-none-any.whl\n",
    "# note\r--find-links http://127.0.0.1:1/\nevil==1.0\n",
    "# note\fevil @ http://127.0.0.1:1/x.whl\n",
    "evil-1.0-py3-none-any.whl\n", "foo#/\n", "evil.zip[x]\n", "nul\n", "a ; -e x\n", "# coding: utf-7\n# x+AAo-evil\n", "evil==1.0.zip\n", "evil==1.0.tar.gz\n"])
def test_verify_seed_tools_prepare_env_never_lets_pip_read_a_hidden_or_local_requirement(tmp, text):
    seed = make_seed(tmp)
    tree = make_tree(tmp / "tree", requirements=text.encode().decode())
    (tree / "tests" / "requirements.txt").write_bytes(b"tinypkg==1.0\n" + text.encode())
    if "nul" in text:
        (tree / "tests" / "requirements.txt").write_bytes(b"--trusted-host a\0b\nevil @ http://127.0.0.1:1/x.whl\n")
    (tree / "evil-1.0-py3-none-any.whl").write_bytes(b"not a wheel")
    (tree / "evil==1.0.zip").write_bytes(b"x")
    (tree / "foo#").mkdir()
    (tree / "foo#" / "setup.py").write_text("raise SystemExit('ran')\n")
    done = run([str(seed / "bin" / "prepare-env")], tree, hostile_env(tmp, TLD_VERIFY_SEED=str(seed)), check=False)
    assert done.returncode != 0 and "plain name and version" in done.stderr and not (tree / ".venv").exists()


@pytest.mark.slow
def test_verify_seed_tools_prepare_env_accepts_extras_markers_and_comments(tmp):
    seed = make_seed(tmp)
    tree = make_tree(tmp / "tree", requirements="# pins\ntinypkg[x]>=1.0,<2 ; python_version >= '3'  # note\n")
    run([str(seed / "bin" / "prepare-env")], tree, hostile_env(tmp, TLD_VERIFY_SEED=str(seed)))


@pytest.mark.slow
def test_verify_seed_tools_prepare_env_refuses_an_existing_venv_and_ignores_shadowing_modules(tmp):
    seed = make_seed(tmp)
    tree = make_tree(tmp / "tree")
    (tree / "venv.py").write_text("raise SystemExit('shadowed')\n")
    (tree / ".venv").mkdir()
    env = hostile_env(tmp, TLD_VERIFY_SEED=str(seed))
    done = run([str(seed / "bin" / "prepare-env")], tree, env, check=False)
    assert done.returncode != 0 and "exists already" in done.stderr
    (tree / ".venv").rmdir()
    (tree / ".venv").symlink_to(tmp)
    assert run([str(seed / "bin" / "prepare-env")], tree, env, check=False).returncode != 0
    (tree / ".venv").unlink()
    run([str(seed / "bin" / "prepare-env")], tree, env)  # venv.py in the tree did not run


def test_verify_seed_tools_prepare_env_does_nothing_without_requirements(tmp):
    seed = make_seed(tmp)
    tree = make_tree(tmp / "tree", requirements=None)
    run([str(seed / "bin" / "prepare-env")], tree, {"PATH": "/usr/bin:/bin"})  # not even TLD_VERIFY_SEED
    assert sorted(p.name for p in tree.iterdir()) == [".git", ".gitignore", "tests"]


def test_verify_seed_tools_prepare_repo_commits_ignored_tracked_files_and_copies_base(tmp):
    seed = make_seed(tmp)
    (seed / "base" / "k.yaml").write_text("a: 1\n")
    (seed / "base" / "k.json").write_text("{}")
    tree = tmp / "tree"
    tree.mkdir()
    (tree / ".gitignore").write_text("kept.txt\nbuild/\n")
    (tree / "kept.txt").write_text("tracked although ignored\n")
    (tree / "build").mkdir()
    (tree / "build" / "x").write_text("x")
    (tree / "plain.txt").write_text("plain\n")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp), "TLD_VERIFY_SEED": str(seed), "GIT_ALLOW_PROTOCOL": "file"}
    run([str(seed / "bin" / "prepare-repo")], tree, env)
    assert git(tree, "rev-list", "--count", "HEAD") == "1"
    assert git(tree, "branch", "--show-current") == "main"
    assert git(tree, "log", "-1", "--format=%an <%ae>") == "tld-verify <tld-verify@localhost.invalid>"
    assert set(git(tree, "ls-files").split()) == {".gitignore", "build/x", "kept.txt", "plain.txt"}
    assert git(tree, "status", "--porcelain") == ""
    assert (tree / ".git" / "tld" / "base" / "k.yaml").read_text() == "a: 1\n"
    assert (tree / ".git" / "tld" / "base" / "k.json").read_text() == "{}"
    again = run([str(seed / "bin" / "prepare-repo")], tree, env, check=False)
    assert again.returncode != 0 and "Git repository already" in again.stderr
    missing = run([str(seed / "bin" / "prepare-repo")], tmp, {**env, "TLD_VERIFY_SEED": str(tmp / "none")}, check=False)
    assert missing.returncode != 0 and "TLD_VERIFY_SEED" in missing.stderr


# -- build with stubs ---------------------------------------------------------------------------------------------

STUB_PYTHON = """#!/bin/sh
echo "python3 $*" >> "$STUB_LOG"
case " $* " in
*" -m pip download "*)
    dest=""; req=""; names=""
    while [ $# -gt 0 ]; do
        case $1 in
        -d) dest=$2; shift ;;
        -r) req=$2; shift ;;
        -m) shift ;;
        download|-q|--only-binary=:all:) ;;
        *) names="$names $1" ;;
        esac
        shift
    done
    for name in $(sed 's/[=<>].*//' "$req") $(for n in $names; do echo "${n%%[=<>]*}"; done); do
        : > "$dest/$name-1.0-py3-none-any.whl"
    done
    exit 0 ;;
esac
exec "$REAL_PYTHON" "$@"
"""
STUB_TLD = """#!/bin/sh
echo "tld $*" >> "$STUB_LOG"
case "$*" in
"ops spec validate")
    mkdir -p "$TLD_CACHE_DIR/openspec/1.0/node_modules/.bin" "$TLD_CACHE_DIR/openspec/1.0/node_modules/pkg"
    echo module > "$TLD_CACHE_DIR/openspec/1.0/node_modules/pkg/index.js"
    ln -s ../pkg/index.js "$TLD_CACHE_DIR/openspec/1.0/node_modules/.bin/openspec" ;;
"profile base fetch")
    common=$(git rev-parse --path-format=absolute --git-common-dir)
    mkdir -p "$common/tld/base/objects.git"
    echo "a: 1" > "$common/tld/base/key.yaml"; echo "{}" > "$common/tld/base/key.json" ;;
*) echo "unexpected tld call: $*" >&2; exit 9 ;;
esac
"""
STUB_NPM = "#!/bin/sh\necho \"npm $*\" >> \"$STUB_LOG\"\n"


def test_verify_seed_tools_build_makes_the_layout_with_stubs_and_prints_the_digest(tmp):
    checkout = tmp / "checkout"
    shutil.copytree(TOOLS, checkout / "tools" / "verify-seed")
    (checkout / "src").symlink_to(ROOT / "src")
    (checkout / "tests").mkdir()
    (checkout / "tests" / "requirements.txt").write_text("alpha==1.2\nbeta>=2\n")
    run(["git", "init", "-q", "-b", "main"], checkout)
    stubs = tmp / "stubs"
    stubs.mkdir()
    for name, text in (("python3", STUB_PYTHON), ("tld", STUB_TLD), ("npm", STUB_NPM)):
        (stubs / name).write_text(text)
        (stubs / name).chmod(0o755)
    log = tmp / "stub.log"
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(tmp), "STUB_LOG": str(log), "REAL_PYTHON": PYTHON3}
    out = tmp / "out"
    done = run([str(checkout / "tools" / "verify-seed" / "build"), str(out)], tmp, env)
    names = sorted(p.name for p in (out / "wheels").iterdir())
    assert names == ["alpha-1.0-py3-none-any.whl", "beta-1.0-py3-none-any.whl", "pip-1.0-py3-none-any.whl",
                     "setuptools-1.0-py3-none-any.whl"]
    for name in ("prepare-repo", "prepare-env"):
        assert (out / "bin" / name).read_bytes() == (TOOLS / name).read_bytes()
        assert (out / "bin" / name).stat().st_mode & 0o777 == 0o755
    assert (out / "base" / "key.yaml").is_file() and (out / "base" / "key.json").is_file()
    assert not (out / "base" / "objects.git").exists()
    assert (out / "cache" / "openspec" / "1.0" / "node_modules" / "pkg" / "index.js").is_file()
    assert not (out / "cache" / "openspec" / "1.0" / "node_modules" / ".bin").exists()
    assert not [p for p in out.rglob("*") if p.is_symlink()]
    digest = done.stdout.strip().splitlines()[-1]
    assert len(digest) == 64
    expected = run([PYTHON3, "-m", "tld.workers.verify_seed", "digest", str(out)], tmp,
                   {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src")}).stdout.strip()
    assert digest == expected
    calls = log.read_text()
    assert "pip download" in calls and " pip==26.3.1 setuptools==84.2.1" in calls and "tests/requirements.txt" in calls
    assert "tld ops spec validate" in calls and "tld profile base fetch" in calls
    # built without a trusted hash manifest: said on stderr and in the seed, never silently
    assert "no trusted hash manifest" in done.stderr
    assert (out / "PROVENANCE").read_text().startswith("not hash-checked")
    # a second build into a used directory is refused and changes nothing
    again = run([str(checkout / "tools" / "verify-seed" / "build"), str(out)], tmp, env, check=False)
    assert again.returncode == 1 and "not an empty directory" in again.stderr
    assert run([str(checkout / "tools" / "verify-seed" / "build")], tmp, env, check=False).returncode == 2


def hashed_checkout(tmp, requirements):
    checkout = tmp / "checkout"
    shutil.copytree(TOOLS, checkout / "tools" / "verify-seed")
    (checkout / "src").symlink_to(ROOT / "src")
    (checkout / "tests").mkdir()
    (checkout / "tests" / "requirements.txt").write_text(requirements)
    run(["git", "init", "-q", "-b", "main"], checkout)
    stubs = tmp / "stubs"
    stubs.mkdir()
    for name, text in (("tld", STUB_TLD), ("npm", STUB_NPM)):
        (stubs / name).write_text(text)
        (stubs / name).chmod(0o755)
    index = tmp / "index"  # a local index: pip itself checks the hashes, offline
    wheels = {name: tiny_wheel(index, name, version) for name, version in
              (("alpha", "1.0"), ("pip", "26.3.1"), ("setuptools", "84.2.1"))}
    env = {"PATH": f"{stubs}:{Path(PYTHON3).parent}:/usr/bin:/bin", "HOME": str(tmp), "STUB_LOG": str(tmp / "log"),
           "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(index), "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    return checkout, wheels, env


def manifest(path, wheels, **override):
    lines = []
    for name, wheel in wheels.items():
        version = wheel.name.split("-")[1]
        sha = override.get(name, hashlib.sha256(wheel.read_bytes()).hexdigest())
        if sha is not None:
            lines.append(f"{name}=={version} --hash=sha256:{sha}\n")
    path.write_text("".join(lines))
    return path


@pytest.mark.skipif(subprocess.run([PYTHON3, "-m", "pip", "--version"], capture_output=True).returncode != 0,
                    reason="python3 has no pip")
def test_verify_seed_tools_build_with_a_trusted_hash_manifest_checks_every_wheel(tmp):
    checkout, wheels, env = hashed_checkout(tmp, "alpha==1.0\n")
    build = str(checkout / "tools" / "verify-seed" / "build")
    trusted = manifest(tmp / "hashes.txt", wheels)
    done = run([build, "--hashes", str(trusted), str(tmp / "out")], tmp, env)
    assert sorted(p.name for p in (tmp / "out" / "wheels").iterdir()) == sorted(w.name for w in wheels.values())
    provenance = (tmp / "out" / "PROVENANCE").read_text()
    assert provenance.startswith("hash-checked") and hashlib.sha256(trusted.read_bytes()).hexdigest() in provenance
    assert len(done.stdout.strip().splitlines()[-1]) == 64
    # a wrong hash, a manifest without setuptools, and a requirement the manifest does not cover all fail closed
    cases = [(manifest(tmp / "bad.txt", wheels, alpha="0" * 64), "alpha==1.0\n"),
             (manifest(tmp / "short.txt", wheels, setuptools=None), "alpha==1.0\n"),
             (trusted, "alpha==1.0\nbeta==2.0\n")]
    for number, (given, requirements) in enumerate(cases):
        (checkout / "tests" / "requirements.txt").write_text(requirements)
        failed = run([build, "--hashes", str(given), str(tmp / f"out{number}")], tmp, env, check=False)
        assert failed.returncode != 0, (number, failed.stdout, failed.stderr)
        assert not any(len(line) == 64 for line in failed.stdout.split()), number


# -- the check command --------------------------------------------------------------------------------------------


@pytest.mark.slow
def test_verify_seed_tools_check_runs_two_commands_each_in_its_own_prepared_tree(tmp):
    seed = make_seed(tmp)
    project = tmp / "project"
    project.mkdir()
    run(["git", "init", "-q", "-b", "main"], project)
    run(["git", "config", "user.name", "Fixture"], project)
    run(["git", "config", "user.email", "fixture@example.invalid"], project)
    (project / ".gitignore").write_text(".venv/\n")
    (project / "tests").mkdir()
    (project / "tests" / "requirements.txt").write_text("tinypkg==1.0\n")
    (project / ".tld").mkdir()
    creates = ("python3 -m venv --upgrade-deps .venv && .venv/bin/python -m pip install -q -r tests/requirements.txt "
               "&& .venv/bin/python -c 'import tinypkg' && git rev-parse --verify HEAD")
    uses = ".venv/bin/python -c 'import tinypkg' && git status --porcelain --untracked-files=no"
    (project / ".tld" / "toolkit.yaml").write_text(json.dumps({
        "docs": {"must_read": []}, "git": {"main_branch": "main", "branch_pattern": "<type>/<kebab-case>"},
        "verify": {"fast": [creates], "dod": [uses, {"run": "test ! -e .venv/other", "cwd": "."}]}, "stacks": []}))
    run(["git", "add", "-A"], project)
    run(["git", "commit", "-qm", "base"], project)
    commit = git(project, "rev-parse", "HEAD")
    sha = run([PYTHON3, "-m", "tld.workers.verify_seed", "digest", str(seed)], tmp,
              {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src")}).stdout.strip()
    config = {"version": 1, "server": "http://127.0.0.1:1", "executable": "/bin/true", "opencode_version": "2.6.4",
              "models": dict.fromkeys(("fast", "standard", "strong"), "m/x"), "local_models": ["m/x"],
              "agents": {"implement": "i", "review": "r"}, "worktree_root": str(tmp / "trees"),
              "assets_dir": str(tmp / "assets"), "verify_path": f"{Path(PYTHON3).parent}:/usr/bin:/bin",
              "deadline_seconds": 120, "stall_seconds": 120, "verify_seconds": 240,
              "verify_seed": str(seed), "verify_seed_sha256": sha,
              "runner": str(ROOT / "tests" / "fixtures" / "opencode-native" / "runner")}
    config_path = tmp / "native.json"
    config_path.write_text(json.dumps(config))
    env = hostile_env(tmp, PYTHONPATH=str(ROOT / "src"))
    done = run([sys.executable, "-m", "tld.workers.verify_seed", "check", "--native-config", str(config_path),
                "--project", str(project), "--commit", commit], tmp, env, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert [line.split(":")[0] for line in lines] == ["ok fast", "ok dod", "ok dod"]
    # a seed whose digest differs from the pinned one stops the check with exit 1
    (tmp / "native.json").write_text(json.dumps({**config, "verify_seed_sha256": "0" * 64}))
    bad = run([sys.executable, "-m", "tld.workers.verify_seed", "check", "--native-config", str(config_path),
               "--project", str(project), "--commit", commit], tmp, env, check=False)
    assert bad.returncode == 1 and "digest differs" in bad.stderr
    usage = run([sys.executable, "-m", "tld.workers.verify_seed", "check"], tmp, env, check=False)
    assert usage.returncode == 2 and "usage" in usage.stderr


def test_verify_seed_check_withholds_a_credential_in_the_stderr_of_a_failed_command(tmp, monkeypatch, capsys):
    seed = make_seed(tmp)
    project = tmp / "project"
    project.mkdir()
    run(["git", "init", "-q", "-b", "main"], project)
    run(["git", "config", "user.name", "Fixture"], project)
    run(["git", "config", "user.email", "fixture@example.invalid"], project)
    (project / ".tld").mkdir()
    failing = "false"
    (project / ".tld" / "toolkit.yaml").write_text(json.dumps({
        "docs": {"must_read": []}, "git": {"main_branch": "main", "branch_pattern": "<type>/<kebab-case>"},
        "verify": {"fast": [failing], "dod": [failing]}, "stacks": []}))
    run(["git", "add", "-A"], project)
    run(["git", "commit", "-qm", "base"], project)
    commit = git(project, "rev-parse", "HEAD")
    sha = run([PYTHON3, "-m", "tld.workers.verify_seed", "digest", str(seed)], tmp,
              {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src")}).stdout.strip()
    config = {"version": 1, "server": "http://127.0.0.1:1", "executable": "/bin/true", "opencode_version": "2.6.4",
              "models": dict.fromkeys(("fast", "standard", "strong"), "m/x"), "local_models": ["m/x"],
              "agents": {"implement": "i", "review": "r"}, "worktree_root": str(tmp / "trees"),
              "assets_dir": str(tmp / "assets"), "verify_path": f"{Path(PYTHON3).parent}:/usr/bin:/bin",
              "deadline_seconds": 120, "stall_seconds": 120, "verify_seconds": 240,
              "verify_seed": str(seed), "verify_seed_sha256": sha,
              "runner": str(ROOT / "tests" / "fixtures" / "opencode-native" / "runner")}
    (tmp / "native.json").write_text(json.dumps(config))
    from types import SimpleNamespace

    from tld.workers import native, verify_seed
    from tld.workers.process import Exit, State
    stderr = b"db_password:\nhunter2passX9\n"  # a credential-looking assignment that only shows once lines are joined

    class Controller(native.NativeController):
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def verify_commands(self, sha, gate, rows):
            return [SimpleNamespace(command="x", exit=Exit(State.FAILED, 3, b"", stderr))]

    monkeypatch.setattr(native, "NativeController", Controller)
    assert verify_seed.check(str(tmp / "native.json"), str(project), commit) == 1
    seen = capsys.readouterr()
    assert seen.out.startswith("FAILED fast:") and "hunter2" not in seen.out + seen.err
    assert "output withheld: it may hold a credential" in seen.err


def test_verify_seed_check_reports_a_runner_failure(tmp, capsys):
    from tld.workers import verify_seed

    seed = make_seed(tmp)
    project = tmp / "project"
    project.mkdir()
    run(["git", "init", "-q", "-b", "main"], project)
    run(["git", "config", "user.name", "Fixture"], project)
    run(["git", "config", "user.email", "fixture@example.invalid"], project)
    (project / ".tld").mkdir()
    (project / ".tld" / "toolkit.yaml").write_text(json.dumps({
        "docs": {"must_read": []}, "git": {"main_branch": "main", "branch_pattern": "<type>/<kebab-case>"},
        "verify": {"fast": ["true"], "dod": ["true"]}, "stacks": []}))
    run(["git", "add", "-A"], project)
    run(["git", "commit", "-qm", "base"], project)
    commit = git(project, "rev-parse", "HEAD")
    runner = tmp / "failing-runner"
    runner.write_text("#!/bin/sh\nexit 197\n")
    runner.chmod(0o700)
    config = {"version": 1, "server": "http://127.0.0.1:1", "executable": "/bin/true", "opencode_version": "2.6.4",
              "models": dict.fromkeys(("fast", "standard", "strong"), "m/x"), "local_models": ["m/x"],
              "agents": {"implement": "i", "review": "r"}, "worktree_root": str(tmp / "trees"),
              "assets_dir": str(tmp / "assets"), "verify_path": "/usr/bin:/bin", "deadline_seconds": 120,
              "stall_seconds": 120, "verify_seconds": 240, "verify_seed": str(seed),
              "verify_seed_sha256": verify_seed.digest(seed), "runner": str(runner)}
    (tmp / "native.json").write_text(json.dumps(config))
    code = verify_seed.main(["check", "--native-config", str(tmp / "native.json"), "--project", str(project),
                             "--commit", commit])
    seen = capsys.readouterr()
    assert code == 1
    assert "verify_seed: " in seen.err and "status 197" in seen.err
    assert not [line for line in seen.out.splitlines() if line.startswith("ok")]
