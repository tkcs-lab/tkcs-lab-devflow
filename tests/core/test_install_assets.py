import hashlib
import json
import re
import zipfile

import pytest
import yaml

from conftest import ROOT
from test_install_wheel import built_wheel  # noqa: F401  (session fixture)
from tld.install import assets, source


def _p(action, effect, resource="*"):
    return {"action": action, "resource": resource, "effect": effect}


_DENY = [_p(a, "deny") for a in ("edit", "execute", "shell", "subagent", "websearch", "webfetch")]
LITERAL = {
    "review": _DENY + [
        _p("shell", "allow", "pwd"),
        _p("shell", "allow", "git --version"),
        _p("shell", "allow", "git status --short --branch"),
        _p("shell", "allow", "git rev-parse --show-toplevel"),
        _p("shell", "allow", "git rev-parse HEAD"),
        _p("shell", "allow", "git branch --show-current"),
        _p("shell", "allow", "git worktree list"),
        _p("shell", "allow", "git worktree list --porcelain"),
        _p("shell", "allow", "git remote -v"),
    ],
    "command": [_p("edit", "deny"), _p("execute", "ask"), _p("shell", "ask"),
                _p("subagent", "deny"), _p("websearch", "deny"), _p("webfetch", "deny")],
    "edit": [_p("edit", "ask"), _p("execute", "ask"), _p("shell", "ask"),
             _p("subagent", "deny"), _p("websearch", "deny"), _p("webfetch", "deny")],
}


@pytest.fixture(scope="module")
def built():
    return assets.build()


def _split(text):
    lines = text.split("\n")
    end = lines.index("---", 1)
    return yaml.safe_load("\n".join(lines[1:end])), "\n".join(lines[end + 1:])


def _agents(built):
    return {p[len("agents/tld-"):-3]: _split(t.decode()) for p, t in built.items() if p.startswith("agents/")}


def test_install_assets_role_kinds_cover_roles():
    cards = {p.name[:-3] for p in (ROOT / "roles").glob("*.md")}
    assert set(assets.ROLE_KINDS) == cards
    assert len(cards) == 11


def test_install_assets_permissions_literal(built):
    agents = _agents(built)
    assert len(agents) == 12
    for role, (fm, _) in agents.items():
        if role == "implementer":
            continue
        perms = fm["permissions"]
        assert perms == LITERAL[assets.ROLE_KINDS[role]], role
        last_deny = max(i for i, p in enumerate(perms) if p["effect"] == "deny")
        assert all(i > last_deny for i, p in enumerate(perms) if p["effect"] == "allow"), role
    for kind in LITERAL:
        assert assets.permissions(kind) == LITERAL[kind]


def test_install_assets_review_agent_read_only(built):
    for role, (fm, _) in _agents(built).items():
        if role == "implementer" or assets.ROLE_KINDS[role] != "review":
            continue
        allows = [p for p in fm["permissions"] if p["effect"] == "allow"]
        assert len(allows) == len(assets.READ_ONLY_SHELL)
        assert all(p["action"] == "shell" for p in allows)
        assert [p["resource"] for p in allows] == list(assets.READ_ONLY_SHELL)


def test_install_assets_edit_agent_asks(built):
    for role, (fm, _) in _agents(built).items():
        if role == "implementer":
            continue
        by = {p["action"]: p["effect"] for p in fm["permissions"] if p["resource"] == "*"}
        kind = assets.ROLE_KINDS[role]
        if kind == "edit":
            assert by["edit"] == "ask", role
        if kind == "command":
            assert by["edit"] == "deny", role
        if kind in ("edit", "command"):
            assert by["execute"] == "ask" and by["shell"] == "ask", role
        for a in ("subagent", "websearch", "webfetch"):
            assert by[a] == "deny", role


