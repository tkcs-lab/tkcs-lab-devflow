# The board on a Linux host: central deployment and migration

The `board-linux` deployment runs the board on one Linux host (for example
`tkcs-linux-1`) as a single container from a digest-pinned image, independent
of OpenCode and of any other container. The owner's page is published on
loopback `8787` and the agents' API on loopback `8788`; nothing is published
on a public interface. Public access goes through a Cloudflare Tunnel (see
`board-cloudflare.md`): the tunnel reaches only the loopback ports, so the
ports stay loopback-only.

This guide is the operator runbook for installing, migrating to, backing up
and rolling back this deployment. It uses placeholders everywhere a secret,
hostname or credential belongs: `<...>` for a value only the operator knows,
`board.example.org` for the page host name, `https://board.example.org` for
the page origin. Never paste a real token, passphrase or secret into a log,
issue, chat or commit. `TLD_BOARD_DIR` defaults to `/srv/tkcs/board`; set it
only when the host cannot use that path.

The board itself, its routes and its environment variables are documented in
`board-server.md`; the Cloudflare setup (Access on the page host, IP-limited
API host) in `board-cloudflare.md`. This guide adds only the Linux
deployment, the migration and the backup/restore procedure.

## What the deployment is

| Piece | Where |
|---|---|
| Installer mode | `install.sh board-linux` (the release `install.sh`) |
| Compose file | `deploy/board-linux/compose.yaml`, shipped stamped as the release asset `compose-linux.yaml` |
| Install directory | `/srv/tkcs/board` (override: `TLD_BOARD_DIR`) |
| Secrets | `<install dir>/.env`, mode `0600`, created once, never rewritten |
| Data volume | `tld-board-linux-data` (the `/data` volume: database and cookie-signing key) |
| Image | `ghcr.io/tkcs-lab/tld-board@sha256:<digest>` — the digest the release stamped; upgrades pull the new digest, they never pull a tag |
| Ports | `127.0.0.1:8787:8787` (owner page), `127.0.0.1:8788:8788` (agents' API) |
| Restart | `restart: unless-stopped`; the image has a `HEALTHCHECK` on `/healthz` |

The container runs as the non-root `board` user (uid 10001) from the board
image. `TLD_BOARD_API_PORT=8788` in the compose file enables the split:
the page port serves only the owner and answers `403 wrong_endpoint` to a
bearer token on a route it serves; the API port serves only sessions and ignores cookies.

## The backup tool, and the old-image problem

All backup, verification and restore commands are the three subcommands of
one entry point — note the repeated `backup` for the first one:

```sh
python -m tld.board.backup backup DB --out BACKUP [--max-schema N]
python -m tld.board.backup verify BACKUP [--max-schema N]
python -m tld.board.backup restore BACKUP --db DB [--force] [--max-schema N]
```

`backup` uses SQLite's online backup API (never a plain file copy, which can
capture a torn WAL state), verifies the copy it actually made, and writes
mode `0600`. `verify` checks integrity and the exact board schema (tables,
columns, primary keys) against the schema this code supports: a database
newer than that schema is refused no matter what `--max-schema` says — the
flag can only lower the ceiling — and a genuinely older table layout is
refused too. `restore` re-snapshots the backup into the target directory,
verifies that snapshot, and only then installs it. Publication is atomic
and no-clobber (`os.link` from a private temporary file in the same
directory), so a file created at the destination at the last moment is
never overwritten. `restore` refuses to overwrite an existing database
without `--force`, and `--force` first copies the prior database into a
unique, private `.previous-<random>` directory beside the target and
verifies the copy before touching the target. If publication fails, recovery
also refuses to overwrite an occupied destination; the error identifies the
retained original and prior snapshot. Stop and inspect those paths before
retrying or restarting the board. Restore is offline only:
stop the board first, let it checkpoint, and never delete a `-wal`/`-shm`/
`-journal` sidecar by hand — a target with sidecars is refused even with
`--force`. These guarantees assume a trusted destination directory: they
protect against races, not against a hostile local user who can write the
directory.

