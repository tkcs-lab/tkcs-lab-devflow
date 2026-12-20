import copy
import hashlib
import json
import os

import pytest

from tld.install import assets, meta

H = "a" * 64


def _files(*paths):
    return {p: p.encode() for p in paths}


FILES = _files("agents/tld-debugger.md", "commands/tld-plan.md", "skills/tld-plan/SKILL.md")


def _state(version="1.2.3", files=FILES):
    m = assets.manifest(version, files)
    return {k: m[k] for k in ("version", "digest", "files")}


def _write(target, name, obj):
    data = obj if isinstance(obj, bytes) else assets.dump(obj)
    (target / name).write_bytes(data)


def _journal(old, new):
    removing = sorted(set(old["files"]) - set(new["files"])) if old else []
    return {"schema": 1, "from": old, "to": new, "removing": removing}


def test_install_meta_manifest_roundtrip(tmp_path):
    m = assets.manifest("1.2.3", FILES)
    _write(tmp_path, assets.MANIFEST, m)
    assert meta.load_manifest(tmp_path) == m
    assert meta.load_manifest(tmp_path / "missing") is None


def _mutate(fn):
    def make(target):
        m = assets.manifest("1.2.3", FILES)
        fn(m)
        _write(target, assets.MANIFEST, m)

    return make


def _bad_path(path):
    def fn(m):
        m["files"] = {path: H}
        m["digest"] = assets.digest(m["files"])

    return _mutate(fn)


def _raw(data):
    return lambda target: _write(target, assets.MANIFEST, data)


def _symlink(target):
    (target / "real.json").write_bytes(assets.dump(assets.manifest("1.2.3", FILES)))
    (target / assets.MANIFEST).symlink_to("real.json")


def _del(key):
    return _mutate(lambda m: m.pop(key))


def _extra(m):
    m["extra"] = 1


def _empty(m):
    m["files"] = {}
    m["digest"] = assets.digest({})


def _short_hash(m):
    first = sorted(m["files"])[0]
    m["files"][first] = "b" * 63
    m["digest"] = assets.digest(m["files"])


def _wrong_digest(m):
    m["digest"] = "0" * 64


MANIFEST_CASES = {
    "schema2": (_mutate(lambda m: m.update(schema=2)), "unsupported schema"),
    "schema-true": (_mutate(lambda m: m.update(schema=True)), "unsupported schema"),
    "tool": (_mutate(lambda m: m.update(tool="other")), "unsupported tool"),
    "extra-key": (_mutate(_extra), "unexpected or missing keys"),
    "missing-key": (_del("digest"), "unexpected or missing keys"),
    "bad-version": (_mutate(lambda m: m.update(version="1.2")), "bad version"),
    "version-arabic-indic-digits": (_mutate(lambda m: m.update(version="\u0661.\u0662.\u0663")), "bad version"),
    "version-fullwidth-digits": (_mutate(lambda m: m.update(version="1.2.\uff13")), "bad version"),
    "version-newline": (_mutate(lambda m: m.update(version="1.2.3\n")), "bad version"),
    "opencode-json": (_bad_path("opencode.json"), "bad file entry opencode.json"),
    "dotdot": (_bad_path("agents/../x.md"), "bad file entry agents/../x.md"),
    "dot-component": (_bad_path("skills/tld-a/./x.md"), "bad file entry skills/tld-a/./x.md"),
    "dotdot-skill": (_bad_path("skills/tld-a/../SKILL.md"), "bad file entry skills/tld-a/../SKILL.md"),
    "hidden": (_bad_path("skills/tld-a/.hidden/x.md"), "bad file entry skills/tld-a/.hidden/x.md"),
    "trailing-newline": (_bad_path("agents/tld-x.md\n"), "bad file entry agents/tld-x.md\n"),
    "hash63": (_mutate(_short_hash), "bad file entry"),
    "digest": (_mutate(_wrong_digest), "digest does not match files"),
    "empty-files": (_mutate(_empty), "bad file entry (files is empty)"),
    "not-json": (_raw(b"{nope"), "invalid JSON"),
    "not-object": (_raw(b"[]"), "not an object"),
    "too-deep": (_raw(b"[" * 200000), "invalid JSON (RecursionError)"),
    "too-large": (_raw(b'{"x": "' + b"a" * (1 << 20) + b'"}'), "larger than 1048576 bytes"),
    "symlink": (_symlink, "not a regular file"),
}


@pytest.mark.parametrize("name", sorted(MANIFEST_CASES))
def test_install_meta_manifest_rejects(tmp_path, name):
    make, reason = MANIFEST_CASES[name]
    make(tmp_path)
    with pytest.raises(meta.MetadataError) as e:
        meta.load_manifest(tmp_path)
    assert reason in str(e.value)
    assert str(e.value).startswith(assets.MANIFEST)


def test_install_meta_manifest_directory_rejected(tmp_path):
    (tmp_path / assets.MANIFEST).mkdir()
    with pytest.raises(meta.MetadataError, match="not a regular file"):
        meta.load_manifest(tmp_path)


def test_install_meta_journal_loads(tmp_path):
    old, new = _state("1.0.0", _files("agents/tld-a.md", "agents/tld-b.md")), _state("1.1.0", _files("agents/tld-b.md"))
    for j in (_journal(old, new), _journal(None, new)):
        _write(tmp_path, assets.PENDING, j)
        assert meta.load_journal(tmp_path) == j
    assert meta.load_journal(tmp_path / "missing") is None