IMPLEMENT_LITERAL = [
    _p("edit", "allow"), _p("execute", "allow"), _p("shell", "allow"),
    _p("subagent", "deny"), _p("websearch", "deny"), _p("webfetch", "deny"),
] + [_p("shell", "deny", r) for r in (
    "git commit *", "git push *", "git pull *", "git fetch *", "git stash *", "git checkout *",
    "git switch *", "git reset *", "git clean *", "git rebase *", "git merge *", "git branch *",
    "git tag *", "git config *", "git worktree *", "git restore *", "git remote *", "git update-ref *",
)]


def test_install_assets_implementer_template(built, tmp_path):
    fm, body = _agents(built)["implementer"]
    assert fm["permissions"] == IMPLEMENT_LITERAL
    assert assets.permissions("implement") == IMPLEMENT_LITERAL
    perms = fm["permissions"]
    assert len([p for p in perms if p["effect"] == "deny" and p["resource"] != "*"]) == 18
    last_allow = max(i for i, p in enumerate(perms) if p["effect"] == "allow")
    assert all(i > last_allow for i, p in enumerate(perms) if p["resource"] != "*")
    card = (ROOT / "adapters/opencode/assets/tld-implementer.agent.md").read_text()
    lines = card.splitlines()
    desc = next(x.strip() for x in lines[lines.index("# Role: implementer") + 1:] if x.strip())
    assert fm["description"] == desc
    assert body == card
    assert assets.lint(built) == []
    from tld.install import state, tree
    target = tmp_path / "t"
    target.mkdir()
    tree.apply(target, built, "1.0.0")
    assert state.check(target).problems == []
    assert len([k for k in built if k.startswith("agents/")]) == 12


def test_install_assets_implementer_lint_refuses_missing_deny(built):
    text = built["agents/tld-implementer.md"].decode()
    block = '  - action: shell\n    resource: "git tag *"\n    effect: deny\n'
    assert block in text
    probs = assets.lint({**built, "agents/tld-implementer.md": text.replace(block, "", 1).encode()})
    assert any("permissions differ from the implement template" in p for p in probs)


def test_install_assets_no_model_line(built):
    for path, data in built.items():
        text = data.decode()
        if path.startswith("agents/"):
            assert not any(line.startswith("model:") for line in text.split("\n")), path
            assert "model" not in _split(text)[0]
        assert not re.search(r"default model[^.\n]*\blocal\b", text, re.I), path


def test_install_assets_agent_embeds_card_and_checklists(built):
    card = (ROOT / "roles/code-reviewer.md").read_text()
    review = (ROOT / "checklists/review.md").read_text()
    _, body = _split(built["agents/tld-code-reviewer.md"].decode())
    assert body == card.rstrip("\n") + "\n" + "\n## Appendix: checklists/review.md\n\n" + review.rstrip("\n") + "\n"
    assert body.count("## Appendix: checklists/") == 1
    debugger = (ROOT / "roles/debugger.md").read_text()
    _, body = _split(built["agents/tld-debugger.md"].decode())
    assert body == debugger.rstrip("\n") + "\n"
    assert "## Appendix" not in body
    for path, data in built.items():
        if path.startswith("agents/"):
            assert data.endswith(b"\n") and not data.endswith(b"\n\n"), path


def test_install_assets_methodology_tree(built):
    for name in ("roles", "checklists", "stacks", "playbooks"):
        base = ROOT / name
        files = [p for p in base.rglob("*.md") if "__pycache__" not in p.parts]
        assert files
        for p in files:
            rel = p.relative_to(base).as_posix()
            assert built[f"skills/tld-methodology/{name}/{rel}"] == p.read_bytes()
    assert "skills/tld-methodology/SKILL.md" in built
    assert "skills/tld-native/SKILL.md" in built
    assert {"commands/tld-check.md", "commands/tld-validate-plan.md"} <= set(built)