Images before the backup tool shipped do not contain `tld.board.backup`.
Use the pinned **new** image as a one-off helper even on the old host.
The helper needs no network and runs as uid 10001. A live backup always
uses SQLite's backup API; a stopped WAL-mode database needs the private
staging procedure below. Never delete source sidecars to make a backup work.

## Before you start (operator)

- Identify the source container, named volume at `/data`, installation
  directory, host, image configuration ID and available repository digest.
  The `.Image` field of `docker inspect` is a local image ID, not a
  registry manifest digest. Keep the actual original image available.
- Obtain the reviewed release and its digest-pinned board image on both
  hosts. The helper must be compatible with the source database schema.
- Arrange an exclusive maintenance window for cutover and reversal: disable
  incoming clients, stop the relevant service and exclude all other writers,
  including manual helpers and host processes. Docker container checks
  alone cannot prove that a host process has no open database handle.
- Reserve space for the source database, its WAL, the private staging copy,
  the standalone backup and a separate restored volume. Use a private
  backup directory outside the installation directory. The helper's
  temporary directory is inside its disposable container by default.
- Do not use any existing production volume as a rehearsal or rollback
  destination. Run the synthetic tests first.

The examples below use Bash and GNU/Linux host utilities. Adapt the
host-side commands and rehearse them separately on a non-Linux source. Set the variables for the host
and phase you are actually operating on. Quoted values such as
`REPLACE_WITH_SOURCE_CONTAINER` are placeholders to replace, not commands
to execute unchanged. `sudo` is for the host administrator; use an approved
Docker-capable operator account where applicable. Do not put credentials in
these variables or shell history.

```bash
SOURCE_DIR='REPLACE_WITH_SOURCE_COMPOSE_DIRECTORY'
SOURCE_CONTAINER='REPLACE_WITH_SOURCE_CONTAINER'
NEW_IMAGE='ghcr.io/tkcs-lab/tld-board@sha256:REPLACE_WITH_RELEASE_DIGEST'
BACKUP_DIR=/srv/tkcs/board-backups
TARGET_DIR=/srv/tkcs/board
TARGET_VOLUME=tld-board-linux-data
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
BASELINE="baseline-$STAMP.sqlite3"
FINAL="final-$STAMP.sqlite3"

sudo docker inspect "$SOURCE_CONTAINER" --format \
  '{{.Name}} {{.Image}} {{range .Mounts}}{{.Type}} {{.Name}} {{.Destination}}{{println}}{{end}}'
SOURCE_VOLUME=$(sudo docker inspect "$SOURCE_CONTAINER" --format \
  '{{range .Mounts}}{{if and (eq .Destination "/data") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}')
test -n "$SOURCE_VOLUME" || exit 1
sudo docker volume inspect "$SOURCE_VOLUME" >/dev/null || exit 1
OLD_ID=$(sudo docker inspect "$SOURCE_CONTAINER" --format '{{.Image}}')
sudo docker image inspect "$OLD_ID" --format '{{.Id}} {{json .RepoDigests}}'
sudo docker image inspect "$NEW_IMAGE" >/dev/null || exit 1
sudo install -d -m 0700 -o 10001 -g 10001 "$BACKUP_DIR"
```

Run commands with failure handling (`set -euo pipefail` in a dedicated
Bash script or subshell). Stop on any failed command. Record these variables
and the image identity in private operator evidence. When changing hosts,
set the same snapshot names, expected hashes and helper digest explicitly;
never recompute a filename based on the receiving host's clock.

### Online backup helper (source still running)

```bash
online_backup() {
  test "$(sudo docker inspect -f '{{.State.Status}}' "$SOURCE_CONTAINER")" = running || return 1
  sudo docker volume inspect "$SOURCE_VOLUME" >/dev/null || return 1
  sudo docker run --rm --network none --user 10001:10001 \
    --cap-drop ALL --security-opt no-new-privileges \
    -v "$SOURCE_VOLUME:/data:ro" -v "$BACKUP_DIR:/backups:rw" \
    "$NEW_IMAGE" python -m tld.board.backup backup /data/board.sqlite3 \
    --out "/backups/$1"
}
verify_backup() {
  sudo docker run --rm --network none --user 10001:10001 \
    --cap-drop ALL --security-opt no-new-privileges \
    -v "$BACKUP_DIR:/backups:ro" "$NEW_IMAGE" \
    python -m tld.board.backup verify "/backups/$1"
}
```

