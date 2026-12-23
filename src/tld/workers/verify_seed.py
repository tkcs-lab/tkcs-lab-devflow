"""The offline verification seed (plan 150, section 3.2): a pinned directory copied for every verification command.

Layout: `bin/prepare-repo`, `bin/prepare-env`, `wheels/`, `cache/`, `base/`. Command line: `digest <dir>` and
`check --native-config <file> --project <checkout> --commit <sha>`.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import stat
import sys
import tempfile
from pathlib import Path

from tld.workers.repository import Blocked, NeedsHuman

MISMATCH = "verify seed: digest differs from verify_seed_sha256"


def _files(root):
    """Every regular file as (relative path, mode 0o755|0o644, absolute path); a link or special file raises Blocked."""
    found = []

    def walk(directory, prefix):
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                relative = f"{prefix}{entry.name}"
                if stat.S_ISDIR(info.st_mode):
                    walk(entry.path, relative + "/")
                elif stat.S_ISREG(info.st_mode):
                    found.append((relative, 0o755 if info.st_mode & stat.S_IXUSR else 0o644, entry.path))
                else:
                    raise Blocked(f"verify seed: {relative} is a link or special file")

    if not stat.S_ISDIR(os.lstat(root).st_mode):
        raise Blocked("verify seed: not a directory")
    walk(root, "")
    return sorted(found)


def _sha(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise Blocked("verify seed: a file changed while it was read")
        digest = hashlib.sha256()
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def digest(path) -> str:
    """SHA-256 over sorted lines `<relpath>\\0<755|644>\\0<sha256>\\n` of every regular file."""
    total = hashlib.sha256()
    for relative, mode, absolute in _files(path):
        total.update(f"{relative}\0{mode:o}\0{_sha(absolute)}\n".encode())
    return total.hexdigest()


def copy(source, target, expected) -> None:
    """Copy `source` to the new directory `target`, writable by the controller, and compare its digest."""
    target = Path(target)
    files = _files(source)
    target.mkdir(mode=0o700)
    for relative, mode, absolute in files:
        destination = target / relative
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(absolute, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise Blocked(f"verify seed: {relative} is a link or special file")
            out = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(out, "wb") as sink:
                while chunk := handle.read(1 << 20):
                    sink.write(chunk)
        os.chmod(destination, mode)
    if digest(target) != expected:
        raise NeedsHuman(MISMATCH)


def check(config_path, project, commit) -> int:
    """Run every `verify.fast` and `verify.dod` command of the project's resolved profile through the seeded native
    controller; print one line per command. 0 when all pass, 1 otherwise."""
    # Imported here: the digest command line needs none of them.
    from tld.profile import resolve as rs
    from tld.profile.validate import DEFAULT_PROFILE
    from tld.workers import native_config
    from tld.workers.native import NativeController
    from tld.workers.process import State
    from tld.workers.repository import Repository

    project = Path(project).resolve(strict=True)
    resolved = rs.load(project / DEFAULT_PROFILE, root=project)  # as `tld profile validate --resolved` does
    for warning in resolved.warnings:
        print(f"toolkit.yaml: warning: {warning}", file=sys.stderr)
    if resolved.errors:
        for error in resolved.errors:
            print(f"toolkit.yaml: {error}", file=sys.stderr)
        return 1
    profile = resolved.profile
    failed = False
    ran = 0
    with tempfile.TemporaryDirectory(prefix="tld-verify-check-") as scratch:
        config = native_config.load(Path(config_path), project=project, state=Path(scratch))
        if config.verify_seed is None:
            raise Blocked("native config: verify_seed is not set")
        repo = Repository(project, profile)
        sha = repo.git("rev-parse", "--verify", f"{commit}^{{commit}}").decode().strip()
        with NativeController(repo, config, state=Path(scratch), run_id="check", parallelism=1,
                              feature="check") as controller:
            for gate in ("fast", "dod"):
                rows = profile.get("verify", {}).get(gate) or []
                if not rows:
                    continue
                for item in controller.verify_commands(sha, gate, rows):
                    ran += 1
                    done = item.exit.state == State.COMPLETED
                    failed = failed or not done
                    code = "" if item.exit.code is None else f" exit {item.exit.code}"
                    print(f"{'ok' if done else 'FAILED'} {gate}: {item.command} ({item.exit.state.value}{code})")
                    if not done:
                        tail = " ".join(item.exit.stderr.decode("utf-8", "replace")[-300:].split())
                        tail = "".join(c for c in tail if c.isprintable())
                        print(f"  {item.exit.reason or tail}", file=sys.stderr)
    if not ran:
        raise Blocked("the resolved profile has no verify.fast or verify.dod command")
    return 1 if failed else 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="python -m tld.workers.verify_seed", exit_on_error=False)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("digest").add_argument("directory")
    run = sub.add_parser("check")
    run.add_argument("--native-config", required=True)
    run.add_argument("--project", required=True)
    run.add_argument("--commit", required=True)
    try:
        args = parser.parse_args(argv)
    except (SystemExit, argparse.ArgumentError):
        print("usage: python -m tld.workers.verify_seed digest <dir> | check --native-config <file> "
              "--project <checkout> --commit <sha>", file=sys.stderr)
        return 2
    try:
        if args.command == "digest":
            print(digest(args.directory))
            return 0
        return check(args.native_config, args.project, args.commit)
    except (Blocked, OSError) as error:
        print(f"verify_seed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
