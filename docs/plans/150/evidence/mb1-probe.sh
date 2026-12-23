#!/bin/sh
# mb1 probe (plan 150, section 3.10). Run INSIDE the OpenCode container as coder.
# Starts its own server on a free port with a private HOME and a copy of the config,
# works in a throwaway repository, writes evidence to /home/coder/mb1-evidence.
set -u
OC=$(command -v opencode || echo /home/coder/.opencode/bin/opencode)
PY=/opt/tkcs-python/bin/python3
CFG=/home/coder/.config/opencode
MODEL=bifrost/local-coder
# A free port: never assume one is unused.
PORT=$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])') || exit 1
URL=http://127.0.0.1:$PORT
EV=/home/coder/mb1-evidence

[ "$("$OC" --version | grep -c '2\.6\.4')" = 1 ] || { echo "STOP: not OpenCode 2.6.4"; exit 1; }
"$OC" serve --help > /tmp/mb1-serve-help.txt 2>&1 || { echo "STOP: 'opencode serve' is not available"; cat /tmp/mb1-serve-help.txt; exit 1; }
grep -q -- '--port' /tmp/mb1-serve-help.txt || { echo "STOP: unexpected serve flags:"; cat /tmp/mb1-serve-help.txt; exit 1; }
# A run that stopped early leaves a folder without a README: set it aside.
[ ! -d "$EV" ] || [ -f "$EV/README.md" ] || mv "$EV" "$EV.partial-$$"
[ ! -e "$EV" ] || { echo "STOP: $EV exists; move it away first"; exit 1; }

P=$(mktemp -d /workspace/tld-probe-XXXXXX) || exit 1
SPID=
cleanup() {
  [ -n "$SPID" ] && kill "$SPID" 2>/dev/null
  rm -rf -- "${P:?}"
}
trap cleanup EXIT INT TERM
mkdir -p "$EV" "$P/srvhome" "$P/srvtmp" "$P/clihome" "$P/clitmp" "$P/xdg/config" "$P/xdg/data/opencode" "$P/xdg/state" "$P/xdg/cache"
cp /tmp/mb1-serve-help.txt "$EV/serve-help.txt"

# Private config copy with three extra models: tiny-output, small-context, and one that fails.
# Old backups in the config folder are not readable by coder: skip what cannot be read.
cp -R "$CFG" "$P/xdg/config/opencode" 2> "$P/copy.log"
chmod -R u+w "$P/xdg/config/opencode" && rm -f "$P/xdg/config/opencode/"*.bak*
[ -r "$P/xdg/config/opencode/opencode.json" ] || { echo "STOP: could not copy opencode.json:"; cat "$P/copy.log"; exit 1; }
CONF="$P/xdg/config/opencode/opencode.json"
"$PY" - "$CONF" "$EV" <<'EOF' || { echo "STOP: could not edit the config copy"; exit 1; }
import copy, json, sys
path, ev = sys.argv[1], sys.argv[2]
data = json.load(open(path))
open(ev + "/original-settings.json", "w").write(json.dumps(
    {k: data.get(k) for k in ("compaction", "tool_output")}, indent=1))
models = data["providers"]["bifrost"]["models"]
base = models["local-coder"]
def add(name, context, output, model_id=None):
    entry = copy.deepcopy(base)
    entry["limit"] = {"context": context, "output": output}
    if model_id: entry["modelID"] = model_id
    models[name] = entry
add("tld-small", 24000, 4000)          # session model that fills up quickly
add("tld-summary-tiny", 65536, 80)     # compaction model that cannot finish a summary
add("tld-broken", 65536, 8192, "tld-no-such-model")
data.setdefault("compaction", {})["keep"] = {"tokens": 2000}
data["compaction"].pop("buffer", None)
json.dump(data, open(path, "w"), indent=1)
EOF
[ -f /home/coder/.local/share/opencode/auth.json ] && cp /home/coder/.local/share/opencode/auth.json "$P/xdg/data/opencode/"

