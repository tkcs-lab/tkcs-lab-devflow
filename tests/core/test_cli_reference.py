"""docs/reference/cli.md lists every command that tld.cli registers."""
from conftest import ROOT, _load


def test_cli_reference_lists_every_command():
    text = (ROOT / "docs" / "reference" / "cli.md").read_text(encoding="utf-8")
    cli = _load("tld.cli")
    missing = [f"tld {group} {command}" for group, command in cli.COMMANDS if f"tld {group} {command}" not in text]
    assert missing == []


def test_cli_reference_install_opencode_flags_belong_to_their_subcommand():
    import re

    from tld.install import opencode

    text = (ROOT / "docs" / "reference" / "cli.md").read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if line.startswith("| `tld install opencode "))
    cell = re.match(r"\| `(.*?)` \|", row).group(1).replace("\\|", "|")
    assert cell.endswith(" --target DIR")
    documented = {}
    for part in cell[len("tld install opencode "):-len(" --target DIR")].split(" | "):
        name, *flags = part.split()
        documented[name] = sorted(flag.strip("[]") for flag in flags)
    parser = opencode._parser()
    sub = next(a for a in parser._actions if a.dest == "command").choices
    actual = {
        name: sorted(o for a in p._actions for o in a.option_strings if o.startswith("--") and o not in ("--help", "--target"))
        for name, p in sub.items()
    }
    assert documented == actual