A live source may keep its WAL and SHM accessible while the helper reads.
If the read-only helper fails, stop and investigate; do not copy the live
main file or silently change the source mount to read-write.

### Offline backup helper (all source writers stopped)

A stopped SQLite database can retain WAL journal mode even without
sidecars. A direct `mode=ro` connection on a read-only volume can fail;
opening it on a writable volume can also recreate the WAL/SHM. Instead,
copy the **offline** database and its WAL, if present, into a private
staging directory; rebuild the transient SHM there, check integrity and
switch only the staged copy to DELETE journal mode. Then call the shipped
backup API to validate and publish a standalone snapshot. Refuse a rollback
journal or non-regular file; do not try to repair the original. This is not
a fallback for live backup.

The function requires the actual stopped source container and its volume.
Use it for final migration snapshots and for post-cutover reversal, with
`SOURCE_CONTAINER` and `SOURCE_VOLUME` set to the board being stopped.
It checks that source files remain unchanged, but this check does not replace
exclusive quiescence. Keep clients disabled throughout.

```bash
offline_backup() {
  local mounted running
  mounted=$(sudo docker inspect "$SOURCE_CONTAINER" --format \
    '{{range .Mounts}}{{if and (eq .Destination "/data") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}') || return 1
  test "$mounted" = "$SOURCE_VOLUME" || return 1
  test "$(sudo docker inspect -f '{{.State.Status}}' "$SOURCE_CONTAINER")" = exited || return 1
  sudo docker volume inspect "$SOURCE_VOLUME" >/dev/null || return 1
  running=$(sudo docker ps -q --filter "volume=$SOURCE_VOLUME") || return 1
  test -z "$running" || return 1
  sudo docker run --rm -i --network none --user 10001:10001 \
    --cap-drop ALL --security-opt no-new-privileges \
    -v "$SOURCE_VOLUME:/data:ro" -v "$BACKUP_DIR:/backups:rw" \
    "$NEW_IMAGE" python - "$1" <<'PY'
import hashlib
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path
from tld.board.backup import backup, inspect

src = Path("/data/board.sqlite3")
name = sys.argv[1]
if Path(name).name != name or not name.endswith(".sqlite3"):
    raise SystemExit("Invalid backup filename")
out = Path("/backups") / name

def require(condition, message):
    if not condition:
        raise SystemExit(message)

def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def inventory():
    result = {}
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = Path(str(src) + suffix)
        if os.path.lexists(p):
            info = p.lstat()
            require(stat.S_ISREG(info.st_mode), f"Not a regular file: {p}")
            result[suffix] = (info.st_size, sha256(p))
    return result

before = inventory()
require("" in before, "Missing source database")
require("-journal" not in before, "Rollback journal present: investigate")
require(not os.path.lexists(out), "Backup destination already exists")
with tempfile.TemporaryDirectory() as tmp:
    stage = Path(tmp) / src.name
    for suffix in ("", "-wal"):
        if suffix not in before:
            continue
        p = Path(str(stage) + suffix)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as target, Path(str(src) + suffix).open("rb") as source:
            shutil.copyfileobj(source, target)
        require(sha256(p) == before[suffix][1], "Staging copy differs")
    require(inventory() == before, "Source changed during copy")
    db = sqlite3.connect(stage.as_uri() + "?mode=rw", uri=True)
    try:
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                "Staged integrity check failed")
        require(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete",
                "Staged journal conversion failed")
    finally:
        db.close()
    require(inventory() == before, "Source changed during recovery")
    backup(str(stage), str(out))
require(inventory() == before, "Source changed: do not use this snapshot")
require(stat.S_IMODE(out.stat().st_mode) == 0o600, "Unexpected backup permissions")
print(inspect(str(out)))
print("sha256", sha256(out))
print("SOURCE_UNCHANGED_PASS")
PY
}
```