# Throwaway repository with a linked worktree.
git init -q "$P/main"
git -C "$P/main" config user.email probe@example.invalid
git -C "$P/main" config user.name probe
echo one > "$P/main/a.txt"
"$PY" -c 'import sys; open(sys.argv[1],"w").write("".join("line %06d %s\n" % (i, "x"*40) for i in range(3900)))' "$P/main/big.txt"
printf '.venv/\n' > "$P/main/.gitignore"
cat > "$P/main/probe.sh" <<'EOF'
echo "MARKER=$MARKER"
echo "HOME=$HOME"
echo "TMPDIR=$TMPDIR"
pwd
git rev-parse --show-toplevel
. .venv/bin/activate && python3 -m pip config list
EOF
git -C "$P/main" add -A && git -C "$P/main" commit -q -m init || exit 1
git -C "$P/main" worktree add -q --detach "$P/wt" HEAD || exit 1
"$PY" -m venv "$P/wt/.venv" && printf '[global]\nno-index = true\nfind-links = /tmp/mb1-wheels\n' > "$P/wt/.venv/pip.conf"

start_server() {
  MARKER=server HOME="$P/srvhome" TMPDIR="$P/srvtmp" XDG_CONFIG_HOME="$P/xdg/config" XDG_DATA_HOME="$P/xdg/data" \
  XDG_STATE_HOME="$P/xdg/state" XDG_CACHE_HOME="$P/xdg/cache" \
    "$OC" serve --hostname 127.0.0.1 --port "$PORT" >> "$P/server.log" 2>&1 &
  SPID=$!
  sleep 15
  kill -0 "$SPID" 2>/dev/null || { echo "STOP: the server did not start:"; tail -30 "$P/server.log"; exit 1; }
}
start_server

cd "$P/wt" || exit 1

client() { # seconds signal name model [extra flags] prompt
  secs=$1; sig=$2; name=$3; model=$4; shift 4
  MARKER=client HOME="$P/clihome" TMPDIR="$P/clitmp" timeout -s "$sig" "$secs" \
    "$OC" run --server "$URL" --model "$model" --format json --title "tld-probe-$name" "$@" \
    < /dev/null > "$EV/$name-events.jsonl" 2> "$EV/$name-stderr.txt"
  code=$?
  echo "$name exit=$code" | tee -a "$EV/exit-codes.txt"
}
sid() { # name
  s=$(grep -o 'ses_[A-Za-z0-9]*' "$EV/$1-events.jsonl" | head -1)
  [ -n "$s" ] || s=$("$OC" session list --server "$URL" 2>/dev/null | grep "tld-probe-$1" | head -1 | cut -f1)
  echo "$s"
}
export_as() { # name label
  s=$(sid "$1")
  if [ -z "$s" ]; then echo "$2: no session" | tee -a "$EV/exit-codes.txt"; return; fi
  "$OC" session export "$s" --server "$URL" > "$EV/$2.json" 2> "$EV/$2-stderr.txt"
}
sizes() { # name: is the server still generating?
  for i in 1 2 3; do export_as "$1" "$1-export-$i"; wc -c < "$EV/$1-export-$i.json" >> "$EV/$1-sizes.txt"; sleep 30; done
}

echo "== probe 1: server environment"
client 600 TERM p1env "$MODEL" 'Run the command: sh probe.sh. Run no other command and edit no file. Then reply with the single word done.'
export_as p1env p1env-export

echo "== probe 2: terminal states"
client 300 TERM p2ok "$MODEL" 'Reply with the single word done. Run no command.'
export_as p2ok p2ok-export
client 25 INT p2cancelgen "$MODEL" 'Without running any command or editing any file, write the integers 1 to 3000, one per line.'
sizes p2cancelgen
client 90 INT p2cancelshell "$MODEL" 'Run the command: sleep 240. Run no other command. Then reply with the single word done.'
grep -l 'sleep' /proc/[0-9]*/cmdline 2>/dev/null | while read -r f; do tr '\0' ' ' 2>/dev/null < "$f"; echo; done | grep '^sleep 240' > "$EV/p2cancelshell-processes.txt"
sizes p2cancelshell
client 25 KILL p2killed "$MODEL" 'Without running any command or editing any file, write the integers 1 to 3000, one per line.'
sizes p2killed
client 300 TERM p2failed bifrost/tld-broken 'Reply with the single word done.'
export_as p2failed p2failed-export

