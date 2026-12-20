"""tld install opencode apply | check | remove: the native, namespaced OpenCode assets in a configuration directory.

    opencode.py apply  --target DIR [--dry-run] [--allow-downgrade] [--break-lock]
    opencode.py check  --target DIR [--strict]
    opencode.py remove --target DIR [--break-lock]

Exit codes: 0 ok, 1 refused, problem or target error, 2 usage, 3 not installed (check only).
"""

import argparse
import difflib
import sys
from pathlib import Path

import tld
from tld.install import assets, lock, state, tree

P = "tld install opencode: "


def _err(text: str) -> None:
    print(P + text, file=sys.stderr)


def _refused(problems, partial: bool = False) -> int:
    for path, reason in problems:
        _err(f"refused: {tree._safe(path)}: {tree._safe(reason)}")
    _err("stopped part way: run check, then rerun the same command" if partial else "nothing was written")
    return 1


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tld install opencode", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("apply", "check", "remove"):
        p = sub.add_parser(name)
        p.add_argument("--target", required=True)
        if name == "apply":
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--allow-downgrade", action="store_true")
        if name == "check":
            p.add_argument("--strict", action="store_true")
        else:
            p.add_argument("--break-lock", action="store_true")
    return ap


def _dry_run(target: Path, files: dict, version: str, allow_downgrade: bool) -> int:
    tree.check_target(target, write=False)
    plan = tree.plan_apply(target, files, version, allow_downgrade=allow_downgrade)
    for path in plan.write:
        print(f"write {path}")
    for path in plan.remove:
        print(f"remove {path}")
    for path in plan.write:
        if not path.startswith("agents/"):
            continue
        raw = tree.read_regular(target / path)
        if raw is None:
            continue
        old = raw.decode("utf-8", "replace").splitlines()
        new = files[path].decode("utf-8", "replace").splitlines()
        for line in difflib.unified_diff(old, new, f"a/{path}", f"b/{path}", lineterm=""):
            print(tree._safe(line))
    print(
        f"{P}dry run: {len(plan.write)} to write, {len(plan.unchanged)} unchanged, "
        f"{len(plan.remove)} to remove; nothing was written"
    )
    return 0


def _apply(args) -> int:
    target = Path(args.target)
    files, version = assets.build(), tld.__version__
    if args.dry_run:
        return _dry_run(target, files, version, args.allow_downgrade)
    plan = tree.apply(
        target, files, version, allow_downgrade=args.allow_downgrade, break_lock=args.break_lock
    )
    new = plan.new
    if plan.noop:
        print(f"{P}unchanged {new['version']} ({new['digest'][:12]}): {len(new['files'])} files")
    else:
        print(
            f"{P}applied {new['version']} ({new['digest'][:12]}): {len(plan.write)} written, "
            f"{len(plan.unchanged)} unchanged, {len(plan.remove)} removed"
        )
    return 0


def _check(args) -> int:
    target = Path(args.target)
    tree.check_target(target, write=False)
    res = state.check(target)
    manifest, journal, problems = res.manifest, res.journal, list(res.problems)
    if manifest is None and (assets.MANIFEST, "unreadable") not in problems:
        print(f"{P}not installed: no {assets.MANIFEST} in {target}")
        if not problems:
            return 3
    lines = []
    for path, label in problems:
        if label == "pending" and journal is not None:
            old = journal["from"]["version"] if journal["from"] else "none"
            lines.append(
                f"apply is pending ({tree._safe(old)} -> {tree._safe(journal['to']['version'])}): "
                "rerun the same apply (after a killed run: with --break-lock)"
            )
        else:
            lines.append(f"{tree._safe(path)}: {label}")
    if manifest is not None:
        running, installed = tld.__version__, manifest["version"]
        if running != installed:
            text = f"running tld is {tree._safe(running)}, installed assets are {tree._safe(installed)}"
            if args.strict:
                lines.append(f"version: {text}")
            else:
                print(f"{P}note: {text}")
    if lines:
        for line in lines:
            print(f"{P}problem: {line}")
        print(f"{P}check failed: {len(lines)} problems")
        return 1
    print(f"{P}ok: tld-assets {manifest['version']} ({manifest['digest'][:12]}), {len(manifest['files'])} files")
    return 0


def _remove(args) -> int:
    res = state.remove(Path(args.target), break_lock=args.break_lock)
    for path in res.left_in_place:
        print(f"{P}left in place (not owned): {tree._safe(path)}")
    for path in res.kept:
        print(f"{P}kept modified file: {tree._safe(path)}")
    if res.kept:
        print(f"{P}removed {len(res.removed)} files, kept {len(res.kept)}")
        return 1
    print(f"{P}removed {len(res.removed)} files")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    run = {"apply": _apply, "check": _check, "remove": _remove}[args.command]
    try:
        return run(args)
    except tree.TargetError as e:
        _err(tree._safe(e))
        return 1
    except tree.Refused as e:
        return _refused(e.problems, e.partial)
    except lock.Locked as e:
        return _refused([(assets.LOCK, str(e))])


if __name__ == "__main__":
    sys.exit(main())