Any failure means the snapshot is not accepted. Quarantine an output from
a failed run and investigate rather than reusing its name. Always verify
the published snapshot separately with `verify_backup`.

### Logical content check (standalone snapshot or offline restored copy)

Compare schema and all six tables, not only record counts. This digest
includes reports, dismissals and revoked sessions without printing their
contents. Use the same helper image for both comparisons. Do not point
this command at a live WAL database or a database with sidecars.

```bash
content_digest() {
  sudo docker run --rm --network none --user 10001:10001 \
    --cap-drop ALL --security-opt no-new-privileges \
    -v "$1:/data:ro" "$NEW_IMAGE" python -c '
import hashlib, sqlite3, sys
from pathlib import Path
from tld.board.backup import inspect
p = Path(sys.argv[1])
inspect(str(p))
c = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)
try:
    tables = ("asks", "dismissals", "records", "reports", "revoked_sessions", "usage_samples")
    data = [(t, sorted(c.execute("SELECT * FROM " + t).fetchall(), key=repr)) for t in tables]
    print(hashlib.sha256(repr(data).encode()).hexdigest())
finally:
    c.close()' "/data/$2"
}
```

## The 11 migration steps

### 1. Inventory (operator)

Inventory a live source by taking an online snapshot first, not by opening
its live database with standalone `verify`. Record schema, counts and image
identity. Save the verified inventory separately from the baseline.

```bash
online_backup "inventory-$STAMP.sqlite3"
verify_backup "inventory-$STAMP.sqlite3"
```

### 2. Prepare the target (operator)

Use a new installation directory with no existing `.env` and a new target
volume. Do not run the installer over an existing production deployment:
if its `.env` already has an owner passphrase and origin, it starts the
board automatically. Obtain the installer from a reviewed, pinned release
and verify the release assets according to the release instructions.

```bash
export TLD_BOARD_DIR="$TARGET_DIR"
INSTALLER='REPLACE_WITH_VERIFIED_RELEASE_INSTALLER_PATH'
test ! -e "$TARGET_DIR/.env" || exit 1
test ! -L "$TARGET_DIR/.env" || exit 1
if sudo docker volume inspect "$TARGET_VOLUME" >/dev/null 2>&1; then
  echo "Target volume already exists; stop and inspect"
  exit 1
fi
sh "$INSTALLER" board-linux
```

Run the installer as an authorized Docker-capable operator with write
permission to the target directory. The fresh `.env` has an empty
passphrase and origin, so the installer pulls the image and does not start
the board. Edit the file privately (mode `0600`): set an owner passphrase
of at least 16 characters, different from the session token (at least 24
characters), and the actual HTTPS `TLD_BOARD_PUBLIC_ORIGIN`. Preserve
existing credentials if approved by the owner; coordinate any rotation
with clients. Leave the API port 8788. Confirm the installed Compose image
equals the approved `NEW_IMAGE` and no target board is running. Do not
expose either target endpoint yet.

### 3. Baseline backup of the source (operator)

```bash
online_backup "$BASELINE"
```

Keep the unique `baseline-<date>` and `final-<date>` snapshot names separate.
Record the baseline SHA-256 printed by the tool. Keep the baseline after
cutover and after reversal; it is not the final write set.

### 4. Verify the baseline backup (operator)

```bash
verify_backup "$BASELINE"
content_digest "$BACKUP_DIR" "$BASELINE"
```

A corrupt file, wrong table layout or unsupported newer schema blocks
migration. An older incompatible layout also blocks migration. Do not
upgrade the only original database in place to get past this check. First
preserve the complete offline source volume (database, sidecars and cookie
secret) and original image in a private recoverable backup, then separately
rehearse a supported upgrade on a copy. That older-schema upgrade is outside
this migration procedure. A higher `--max-schema` cannot waive the ceiling.

### 5. Quiesce the source (operator)

Warn clients; a disconnected client may fail or use its own fallback.
Disable incoming writes, keep target routing disabled, and stop only the
source. Verify that no other process is using the source volume. Preserve
its container and volume for abort and recovery.

