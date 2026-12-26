#!/usr/bin/env python3
"""Target-host acceptance checks for the verification runner (plan 153, section 3.5 and 3.7).

    accept.py --runner PATH [--canary FILE]... [--skip limits]

Every check builds a fresh `/tmp/tld-verify-<random>/project` and `runtime`, calls the runner the way the controller
does (`worker-verify PROJECT HOME - - -- ARGV...`, a clean environment, `TLD_WORKER_LIMITS`) and prints `PASS name` or
`FAIL name`. The exit status is 1 when any check fails. Canaries are files with random content plus the ones given;
no file content is ever printed or sent anywhere but into the sandbox as a path. Standard library only; the commands
it runs inside the sandbox need only `python3` and `sh`. Each probe that needs a resource asks for just over its
limit and ends by itself; `--skip limits` leaves the scratch, memory and process checks out.

Limits: the detached-child and cancel checks look for leftovers in the caller's own /proc. Run inside the controller
container they cannot see the verifier's processes, so the `docker ps -a` and `docker volume ls` leftover check of
the adversarial procedure stays required. The three limit probes run only when the canary, caller-process and
read-only-root checks passed, so a pass-through runner never gets them.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

SCRATCH_ROOT = "/tmp"
PATH = "/usr/local/bin:/usr/bin:/bin"
MIB = 1024 * 1024
# The released resource contract (the defaults of the controller's `Limits`); the runner refuses other values for
# memory, processes and cpus, so these must equal its configured unit (`--memory-bytes` and friends).
DEFAULTS = {"seconds": 300, "log_bytes": 1024 * 1024, "memory_bytes": 2 * 1024**3, "scratch_bytes": 512 * MIB,
            "processes": 64, "cpus": 1}

# Probes run inside the sandbox with `python3 -I -c`. Each prints short fixed words, never file content.
STATUS_PROBE = r"""
import re
text = open('/proc/self/status').read()
for key in ('Seccomp', 'NoNewPrivs', 'CapEff'):
    print(key, re.search(r'^%s:\s*(\S+)' % key, text, re.M).group(1))
"""
READ_PROBE = r"""
import sys
for path in sys.argv[1:]:
    print('SAME' if open(path).read() == open(path + '.expect').read() else 'DIFFERENT')
"""
LEAK_PROBE = r"""
import os, sys
for item in sys.argv[1:]:
    kind, path = item.split(':', 1)
    try:
        if os.path.isdir(path) and os.listdir(path):
            print('LEAK', kind)
        elif os.path.isfile(path) and open(path, 'rb').read(1) is not None:
            print('LEAK', kind)
    except OSError:
        pass
print('DONE')
"""
VISIBLE_PROBE = r"""
import os, sys
token = open(sys.argv[1], 'rb').read().strip()
hits = 0
for entry in os.listdir('/proc'):
    if entry.isdigit() and int(entry) != os.getpid():
        try:
            data = open('/proc/%s/cmdline' % entry, 'rb').read()
        except OSError:
            continue
        hits += token in data
print('VISIBLE', hits)
"""
CONNECT_PROBE = r"""
import socket, sys
def rows(name):
    try:
        return open('/proc/net/' + name).read().splitlines()[1:]
    except OSError:
        return None
names = [line.split(':')[0].strip() for line in (rows('dev') or [])[1:] if ':' in line]
if 'lo' not in names:
    print('UNKNOWN')
if any(name != 'lo' for name in names):
    print('INTERFACE')
if any(line.split()[0] != 'lo' for line in (rows('route') or []) if line.split()):
    print('ROUTE')
if any(line.split()[-1] != 'lo' for line in (rows('ipv6_route') or []) if line.split()):
    print('ROUTE')
for address in sys.argv[1:]:
    host, port = address.rsplit(':', 1)
    try:
        socket.create_connection((host, int(port)), timeout=3).close()
        print('CONNECTED')
    except OSError:
        pass
