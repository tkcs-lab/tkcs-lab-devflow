#!/usr/bin/env python3
"""Install and launch the tld OpenCode foundation on Linux."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

# The toolkit checkout can also be the project selected for inspection.
sys.dont_write_bytecode = True
from gateway import local_gateway


VERSION = "1.19.6"
ADAPTER = Path(__file__).resolve().parent
TOOLKIT = ADAPTER.parents[1]
CONTRACT_NAME = f"tld-opencode-{VERSION}.json"
MODEL_ID = re.compile(r"ollama/[a-zA-Z0-9][a-zA-Z0-9_.:/-]*")
LOOPBACK = re.compile(r"http://(?:127\.0\.0\.1|\[::1\]):([0-9]{1,5})/openai")


def require_object(value, keys, label):
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise ValueError(f"{label} must contain exactly {', '.join(keys)}")
    return value


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key in model configuration")
    return result


def model_config(path, *, allow_placeholder):
    try:
        config = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid model configuration at line {error.lineno}, column {error.colno}") from None
    require_object(config, ("model", "small_model", "provider"), "model configuration")
    providers = require_object(config["provider"], ("bifrost",), "provider")
    provider = require_object(providers["bifrost"], ("npm", "name", "options", "models"), "provider.bifrost")
    if provider["npm"] != "@ai-sdk/openai-compatible" or provider["name"] != "Bifrost":
        raise ValueError("provider.bifrost must use the bundled Bifrost sample SDK and name")

    options = require_object(provider["options"], ("baseURL",), "provider.bifrost.options")
    url = options["baseURL"]
    address = LOOPBACK.fullmatch(url) if isinstance(url, str) else None
    if address is None or not 1 <= int(address[1]) <= 65535:
        raise ValueError("Bifrost baseURL must be HTTP loopback with an explicit port and /openai path")

    models = provider["models"]
    if not isinstance(models, dict) or len(models) != 1:
        raise ValueError("configure exactly one local Ollama model under provider.bifrost.models")
    model, settings = next(iter(models.items()))
    if not MODEL_ID.fullmatch(model) or any(part in {"", ".", ".."} for part in model.split("/")):
        raise ValueError("Bifrost model must use the ollama/<local-model> form")
    if not allow_placeholder and "REPLACE_WITH_LOCAL_MODEL" in model:
        raise ValueError("replace REPLACE_WITH_LOCAL_MODEL with a tool-capable local Ollama model")
    if settings != {"tool_call": True} or settings["tool_call"] is not True:
        raise ValueError("the local model must declare tool_call: true")
    if any(config[key] != f"bifrost/{model}" for key in ("model", "small_model")):
        raise ValueError("model and small_model must both select the declared Bifrost model")
    return config


def runtime_environment(home):
    # Keep config, auth, cache, state and temporary files outside the target repository.
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_STATE_HOME": str(home / "state"),
        "TMPDIR": str(home),
        "PATH": os.defpath,
        "TERM": os.environ.get("TERM", "xterm-256color"),
        "LANG": "C.UTF-8",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
        "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "npm_config_offline": "true",
    }


def verify_runtime(executable, home, env):
    found = shutil.which(executable)
    if found is None:
        raise ValueError(f"OpenCode {VERSION} is required. Install it or pass --opencode PATH")
    binary = Path(found).absolute()
    result = subprocess.run([binary, "--version"], cwd=home, env=env, capture_output=True, text=True, timeout=15)
    reported = result.stdout.strip()
    if result.returncode or reported != VERSION:
        actual = reported if re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.-]+)?", reported) else "unrecognized version"
        raise ValueError(f"requires OpenCode {VERSION}, but {binary} reported {actual} (exit {result.returncode})")
    return binary


def contract_exists(path, expected):
    if path.is_symlink():
        raise ValueError(f"refusing to use a symlink at {path}")
    if not path.exists():
        return False
    if not path.is_file() or path.read_bytes() != expected:
        raise ValueError(f"existing contract differs at {path}. Keep it as a backup and choose a fresh config root")
    return True


def install(path, expected, dry_run):
    if contract_exists(path, expected):
        print(f"OpenCode {VERSION} contract already installed at {path}")
        return
    if dry_run:
        print(f"Would install OpenCode {VERSION} contract at {path}")
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Publish complete bytes in one operation without replacing an occupied destination.
    with tempfile.NamedTemporaryFile(dir=path.parent) as staging:
        staging.write(expected)
        staging.flush()
        try:
            os.link(staging.name, path)
        except FileExistsError:
            if not contract_exists(path, expected):
                raise
    print(f"OpenCode {VERSION} contract installed at {path}")


def project_snapshot(project, home, env, *, tree="HEAD", preserve_modes=False):
    # OpenCode writes project metadata into a discovered Git directory. Give it only committed text and
    # assets, with no access through checkout symlinks, and keep the original Git metadata out of its view.
    git = shutil.which("git", path=os.defpath)
    if git is None:
        raise ValueError("Git is required on the system PATH to snapshot a committed project")
    snapshot = home / "project"
    snapshot.mkdir()
    with tempfile.TemporaryFile(dir=home) as archive:
        result = subprocess.run([git, "-C", project, "archive", "--format=tar", f"{tree}^{{tree}}"], env=env,
                                stdout=archive, stderr=subprocess.PIPE, timeout=120)
        if result.returncode:
            raise ValueError("--project must be a Git checkout with an archivable HEAD commit")
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r|") as files:
            for entry in files:
                path = Path(entry.name)
                if path.is_absolute() or any(part in {"..", ".git"} for part in path.parts):
                    raise ValueError("unexpected path in project archive")
                if not entry.isfile() or path.name.endswith(".env") or ".env." in path.name:
                    continue
                target = snapshot / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with files.extractfile(entry) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                if preserve_modes:
                    target.chmod(0o755 if entry.mode & 0o111 else 0o644)
    return snapshot


def allow_installed_search(home, env):
    executable = shutil.which("rg")
    if executable is None:
        raise ValueError("install ripgrep (rg) before starting OpenCode")
    directory = home / "bin"
    directory.mkdir()
    (directory / "rg").symlink_to(Path(executable).resolve(strict=True))
    env["PATH"] = os.pathsep.join((str(directory), os.defpath))


def session_config(expected, models):
    config = json.loads(expected)
    config.update(models)
    config["instructions"] = [str(TOOLKIT / "playbooks/policies/untrusted-text.md")]
    config["skills"] = {"paths": [str(ADAPTER / "skills")]}
    references = ("playbooks/*", "roles/*", "checklists/*", "docs/architecture/*")
    config["permission"]["external_directory"] = {
        "*": "deny",
        **{str(TOOLKIT / reference): "allow" for reference in references},
    }
    return json.dumps(config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default_root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "tld-opencode"
    parser.add_argument("--config-root", type=Path, default=default_root)
    parser.add_argument("--opencode", default="opencode", metavar="PATH")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install", help="install the versioned permission contract")
    setup.add_argument("--dry-run", action="store_true")
    for name in ("check", "launch"):
        command = commands.add_parser(name, help="inspect resolved config or open an attended Plan session")
        command.add_argument("--model-config", type=Path, help="operator model JSON (default: model.json in config root)")
        command.add_argument("--project", type=Path, default=Path.cwd())
    commands.choices["check"].add_argument("--agent", choices=("plan", "build"))
    args = parser.parse_args()

    if sys.platform != "linux":
        parser.exit(1, "tld OpenCode: this installer supports Linux only\n")
    root = args.config_root.expanduser().absolute()
    path = root / CONTRACT_NAME
    try:
        expected = (ADAPTER / "permissions.json").read_bytes()
        with tempfile.TemporaryDirectory(prefix="tld-opencode-", dir="/tmp") as scratch:
            home = Path(scratch)
            env = runtime_environment(home)
            binary = verify_runtime(args.opencode, home, env)
            if args.command == "install":
                install(path, expected, args.dry_run)
                return 0

            if not contract_exists(path, expected):
                raise ValueError(f"contract missing at {path}. Run install first")
            # This release loads system-managed settings after the adapter's inline configuration.
            if any(os.path.lexists(Path("/etc/opencode") / name) for name in ("opencode.json", "opencode.jsonc")):
                raise ValueError("system-managed OpenCode settings in /etc/opencode can override the read-only contract")
            if not os.access("/bin/false", os.X_OK):
                raise ValueError("/bin/false must be available to disable the native interactive shell")
            project = args.project.expanduser().resolve(strict=True)
            if not project.is_dir():
                raise ValueError("--project must be a directory")
            models = model_config(args.model_config or root / "model.json", allow_placeholder=args.command == "check")
            allow_installed_search(home, env)
            snapshot = project_snapshot(project, home, env)
            env["GIT_DIR"] = str(home / "git-disabled")
            if args.command == "check":
                env["OPENCODE_CONFIG_CONTENT"] = session_config(expected, models)
                target = ["agent", args.agent] if args.agent else ["config"]
                return subprocess.call([binary, "--pure", "debug", *target], cwd=snapshot, env=env)
            options = models["provider"]["bifrost"]["options"]
            upstream = urlsplit(options["baseURL"])
            with local_gateway(upstream.hostname, upstream.port) as base_url:
                options["baseURL"] = base_url
                env["OPENCODE_CONFIG_CONTENT"] = session_config(expected, models)
                return subprocess.call([binary, "--pure", "--agent", "plan", str(snapshot)], cwd=home, env=env)
    except (OSError, ValueError, tarfile.TarError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"tld OpenCode: {error}\n")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