```bash
cd "$SOURCE_DIR"
sudo docker compose stop board
test "$(sudo docker inspect -f '{{.State.Status}}' "$SOURCE_CONTAINER")" = exited
```

### 6. Final snapshot and restore (operator)

On the source host, use the staged offline helper, not the live helper or
`docker compose exec` on the stopped board.

```bash
offline_backup "$FINAL"
verify_backup "$FINAL"
EXPECTED_SHA256=$(sudo sha256sum "$BACKUP_DIR/$FINAL" | awk '{print $1}')
EXPECTED_CONTENT=$(content_digest "$BACKUP_DIR" "$FINAL")
printf 'SHA256=%s\nCONTENT_SHA256=%s\n' "$EXPECTED_SHA256" "$EXPECTED_CONTENT"
```

If the hosts differ, transfer **both** baseline and final snapshots over
an authenticated SSH channel. Record the expected hash for each separately.
The backup directory belongs to uid 10001 and is private: ordinary `scp`
access to it is not expected. Use a private operator-owned staging directory
on each host. For each snapshot, set `SNAP` and `EXPECTED_SHA256` to the
recorded filename and hash. On the source host:

```bash
SNAP="$FINAL"  # repeat separately for the baseline with its own hash
SEND=$(mktemp -d "$HOME/board-send.XXXXXXXX")
chmod 700 "$SEND"
sudo install -m 0600 -o "$(id -u)" -g "$(id -g)" \
  "$BACKUP_DIR/$SNAP" "$SEND/$SNAP"
printf '%s  %s\n' "$EXPECTED_SHA256" "$SEND/$SNAP" | sha256sum -c -
printf 'Authenticated SCP source path: %s\n' "$SEND/$SNAP"
```

On the target host (configure and verify the SSH host key beforehand):

```bash
SOURCE_SSH='REPLACE_WITH_OPERATOR_AT_SOURCE_HOST'
REMOTE_FILE='REPLACE_WITH_PRINTED_SOURCE_PATH'
# Set SNAP and EXPECTED_SHA256 from the source evidence, not from the clock.
RECV=$(mktemp -d "$HOME/board-recv.XXXXXXXX")
chmod 700 "$RECV"
scp "$SOURCE_SSH:$REMOTE_FILE" "$RECV/$SNAP"
chmod 600 "$RECV/$SNAP"
printf '%s  %s\n' "$EXPECTED_SHA256" "$RECV/$SNAP" | sha256sum -c -
sudo install -d -m 0700 -o 10001 -g 10001 "$BACKUP_DIR"
# Publish without overwriting an existing backup; stage on the same filesystem.
PART=$(sudo mktemp "$BACKUP_DIR/.incoming.XXXXXXXX")
sudo install -m 0600 -o 10001 -g 10001 "$RECV/$SNAP" "$PART"
printf '%s  %s\n' "$EXPECTED_SHA256" "$PART" | sudo sha256sum -c -
sudo ln -T -- "$PART" "$BACKUP_DIR/$SNAP"
sudo rm -- "$PART"
verify_backup "$SNAP"
```

Remove the exact private SEND and RECV staging copies after the receiving
host verifies each snapshot. Never relax the backup directory permissions
for transfer. On same-host migration no SCP is needed. The receiving host
must independently check the final byte hash and content digest against
source evidence before restore. Reset `EXPECTED_SHA256` to the final hash
if you transferred the baseline last. Use the approved final snapshot only.

```bash
printf '%s  %s\n' "$EXPECTED_SHA256" "$BACKUP_DIR/$FINAL" | sudo sha256sum -c -
verify_backup "$FINAL"
test "$(content_digest "$BACKUP_DIR" "$FINAL")" = "$EXPECTED_CONTENT" || exit 1
cd "$TARGET_DIR"
sudo docker compose ps -a
# Target must be stopped; confirm intended image and volume in Compose first.
if sudo docker volume inspect "$TARGET_VOLUME" >/dev/null 2>&1; then
  echo "Target volume already exists; stop and inspect"
  exit 1
fi
sudo docker compose run --rm --no-deps \
  -v "$BACKUP_DIR:/backups:ro" board \
  python -m tld.board.backup restore "/backups/$FINAL" --db /data/board.sqlite3
```