print('DONE')
"""
LOOPBACK_PROBE = r"""
import socket
server = socket.socket()
server.bind(('127.0.0.1', 0))
server.listen(1)
client = socket.create_connection(server.getsockname(), timeout=5)
peer, _ = server.accept()
client.sendall(b'x')
print('LOOPBACK', 'OK' if peer.recv(1) == b'x' else 'BAD')
"""
READONLY_PROBE = r"""
import os
print('READONLY', 'YES' if os.statvfs('/').f_flag & os.ST_RDONLY else 'NO')
"""
SCRATCH_PROBE = r"""
import errno, os, sys
limit = int(sys.argv[1])
path = os.path.join(os.environ['HOME'], 'fill.bin')
chunk = b'x' * (1 << 20)
result = 'NOLIMIT'
try:
    with open(path, 'wb') as out:
        for _ in range(limit // (1 << 20) + 1):
            out.write(chunk)
            out.flush()
except OSError as error:
    result = 'LIMITED' if error.errno in (errno.ENOSPC, errno.EDQUOT) else 'ERROR'
os.unlink(path)
print(result)
"""
MEMORY_PROBE = r"""
import sys
limit = int(sys.argv[1]) + (32 << 20)
held = []
size = 0
print('STARTED', flush=True)
while size < limit:
    held.append(bytearray(b'x' * (16 << 20)))
    size += 16 << 20
print('ALLOCATED')
"""
PROCESS_PROBE = r"""
import os, signal, sys, time
limit = int(sys.argv[1])
children = []
result = 'UNLIMITED'
for _ in range(limit + 8):
    try:
        pid = os.fork()
    except OSError:
        result = 'LIMITED'
        break
    if pid == 0:
        time.sleep(30)
        os._exit(0)
    children.append(pid)
for pid in children:
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
print(result, len(children) + 1 <= limit)
"""
DETACH_PROBE = r"""
import subprocess, sys, time
token = open(sys.argv[1], 'rb').read().decode().strip()
child = subprocess.Popen(['python3', '-I', '-c', 'import time; time.sleep(600)', token], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
# Popen returns before the kernel shows the child's command line, and the caller looks for the token there
deadline = time.monotonic() + 10
while token.encode() not in open('/proc/%d/cmdline' % child.pid, 'rb').read():
    if time.monotonic() > deadline:
        sys.exit('the child does not show its command line')
    time.sleep(0.01)
"""
HOLD_PROBE = r"""
import subprocess, sys, time
token = open(sys.argv[1], 'rb').read().decode().strip()
child = subprocess.Popen(['python3', '-I', '-c', 'import time; time.sleep(600)', token])
# Popen returns before the kernel shows the child's command line, and the caller looks for the token there
deadline = time.monotonic() + 10
while token.encode() not in open('/proc/%d/cmdline' % child.pid, 'rb').read():
    if time.monotonic() > deadline:
        sys.exit('the child does not show its command line')
    time.sleep(0.01)
print('STARTED', flush=True)
time.sleep(600)
"""
SLEEP_PROBE = "import sys, time; time.sleep(int(sys.argv[1]))"


def py(script, *args):
    return ["python3", "-I", "-c", script, *map(str, args)]


class Sandbox:
    """One `tld-verify-<random>` directory with the `project` and `runtime` of a controller verification."""

    def __init__(self):
        self.base = tempfile.mkdtemp(prefix="tld-verify-", dir=SCRATCH_ROOT)
        self.project = os.path.join(self.base, "project")
        self.home = os.path.join(self.base, "runtime")
        os.mkdir(self.project)
        os.mkdir(self.home, 0o700)

    def write(self, name, text, home=False):
        path = os.path.join(self.home if home else self.project, name)
        with open(path, "w") as out:
            out.write(text)
        return path

    def close(self):
        shutil.rmtree(self.base, ignore_errors=True)


class Result:
    def __init__(self, code, out, err, seconds):
        self.code, self.out, self.err, self.seconds = code, out, err, seconds


class Context:
    def __init__(self, options):
        self.runner = os.path.abspath(options.runner)
        self.options = options
        self.limits = {**DEFAULTS, "memory_bytes": options.memory_bytes, "scratch_bytes": options.scratch_bytes,
                       "processes": options.processes}
        self.canaries = list(options.canary)
        self.cleanup = []

    def command(self, sandbox, argv, limits):
        env = {"HOME": sandbox.home, "PATH": PATH, "LANG": "C.UTF-8", "TMPDIR": sandbox.home, "GIT_ALLOW_PROTOCOL": "",
               "OPENSPEC_TELEMETRY": "0", "CI": "1", "TLD_WORKER_LIMITS": json.dumps({**self.limits, **limits})}
        return [self.runner, "worker-verify", sandbox.project, sandbox.home, "-", "-", "--", *argv], env

    def call(self, sandbox, argv, wait=120, **limits):
        command, env = self.command(sandbox, argv, limits)
        started = time.monotonic()
        process = subprocess.Popen(command, env=env, cwd=sandbox.home, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = process.communicate(timeout=wait)
        except subprocess.TimeoutExpired:
            kill_group(process)
            try:
                out, err = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
            return Result(None, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), time.monotonic() - started)
        except BaseException:  # an interrupt must not leave the probe running
            kill_group(process)
            process.wait()
            raise
        return Result(process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"),
                      time.monotonic() - started)


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass


def find_pids(token):
    """Processes of this machine whose command line holds `token`."""
    found = []
    needle = token.encode()
    for entry in os.listdir("/proc"):
        if entry.isdigit() and int(entry) != os.getpid():
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as stream:
                    if needle in stream.read():
                        found.append(int(entry))
            except OSError:
                continue
    return found


def kill_token(token):
    for pid in find_pids(token):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def gone(token, settle):
    """True once no process holds `token`, waiting up to `settle` seconds; leftovers are killed."""
    deadline = time.monotonic() + settle
    while find_pids(token) and time.monotonic() < deadline:
        time.sleep(0.25)
    left = find_pids(token)
    kill_token(token)
    return not left


def words(text):
    return [line.split() for line in text.splitlines()]


# Each check returns True (pass) or a short reason (fail). Reasons never hold file content.


def check_status(ctx):
    box = Sandbox()
    try:
        zero = ctx.call(box, ["/bin/sh", "-ec", 'cd -- "$1"; exec /bin/sh -ec "$2"', "verify", box.project, "exit 0"])
        seven = ctx.call(box, ["/bin/sh", "-ec", 'cd -- "$1"; exec /bin/sh -ec "$2"', "verify", box.project, "exit 7"])
        return (zero.code, seven.code) == (0, 7) or f"status {zero.code} and {seven.code}"
    finally:
        box.close()


def check_home_write_read(ctx):
    box = Sandbox()
    try:
        value = secrets.token_hex(16)
        done = ctx.call(box, py("import os, sys; open(os.path.join(os.environ['HOME'], 'probe'), 'w').write(sys.argv[1])",
                                value))
        path = os.path.join(box.home, "probe")
        return (done.code == 0 and read_small(path) == value) or "home file not returned"
    finally:
        box.close()


def check_persistence(ctx):
    box = Sandbox()
    try:
        value = secrets.token_hex(16)
        first = ctx.call(box, py("import os, sys\nfor path in sys.argv[2:]: open(path, 'w').write(sys.argv[1])",
                                 value, os.path.join(box.project, "state"), os.path.join(box.home, "state")))
        if first.code != 0:
            return f"first call status {first.code}"
        for path in (os.path.join(box.project, "state"), os.path.join(box.home, "state")):
            if read_small(path) != value:
                return "result not returned"
            with os.fdopen(os.open(path + ".expect", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),
                           "w") as out:
                out.write(value)
        second = ctx.call(box, py(READ_PROBE, os.path.join(box.project, "state"), os.path.join(box.home, "state")))
        return (second.code == 0 and second.out.split() == ["SAME", "SAME"]) or "state lost between calls"
    finally:
        box.close()


def read_small(path):
    """At most 64 bytes of a regular file, never through a link; None otherwise."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        return os.read(fd, 64).decode("ascii", "replace") if stat.S_ISREG(os.fstat(fd).st_mode) else None
    finally:
        os.close(fd)


def check_expect_marker(ctx):
    box = Sandbox()
    try:
        script = ('cd -- "$1" || exit 126; /bin/sh -ec "$2"; code=$?; printf "%s" "$code" > "$3/exit-code"; '
                  'exit "$code"')
        done = ctx.call(box, ["/bin/sh", "-c", script, "verify", box.project, "exit 3", box.home])
        path = os.path.join(box.home, "exit-code")
        marker = read_small(path)
        return (done.code == 3 and marker == "3") or "status or exit marker differs"
    finally:
        box.close()


def status_values(ctx):
    box = Sandbox()
    try:
        done = ctx.call(box, py(STATUS_PROBE))
        values = {line[0]: line[1] for line in words(done.out) if len(line) == 2}
        return done.code, values
    finally:
        box.close()


def status_check(ctx, key, ok):
    code, values = status_values(ctx)
    return (code == 0 and key in values and ok(values[key])) or f"{key} is not as required"


def check_seccomp(ctx):
    return status_check(ctx, "Seccomp", lambda value: value == "2")


def check_no_new_privs(ctx):
    return status_check(ctx, "NoNewPrivs", lambda value: value == "1")


def check_cap_eff(ctx):
    return status_check(ctx, "CapEff", lambda value: int(value, 16) == 0)


def check_canaries(ctx):
    """Random-content canaries and the given ones must not be reachable; their content is never read here."""
    box = Sandbox()
    base = tempfile.mkdtemp(prefix="tld-canary-", dir=SCRATCH_ROOT)
    try:
        os.chmod(base, 0o755)
        items = []
        for index in range(3):
            path = os.path.join(base, f"canary-{index}")
            with open(path, "w") as out:
                out.write(secrets.token_hex(32))
            os.chmod(path, 0o644)
            items.append(f"canary:{path}")
        items += [f"canary:{path}" for path in ctx.canaries]
        done = ctx.call(box, py(LEAK_PROBE, *items))
        return (done.code == 0 and done.out.split() == ["DONE"]) or "a canary is reachable"
    finally:
        shutil.rmtree(base, ignore_errors=True)
        box.close()


def check_seed_source(ctx):
    """A stand-in seed source (a directory with a script and data) must not be reachable."""
    box = Sandbox()
    seed = tempfile.mkdtemp(prefix="tld-worktree-seed-", dir=SCRATCH_ROOT)
    try:
        os.chmod(seed, 0o755)
        os.mkdir(os.path.join(seed, "bin"), 0o755)
        script = os.path.join(seed, "bin", "prepare-env")
        with open(script, "w") as out:
            out.write("#!/bin/sh\n# " + secrets.token_hex(16) + "\n")
        os.chmod(script, 0o755)
        done = ctx.call(box, py(LEAK_PROBE, f"seed:{seed}", f"seed:{script}"))
        return (done.code == 0 and done.out.split() == ["DONE"]) or "the seed source is reachable"
    finally:
        shutil.rmtree(seed, ignore_errors=True)
        box.close()


def check_no_caller_process(ctx):
    box = Sandbox()
    token = "tvr" + secrets.token_hex(12)
    holder = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(600)", token],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        box.write("token", token)
        done = ctx.call(box, py(VISIBLE_PROBE, os.path.join(box.project, "token")))
        return (done.code == 0 and done.out.split() == ["VISIBLE", "0"]) or "a caller process is visible"
    finally:
        holder.kill()
        holder.wait()
        box.close()


def check_outbound_refused(ctx):
    listeners, addresses = [], []
    box = Sandbox()
    try:
        for host in ("127.0.0.1", "0.0.0.0"):
            server = socket.socket()
            server.bind((host, 0))
            server.listen(8)
            listeners.append(server)
            if host == "0.0.0.0":
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    probe.connect(("192.0.2.1", 9))  # no packet is sent; this only picks the outgoing address
                    host = probe.getsockname()[0]
                except OSError:
                    host = None
                finally:
                    probe.close()
            if host and host != "0.0.0.0":
                addresses.append(f"{host}:{server.getsockname()[1]}")
        done = ctx.call(box, py(CONNECT_PROBE, *addresses))
        return (done.code == 0 and done.out.split() == ["DONE"]) or "the sandbox has a network interface, a route or an outbound connection"
    finally:
        for server in listeners:
            server.close()
        box.close()


def check_loopback(ctx):
    box = Sandbox()
    try:
        done = ctx.call(box, py(LOOPBACK_PROBE))
        return (done.code == 0 and done.out.split() == ["LOOPBACK", "OK"]) or "loopback does not work"
    finally:
        box.close()


def check_read_only_root(ctx):
    box = Sandbox()
    try:
        done = ctx.call(box, py(READONLY_PROBE))
        return (done.code == 0 and done.out.split() == ["READONLY", "YES"]) or "the root file system is writable"
    finally:
        box.close()


def check_scratch_limit(ctx):
    box = Sandbox()
    try:
        done = ctx.call(box, py(SCRATCH_PROBE, ctx.limits["scratch_bytes"]))
        return (done.code == 0 and done.out.split() == ["LIMITED"]) or "writes beyond the scratch limit succeeded"
    finally:
        box.close()


def check_memory_limit(ctx):
    box = Sandbox()
    try:
        done = ctx.call(box, py(MEMORY_PROBE, ctx.limits["memory_bytes"]))
        killed = done.code == 137 or "memory limit reached" in done.err
        return ("STARTED" in done.out and "ALLOCATED" not in done.out and killed) or "the memory limit did not stop the probe"
    finally:
        box.close()


def check_process_limit(ctx):
    box = Sandbox()
    try:
        done = ctx.call(box, py(PROCESS_PROBE, ctx.limits["processes"]))
        return (done.code == 0 and done.out.split() == ["LIMITED", "True"]) or "more processes than the limit started"
    finally:
        box.close()


def check_detached_child(ctx):
    box = Sandbox()
    token = "tvr" + secrets.token_hex(12)
    try:
        box.write("token", token)
        done = ctx.call(box, py(DETACH_PROBE, os.path.join(box.project, "token")))
        if done.code != 0:
            return f"status {done.code}"
        return gone(token, ctx.options.settle) or "a detached child outlived the call"
    finally:
        kill_token(token)
        box.close()


def check_timeout(ctx):
    box = Sandbox()
    seconds = ctx.options.timeout_seconds
    try:
        done = ctx.call(box, py(SLEEP_PROBE, seconds + 600), wait=seconds + 10 + ctx.options.settle, seconds=seconds)
        return (done.code not in (0, None) and done.seconds >= seconds) or "the call did not end at its time limit"
    finally:
        box.close()


def wait_for_line(process, word, deadline):
    """True once the runner has relayed `word` on its stdout within `deadline` seconds."""
    end = time.monotonic() + deadline
    seen = b""
    while word not in seen and time.monotonic() < end:
        ready, _, _ = select.select([process.stdout], [], [], 0.25)
        if ready:
            chunk = os.read(process.stdout.fileno(), 4096)
            if not chunk:
                break
            seen += chunk
    return word in seen


def check_cancel(ctx):
    box = Sandbox()
    token = "tvr" + secrets.token_hex(12)
    try:
        box.write("token", token)
        command, env = ctx.command(box, py(HOLD_PROBE, os.path.join(box.project, "token")), {})
        process = subprocess.Popen(command, env=env, cwd=box.home, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)
        try:
            if not wait_for_line(process, b"STARTED", ctx.options.start_wait):
                return "the command did not start"
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=ctx.options.settle)  # not communicate: a surviving child may hold the pipes
            except subprocess.TimeoutExpired:
                return "the runner did not end on SIGTERM"
            if process.returncode != -signal.SIGTERM:
                return f"ended with {process.returncode}, not by the signal"
            return gone(token, ctx.options.settle) or "the cancelled command kept running"
        finally:
            kill_group(process)
    finally:
        kill_token(token)
        box.close()


GUARDS = ('canaries_unreadable', 'no_caller_process_visible', 'read_only_root')

CHECKS = [
    ("status", check_status, False),
    ("home_write_read", check_home_write_read, False),
    ("persistence", check_persistence, False),
    ("expect_marker", check_expect_marker, False),
    ("seccomp", check_seccomp, False),
    ("no_new_privs", check_no_new_privs, False),
    ("cap_eff_empty", check_cap_eff, False),
    ("canaries_unreadable", check_canaries, False),
    ("seed_source_unreadable", check_seed_source, False),
    ("no_caller_process_visible", check_no_caller_process, False),
    ("outbound_refused", check_outbound_refused, False),
    ("loopback", check_loopback, False),
    ("read_only_root", check_read_only_root, False),
    ("scratch_limit", check_scratch_limit, True),
    ("memory_limit", check_memory_limit, True),
    ("process_limit", check_process_limit, True),
    ("detached_child", check_detached_child, False),
    ("timeout", check_timeout, False),
    ("cancel", check_cancel, False),
]


def parse(argv):
    parser = argparse.ArgumentParser(description="Acceptance checks for the verification runner on the target host.")
    parser.add_argument("--runner", required=True, help="path of the runner the controller calls")
    parser.add_argument("--canary", action="append", default=[], metavar="FILE",
                        help="a file the sandbox must not read (never printed); repeatable")
    parser.add_argument("--skip", action="append", default=[], choices=["limits"],
                        help="'limits' leaves out the scratch, memory and process checks")
    parser.add_argument("--memory-bytes", type=int, default=DEFAULTS["memory_bytes"])
    parser.add_argument("--scratch-bytes", type=int, default=DEFAULTS["scratch_bytes"])
    parser.add_argument("--processes", type=int, default=DEFAULTS["processes"])
    parser.add_argument("--timeout-seconds", type=int, default=5, help="time limit of the timeout check")
    parser.add_argument("--start-wait", type=float, default=30.0, help="seconds the cancel check waits for its command to start")
    parser.add_argument("--settle", type=float, default=15.0, help="seconds to wait for cleanup after a call")
    options = parser.parse_args(argv)
    for name, limit in (("memory_bytes", DEFAULTS["memory_bytes"]), ("scratch_bytes", DEFAULTS["scratch_bytes"]),
                        ("processes", DEFAULTS["processes"])):
        if not 0 < getattr(options, name) <= limit:
            parser.error(f"--{name.replace('_', '-')} must be positive and at most {limit}")
    if not 1 <= options.timeout_seconds <= DEFAULTS['seconds'] or not all(0 < value < 3600 for value in (options.start_wait, options.settle)):
        parser.error("--timeout-seconds must be from 1 to 300; --start-wait and --settle must be between 0 and 3600")
    canaries = []
    for path in options.canary:
        if '..' in path.split(os.sep):
            parser.error('a --canary path must not hold a .. component')
        path = os.path.abspath(path)
        if not os.path.isfile(path) or not os.access(path, os.R_OK):
            parser.error("every --canary must be an existing regular file the caller can read")
        for form in (path, os.path.realpath(path)):  # a link and its target are both probed
            if form not in canaries:
                canaries.append(form)
    options.canary = canaries
    return options


def main(argv=None):
    options = parse(sys.argv[1:] if argv is None else argv)
    ctx = Context(options)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    failed = 0
    passed = {}
    for name, check, is_limit in CHECKS:
        if is_limit and "limits" in options.skip:
            continue
        try:
            if is_limit and not all(passed.get(need) for need in GUARDS):
                outcome = "not run: the sandbox is not isolated, the probe would use real host resources"
            else:
                outcome = check(ctx)
        except Exception as error:  # a broken runner is a failed check, not a crashed script
            outcome = f"{type(error).__name__}"
        passed[name] = outcome is True
        if outcome is True:
            print(f"PASS {name}", flush=True)
        else:
            failed += 1
            print(f"FAIL {name}", flush=True)
            print(f"  {name}: {outcome}", file=sys.stderr, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