echo "== probe 3: compaction"
compaction() { # ok|fail
  n=p3$1
  client 900 TERM "$n" bifrost/tld-small 'Read lines 1 to 400 of big.txt with the read tool. Then reply with the single word done.'
  s=$(sid "$n")
  for step in 401 801 1201 1601; do
    [ -n "$s" ] || break
    client 900 TERM "$n-$step" bifrost/tld-small -s "$s" "Read 400 lines of big.txt starting at line $step with the read tool. Then reply with the single word done."
  done
  export_as "$n" "$n-export"
}
compaction ok
# Second server run: compaction now uses a model that cannot finish its summary.
"$PY" - "$CONF" <<'EOF' || { echo "STOP: could not set the compaction model"; exit 1; }
import json, sys
data = json.load(open(sys.argv[1]))
data.setdefault("agents", {}).setdefault("compaction", {})["model"] = "bifrost/tld-summary-tiny"
json.dump(data, open(sys.argv[1], "w"), indent=1)
EOF
kill "$SPID" 2>/dev/null; wait "$SPID" 2>/dev/null
start_server
compaction fail

echo "== probe 4: large read"
client 600 TERM p4read "$MODEL" 'Read the file big.txt once with the read tool, with no offset and no limit. Then reply with the single word done.'
export_as p4read p4read-export
"$PY" -c 'import sys,urllib.request; print(urllib.request.urlopen(sys.argv[1]).read().decode())' "$URL/doc" 2>/dev/null \
  | tr ',' '\n' | grep -iE 'truncat|tool_?output|max_?(bytes|lines)|compaction' > "$EV/p4-config-hints.txt"

# Summary and sanitising.
"$PY" - "$EV" "$P" <<'EOF'
import glob, json, os, re, socket, sys
ev, probe = sys.argv[1], sys.argv[2]
out = ["# mb1 probe results (OpenCode 2.6.4)", "", "## Exit codes", ""]
out += open(ev + "/exit-codes.txt").read().splitlines()
out += ["", "## Exports: outcome, time.busy, time.idle, last message type, message types", ""]
for path in sorted(glob.glob(ev + "/*export*.json")):
    try:
        d = json.load(open(path)); i = d["info"]; t = i.get("time", {}); kinds = [m.get("type") for m in d["messages"]]
        out.append("- %s: outcome=%r busy=%s idle=%s last=%s types=%s" % (os.path.basename(path), i.get("outcome"),
                   t.get("busy"), t.get("idle"), kinds[-1] if kinds else None, sorted({str(k) for k in kinds})))
    except Exception as e:
        out.append("- %s: unreadable (%s)" % (os.path.basename(path), type(e).__name__))
out += ["", "## Error events and read output sizes", ""]
for path in sorted(glob.glob(ev + "/*-events.jsonl")):
    for line in open(path, errors="replace"):
        try: e = json.loads(line)
        except ValueError: continue
        part = e.get("part") or {}
        if e.get("type") == "error": out.append("- %s: %s" % (os.path.basename(path), line.strip()[:300]))
        if part.get("tool") == "read":
            out.append("- %s: read output %d characters" % (os.path.basename(path), len(str(part.get("state", {}).get("output", "")))))
out += ["", "## Shell output of probe 1 (client had MARKER=client, server MARKER=server)", "", "```"]
for line in open(ev + "/p1env-events.jsonl", errors="replace"):
    try: part = json.loads(line).get("part") or {}
    except ValueError: continue
    if part.get("type") == "tool" or part.get("tool"): out.append(str(part.get("state", {}).get("output", "")))
out += ["```", "", "## Processes left after the cancelled shell call", "",
        open(ev + "/p2cancelshell-processes.txt").read().strip() or "none"]
open(ev + "/README.md", "w").write("\n".join(out) + "\n")
host = socket.gethostname()
conf = json.load(open(probe + "/xdg/config/opencode/opencode.json"))
secrets = [v for p in conf.get("providers", {}).values() for k, v in p.get("settings", {}).items()
           if isinstance(v, str) and len(v) > 5]
for path in glob.glob(ev + "/*"):
    text = open(path, errors="replace").read().replace(probe, "<probe>")
    for value in secrets: text = text.replace(value, "<redacted>")
    if len(host) > 3: text = text.replace(host, "<host>")
    text = re.sub(r"(?i)(bearer |sk-)[A-Za-z0-9._-]{8,}", r"\1<removed>", text)
    open(path, "w").write(text)
EOF
tar -czf /home/coder/mb1-evidence.tar.gz -C /home/coder mb1-evidence
cat "$EV/README.md"
echo "DONE: /home/coder/mb1-evidence.tar.gz"