Restore into a new target volume; do not use `--force` as a default. If a
prior target exists, stop and use a distinct volume or explicitly approve a
separate recovery procedure. A target with sidecars is refused even with
`--force`. The `.secret` cookie-signing file is not included in the backup;
the owner logs in again after migration.

### 7. Cloudflare setup (operator, with the Cloudflare account)

Follow `board-cloudflare.md`: a public host name for the page behind
Cloudflare Access, and an API host name limited to the client IP ranges,
both tunnelled to the loopback ports (`127.0.0.1:8787` and
`127.0.0.1:8788`). The page host name goes in
`TLD_BOARD_PUBLIC_ORIGIN` (step 2). Do not publish the loopback ports on
the host firewall; the tunnel is the only public path. Cloudflare Access
and IP rules are operator-controlled and client-specific: a Claude IP
rule does not cover Codex or local clients — set the API host's rules
for each client class explicitly.

### 8. Verify the restored copy offline, then start (operator)

Restore and verification happen **before** the target is started or
exposed. Confirm the named target volume is the intended volume and no
container is running against it. Verify the restored copy offline:

```bash
sudo docker volume inspect "$TARGET_VOLUME" >/dev/null
RUNNING=$(sudo docker ps -q --filter "volume=$TARGET_VOLUME")
test -z "$RUNNING"
sudo docker run --rm --network none --user 10001:10001 \
  -v "$TARGET_VOLUME:/data:ro" "$NEW_IMAGE" \
  python -m tld.board.backup verify /data/board.sqlite3
test "$(content_digest "$TARGET_VOLUME" board.sqlite3)" = "$EXPECTED_CONTENT" || exit 1
cd "$TARGET_DIR"
sudo docker compose up -d
sudo docker compose ps
curl -fsS http://127.0.0.1:8787/healthz
curl -fsS http://127.0.0.1:8788/healthz
```

`/healthz` is anonymous on both ports and proves only that the listener
responds. Keep normal clients disabled until an authorized owner login and
one controlled session write have been tested. Confirm migrated records,
asks, usage and reports. On the split listeners, check these exact cases:

- `GET /api/records` with a bearer token on 8787: `403 wrong_endpoint`.
- `GET /api/records` without credentials on either port: `401`.
- `GET /api/records` with only the owner cookie on 8788: `401`.
- Owner-only `POST /api/asks/{id}/answer` on 8788: `404`.
- Session-only `PUT /api/records/{id}` on 8787: `404`.

A route or method not served by an endpoint must not succeed. Validate the
actual deployed routing and authentication, not merely health checks. If a
controlled write has reached the target, an abort must preserve that write
using the reversal procedure below.

### 9. Cut over clients (operator)

Move the remaining clients from the old address to the API host name
(`TLD_BOARD_URL=https://<api-host>`) with the new token, one client at a
time, confirming each write. Keep the source stopped; do not run both
boards against one database. Preserve existing client credentials and
config where the owner explicitly wants them; if a token must change,
transfer or rotate it through the owner, not unconditionally — a
rotation that invalidates a working client is a cutover failure of its
own.

### 10. Local worker access (operator decision; API only)

An isolated local OpenCode worker on a bridge network cannot reach the
loopback ports: `127.0.0.1` inside the worker is the worker itself, and
the board's `docker compose` network is separate. Do not solve this by
publishing a port on a host interface or by joining the worker to the
board's network. The minimal approved mechanism is one of:

- **A dedicated loopback-forwarding proxy** the operator installs on the
  host: it listens on an address the worker bridge can reach and forwards
  only to `127.0.0.1:8788` (the API port). The owner port `8787` is never
  forwarded. The proxy adds no authentication — the API port's bearer
  token still governs — and it is the operator's to configure, test and
  remove.
- **Or an SSH tunnel** from the worker to the host, forwarding only
  `8788`, with the worker's SSH key restricted to that tunnel.