def _jcase(fn):
    def make(old, new):
        j = _journal(old, new)
        fn(j)
        return j

    return make


def _from_digest(j):
    j["from"]["digest"] = "0" * 64


def _from_foreign(j):
    j["from"]["files"]["opencode.json"] = H
    j["from"]["digest"] = assets.digest(j["from"]["files"])
    j["removing"] = sorted(set(j["from"]["files"]) - set(j["to"]["files"]))


def _unsorted(j):
    j["removing"] = list(reversed(j["removing"]))


JOURNAL_CASES = {
    "removing-wrong": (_jcase(lambda j: j.update(removing=[])), "removing does not match"),
    "removing-extra": (_jcase(lambda j: j.update(removing=j["removing"] + ["agents/tld-z.md"])), "removing does not match"),
    "from-digest": (_jcase(_from_digest), "from: digest does not match files"),
    "missing-to": (_jcase(lambda j: j.pop("to")), "unexpected or missing keys"),
    "foreign-path": (_jcase(_from_foreign), "bad file entry opencode.json"),
    "unsorted": (_jcase(_unsorted), "removing does not match"),
    "schema2": (_jcase(lambda j: j.update(schema=2)), "unsupported schema"),
    "extra-key": (_jcase(lambda j: j.update(extra=1)), "unexpected or missing keys"),
}


@pytest.mark.parametrize("name", sorted(JOURNAL_CASES))
def test_install_meta_journal_rejects(tmp_path, name):
    make, reason = JOURNAL_CASES[name]
    old = _state("1.0.0", _files("agents/tld-a.md", "agents/tld-b.md", "agents/tld-c.md"))
    new = _state("1.1.0", _files("agents/tld-b.md"))
    _write(tmp_path, assets.PENDING, make(copy.deepcopy(old), copy.deepcopy(new)))
    with pytest.raises(meta.MetadataError) as e:
        meta.load_journal(tmp_path)
    assert reason in str(e.value)


def test_install_meta_journal_from_null_with_removing_rejected(tmp_path):
    new = _state()
    _write(tmp_path, assets.PENDING, {"schema": 1, "from": None, "to": new, "removing": ["agents/tld-a.md"]})
    with pytest.raises(meta.MetadataError, match="removing does not match"):
        meta.load_journal(tmp_path)


def test_install_meta_journal_unsorted_multi(tmp_path):
    old = _state("1.0.0", _files("agents/tld-a.md", "agents/tld-b.md", "agents/tld-c.md"))
    new = _state("1.1.0", _files("agents/tld-c.md"))
    j = _journal(old, new)
    assert j["removing"] == ["agents/tld-a.md", "agents/tld-b.md"]
    j["removing"].reverse()
    _write(tmp_path, assets.PENDING, j)
    with pytest.raises(meta.MetadataError, match="removing does not match"):
        meta.load_journal(tmp_path)


def _full(state):
    return {"schema": 1, "tool": "tld", **state}


def test_install_meta_bind():
    old = _state("1.0.0", _files("agents/tld-a.md"))
    new = _state("1.1.0", _files("agents/tld-b.md"))
    third = _state("0.9.0", _files("agents/tld-c.md"))
    j = _journal(old, new)
    assert meta.bind(_full(old), j) == "resume"
    assert meta.bind(_full(new), j) == "finish"
    for other in (third, None):
        with pytest.raises(meta.MetadataError, match="matches neither the previous nor the intended"):
            meta.bind(None if other is None else _full(other), j)
    fresh = _journal(None, new)
    assert meta.bind(None, fresh) == "resume"
    assert meta.bind(_full(new), fresh) == "finish"
    with pytest.raises(meta.MetadataError, match="matches neither"):
        meta.bind(_full(third), fresh)
    differing = _state("1.1.0", _files("agents/tld-d.md"))
    with pytest.raises(meta.MetadataError, match="matches neither"):
        meta.bind(_full(differing), fresh)


def test_install_meta_digest_is_sha256_of_sorted_lines():
    st = _state()
    text = "".join(f"{p}\t{st['files'][p]}\n" for p in sorted(st["files"]))
    assert st["digest"] == hashlib.sha256(text.encode()).hexdigest()
    assert json.loads(assets.dump(st)) == st


def test_install_meta_manifest_at_the_size_cap_is_read(tmp_path):
    pad = " " * (meta.MAX_BYTES - len(assets.dump(assets.manifest("1.2.3", FILES))))
    (tmp_path / assets.MANIFEST).write_bytes(assets.dump(assets.manifest("1.2.3", FILES)) + pad.encode())
    assert meta.load_manifest(tmp_path)["version"] == "1.2.3"


def test_install_meta_fifo_swapped_in_after_lstat_is_rejected_without_blocking(tmp_path, monkeypatch):
    path = tmp_path / assets.MANIFEST
    os.mkfifo(path)
    real = os.lstat
    (tmp_path / "plain").write_text("x")
    fake = real(tmp_path / "plain")
    monkeypatch.setattr(os, "lstat", lambda p, *a, **k: fake if str(p) == str(path) else real(p, *a, **k))
    with pytest.raises(meta.MetadataError, match="not a regular file"):
        meta.load_manifest(tmp_path)