def test_install_assets_paths_owned(built):
    assert all(assets.OWNED.match(k) for k in built)
    assert not assets.OWNED.match("opencode.json")
    assert not assets.OWNED.match("agents/tkcs-x.md")
    for bad in ("skills/tld-x/../../opencode.json.md", "skills/tld-x/./a.md", "skills/tld-x/.hidden/SKILL.md",
                "skills/tld-x/.a.md", "agents/tld-x.md\n"):
        assert not assets.OWNED.match(bad), bad


def test_install_assets_lint_rejects(built, monkeypatch):
    assert assets.lint(built) == []
    base = built["agents/tld-code-reviewer.md"].decode()

    def with_agent(text):
        return {**built, "agents/tld-code-reviewer.md": text.encode()}

    probs = assets.lint(with_agent(base.replace("mode: primary\n", "mode: primary\nmodel: x/y\n", 1)))
    assert any("model" in p for p in probs)
    probs = assets.lint(with_agent(base.replace('resource: "pwd"', 'resource: "p*"')))
    assert any("wildcard" in p for p in probs)
    probs = assets.lint(with_agent(base.replace("effect: deny", "effect: allow", 1)))
    assert any("permissions differ" in p for p in probs)
    assert any("not an owned path" in p for p in assets.lint({"opencode.json": b"{}"}))
    skill = built["skills/tld-native/SKILL.md"].decode().replace("name: tld-native", "name: tld-other")
    assert any("skill name" in p for p in assets.lint({**built, "skills/tld-native/SKILL.md": skill.encode()}))
    monkeypatch.setattr(source, "read_tree", lambda name: {"x.txt.md": b"x"} if name == "opencode" else {})
    with pytest.raises(ValueError, match="unknown asset source: x.txt.md"):
        assets.build()
    monkeypatch.undo()
    monkeypatch.setattr(assets, "lint", lambda files: ["boom", "bang"])
    with pytest.raises(ValueError, match="boom; bang"):
        assets.build()


def test_install_assets_deterministic():
    a, b = assets.build(), assets.build()
    assert a == b
    assert assets.digest(assets.hashes(a)) == assets.digest(assets.hashes(b))


def test_install_assets_digest_and_manifest():
    files = {"agents/tld-a.md": b"a\n", "commands/tld-b.md": b"b\n"}
    ha = "87428fc522803d31065e7bce3cf03fe475096631e5e07bbd7a0fde60c4cf25c7"
    hb = "0263829989b6fd954f72baaf2fc64bc2e2f01d692d4de72986ea808f6e99813f"
    assert hashlib.sha256(b"a\n").hexdigest() == ha and hashlib.sha256(b"b\n").hexdigest() == hb
    assert assets.hashes(files) == {"agents/tld-a.md": ha, "commands/tld-b.md": hb}
    text = f"agents/tld-a.md\t{ha}\ncommands/tld-b.md\t{hb}\n"
    dg = hashlib.sha256(text.encode()).hexdigest()
    assert assets.digest(assets.hashes(files)) == dg
    assert assets.digest({"commands/tld-b.md": hb, "agents/tld-a.md": ha}) == dg
    expected = (
        '{\n  "digest": "%s",\n  "files": {\n    "agents/tld-a.md": "%s",\n    "commands/tld-b.md": "%s"\n  },\n'
        '  "schema": 1,\n  "tool": "tld",\n  "version": "1.2.3"\n}\n' % (dg, ha, hb)
    )
    m = assets.manifest("1.2.3", files)
    assert m == json.loads(expected)
    assert assets.dump(m) == expected.encode()
    assert assets.temp_name("agents/tld-a.md") == "agents/tld-a.md.tld-tmp"


@pytest.mark.slow
def test_install_assets_wheel_equals_checkout(built_wheel, tmp_path, monkeypatch):  # noqa: F811
    with zipfile.ZipFile(built_wheel) as z:
        z.extractall(tmp_path)
    content = tmp_path / "tld" / "content"
    assert content.is_dir()
    checkout = assets.build()
    monkeypatch.setattr(source, "_installed_root", lambda: content)
    assert assets.build() == checkout