Whichever mechanism is chosen, verify before use: anonymous `GET
/healthz` on the forwarded address answers `200`; a request without a
bearer token to a protected route answers `401`; a valid bearer token
to the owner-only answer route answers `404`; and `8787` is
unreachable through the forwarding address. The worker must not
gain egress to unrelated services, the Docker socket, or the host.
These are operator changes to host configuration; this repository
ships no proxy, tunnel, firewall or network change for it.

### 11. Post-migration verification (operator)

- `docker compose ps` shows the container healthy; `docker compose logs
  board` shows no refusal lines.
- The owner login works and an agent write round-trips. Verify expected
  migrated content and subsequent writes; counts may change under live traffic.
- Keep the stopped source container, source volume, original image and
  both backups until the agreed retention window ends. Do not remove
  them automatically; they are recovery evidence.

## Backup and restore (routine use)

Use `online_backup` for a running board or `offline_backup` for an
exclusively stopped board, with the variables set to that board. Choose a
fresh filename and run `verify_backup` afterwards. Keep backups private
and retain the recorded hashes. The tool refuses overwrite and unsupported
schema; it does not migrate an incompatible database.

For restoration, prefer a new volume. An explicitly approved offline
`--force` restore into an existing database retains a private previous
snapshot and refuses sidecars. Do not remove sidecars by hand or restart
until restoration and content checks succeed. An occupied recovery path
is a stop condition, not permission to overwrite it.

## Rehearsal, abort, reversal

- **Rehearsal:** use disposable synthetic volumes, isolated containers
  and synthetic credentials only. Never publish ports or use production
  volumes. See the acceptance checklist below.
- **Pre-cutover abort (no target writes):** stop the target and confirm it
  cannot serve clients; resume the unchanged source only after verifying
  its state. Keep both backups and the target volume. If any target write
  was accepted (including smoke-test writes), treat it as a reversal.
- **Target restore before writes:** restore the accepted final snapshot
  into a separate target volume and verify it before starting the target.
  Do not start the source as part of this target-restore operation.
- **Reversal after target writes:** stop incoming target traffic and
  all target writers. Preserve the target's latest database with
  `offline_backup` (set `SOURCE_CONTAINER` and `SOURCE_VOLUME` to the
  stopped target), verify it and record both digests. Transfer it to the
  original host using step 6 if necessary. Keep the original source
  volume and the new target volume untouched. Restore into a **new**
  rollback volume using the new helper image, because the old image
  may not have `tld.board.backup`. Verify the restored copy, including
  logical digest, before starting the old image.

Example on the original host, with the approved rollback snapshot and
its recorded `EXPECTED_SHA256`, `EXPECTED_CONTENT`, `NEW_IMAGE`, `OLD_ID`
and `BACKUP_DIR` set. `REVERSAL` is the transferred post-cutover snapshot's
filename. The original service must stay stopped. Choose an unused volume:

```bash
REVERSAL='REPLACE_WITH_VERIFIED_REVERSAL_FILENAME.sqlite3'
ROLLBACK_VOLUME="tld-board-rollback-$(date -u +%Y%m%dT%H%M%SZ)"
if sudo docker volume inspect "$ROLLBACK_VOLUME" >/dev/null 2>&1; then
  echo "Rollback volume already exists; stop"
  exit 1
fi
printf '%s  %s\n' "$EXPECTED_SHA256" "$BACKUP_DIR/$REVERSAL" | sudo sha256sum -c -
verify_backup "$REVERSAL"
test "$(content_digest "$BACKUP_DIR" "$REVERSAL")" = "$EXPECTED_CONTENT" || exit 1
sudo docker volume create "$ROLLBACK_VOLUME"
sudo docker run --rm --network none --user 10001:10001 \
  -v "$ROLLBACK_VOLUME:/data" -v "$BACKUP_DIR:/backups:ro" \
  "$NEW_IMAGE" python -m tld.board.backup restore "/backups/$REVERSAL" \
  --db /data/board.sqlite3
test "$(content_digest "$ROLLBACK_VOLUME" board.sqlite3)" = "$EXPECTED_CONTENT" || exit 1
```

Test the original pinned image on the separate restored copy before routing
any real clients to it. The old server must start, authenticate an owner
and session, and return the latest record versions. Take another offline
snapshot after this check and compare its logical digest, accounting for
any explicitly authorized writes. If the old version cannot open the
snapshot without losing data, stop reversal and retain the new state; do
not replay only selected API records as a substitute for the database.
After approval, configure the old deployment to mount the verified new
rollback volume (not the stale original volume), use the original pinned
image and approved private credentials, verify its effective Compose
configuration, then enable exactly one writer. Routing changes and
cookie-signing secrets remain operator-controlled; fresh owner login is
expected when the cookie secret changes. Do not start both boards.

## Upgrades

Run the installer again (`install.sh board-linux`): it overwrites
`compose.yaml` with the new stamped file, pulls the new digest, and
restarts. `compose.override.yaml` and `.env` are never touched. Before
upgrading the image, take a routine backup (above) and verify it with
the new image; a schema newer than the new image's supported schema
is refused, and a genuinely older layout requires the separately
rehearsed upgrade and original-state preservation described in step 4.

## Testing this procedure with synthetic data first

Do not rehearse on the real source. The operator acceptance gate uses
reviewed old and new images, synthetic credentials, unique containers and
three or more distinct volumes. Use `--network none`, no published ports,
uid 10001 and `docker exec` only while the test server is running. Keep
all synthetic evidence until reviewed; remove only explicitly named
rehearsal resources afterwards.

Record the following evidence for the actual images to be deployed:

1. Both image builds and imports succeed as non-root. Record image IDs and
   base-image digest; do not use source trees with unreadable package files.
2. Start the old server; seed records, asks, usage samples, reports,
   dismissals and revoked sessions. Require nonempty content in all six
   tables for the synthetic test. Check the source health endpoint.
3. While it runs, create and verify a baseline with `online_backup`.
   Commit an additional record through the source API. Stop source writers.
4. Exercise `offline_backup` on the stopped WAL-mode database, including
   existing WAL/SHM when present. Verify source hashes do not change and
   the snapshot contains the final committed write. A zero-byte WAL rehearsal
   does not establish recovery of a nonempty WAL on that host. If the real
   stopped source contains a nonempty WAL, validate that recovery case
   independently before accepting the migration snapshot.
5. Restore into a distinct target volume, verify and compare all six tables.
   Start the new server with split listeners. Verify both health endpoints,
   authenticated owner reads, session writes and the negative access cases
   in step 8. Commit another change and record its version.
6. Stop the new server; create and verify a staged reversal snapshot.
   Restore it into a fresh rollback volume. Start the old image against
   the restored data. Verify owner and session authentication, the
   post-cutover record version and complete logical content. Stop it.
7. Verify only rehearsal resources were used and that the original
   synthetic source and target volumes were not replaced. Retain the logs,
   snapshot hashes and image identities. If source and target are on
   different hosts, rehearse authenticated transfer and receiving-side
   verification as well.

The repository tests verify the backup implementation and split listeners;
passing those tests does not establish the Docker or cross-host gate.
A Docker rehearsal using a different image, a different old schema or
another host is evidence only for the configuration actually tested.

## Elevated and manual-authorization operations

The operator steps above assume a user that can write the install
directory and run `docker compose`. These are **not** done by the
installer and need separate, explicit authorization by the host
administrator:

- Creating `/srv/tkcs/board` and the backup directory, and setting their
  ownership/permissions (for example `install -d -m 0700 -o <operator> …`).
- Installing or updating Docker and the compose plugin on the host.
- Any firewall, host networking, or system service change, including
  the worker forwarding proxy or SSH tunnel in step 10.
- Cloudflare account/zone changes, tunnel credentials, Access policies
  and DNS records (steps 7 and 9 are the operator's Cloudflare steps;
  the account changes themselves are manual).
- Making the image package public on first release, or any registry
  publishing.

No step in this guide deploys, pushes, merges or changes another host.
