#!/bin/sh
# Installer of the verify runner. Starts and enables nothing.
#
#   install.sh [--prefix-root DIR] [--client-python PATH] --client-gid N install|uninstall
#
# --client-gid N       group id of the controller's workload; the socket belongs to this group
# --client-python PATH interpreter written into the first line of the client (default /usr/bin/python3)
# --prefix-root DIR    write below DIR and create no user or group (for tests and staging)
#
# install   creates the system user tld-verify, copies the host files, units and client, never overwrites a JSON file
# uninstall refuses while a unit is active, runs --reconcile as the service user (as root it would leave a lock the
#           service cannot open), removes all but the user, the group and the JSON files
set -eu
umask 022

SRC=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PREFIX=""
CLIENT_PYTHON="/usr/bin/python3"
CLIENT_GID=""
USER_NAME="tld-verify"
DEFAULT_GROUP="tld-verify-client"
UNITS="tld-verify-launcher.socket tld-verify-launcher.service"

say() { printf '%s\n' "install.sh: $*"; }
die() { printf '%s\n' "install.sh: $*" >&2; exit 1; }
usage() { die "usage: install.sh [--prefix-root DIR] [--client-python PATH] --client-gid N install|uninstall"; }

ACTION=""
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix-root)
            [ $# -ge 2 ] || usage
            case "$2" in *[!/]*) ;; *) die "--prefix-root must name a directory, not an empty value or only slashes" ;; esac
            PREFIX=$2; shift 2 ;;
        --client-python) [ $# -ge 2 ] || usage; CLIENT_PYTHON=$2; shift 2 ;;
        --client-gid) [ $# -ge 2 ] || usage; CLIENT_GID=$2; shift 2 ;;
        install | uninstall) [ -z "$ACTION" ] || usage; ACTION=$1; shift ;;
        *) usage ;;
    esac
done
[ -n "$ACTION" ] || usage
case "$CLIENT_GID" in '' | *[!0-9]*) die "--client-gid needs a number" ;; esac
case "$CLIENT_PYTHON" in /*) ;; *) die "--client-python must be an absolute path" ;; esac
case "$CLIENT_PYTHON" in *[!A-Za-z0-9._/+-]*) die "--client-python holds a character that is not allowed" ;; esac
case "$PREFIX" in '' | /*) ;; *) die "--prefix-root must be an absolute path" ;; esac
PREFIX=${PREFIX%/}

LIB="$PREFIX/usr/local/lib/tld-verify-runner"
ETC="$PREFIX/etc/tld-verify-runner"
CLIENT="$PREFIX/usr/local/share/tld-verify-runner/client"
UNIT_DIR="$PREFIX/etc/systemd/system"
TMPFILES="$PREFIX/etc/tmpfiles.d/tld-verify-runner.conf"
LAUNCHER_JSON="$ETC/launcher.json"
CLIENT_JSON="$CLIENT/client.json"

# The group of the socket: the existing group with this id, else a new group with a fixed name.
group_name() {
    name=""
    if command -v getent >/dev/null 2>&1; then
        name=$(getent group "$CLIENT_GID" | cut -d: -f1) || name=""
    fi
    printf '%s\n' "${name:-$DEFAULT_GROUP}"
}

# The group must carry the requested id, or the socket would go to another group.
check_group_gid() {
    command -v getent >/dev/null 2>&1 || return 0
    entry=$(getent group "$GROUP" 2>/dev/null) || return 0
    [ -n "$entry" ] || return 0
    have=$(printf '%s\n' "$entry" | cut -d: -f3)
    [ "$have" = "$CLIENT_GID" ] || die "group $GROUP exists with id $have, not $CLIENT_GID: nothing was installed"
}

# An account that already has the name must be an ordinary service account: not root, no login shell.
check_user() {
    command -v getent >/dev/null 2>&1 || return 0
    entry=$(getent passwd "$USER_NAME" 2>/dev/null) || return 0
    [ -n "$entry" ] || return 0
    uid=$(printf '%s\n' "$entry" | cut -d: -f3)
    shell=$(printf '%s\n' "$entry" | cut -d: -f7)
    [ "$uid" != 0 ] || die "the account $USER_NAME has user id 0: nothing was installed"
    case "$shell" in */nologin | */false) ;; *) die "the account $USER_NAME has a login shell: nothing was installed" ;; esac
}

ensure_identity() {
    [ -z "$PREFIX" ] || return 0
    if ! getent group "$GROUP" >/dev/null 2>&1; then
        groupadd --system --gid "$CLIENT_GID" "$GROUP"
    fi
    if ! getent passwd "$USER_NAME" >/dev/null 2>&1; then
        # A group of that name may remain from an earlier install; otherwise the account gets its own group.
        if getent group "$USER_NAME" >/dev/null 2>&1; then own_group="--gid $USER_NAME"; else own_group="--user-group"; fi
        # shellcheck disable=SC2086
        useradd --system $own_group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$USER_NAME"
    fi
}

# put MODE SOURCE DEST: a root-owned file that nobody else can write.
put() {
    mkdir -p "$(dirname -- "$3")"
    cp -- "$2" "$3.new"
    chmod "$1" "$3.new"
    if [ "$(id -u)" -eq 0 ] && [ -z "$PREFIX" ]; then chown root:root "$3.new"; fi
    mv -f -- "$3.new" "$3"
}

# put_text MODE SOURCE DEST: like put, with @CLIENT_GROUP@ filled in.
put_text() {
    mkdir -p "$(dirname -- "$3")"
    sed "s|@CLIENT_GROUP@|$GROUP|g" "$2" > "$3.new"
    chmod "$1" "$3.new"
    if [ "$(id -u)" -eq 0 ] && [ -z "$PREFIX" ]; then chown root:root "$3.new"; fi
    mv -f -- "$3.new" "$3"
}

# put_new MODE SOURCE DEST: only when DEST does not exist.
put_new() {
    if [ -e "$3" ]; then say "keeping $3"; return 0; fi
    put "$1" "$2" "$3"
}

put_tree() {
    # put_tree SOURCE_DIR DEST_DIR: the Python files of a package directory, mode 0644; anything else in DEST_DIR
    # (a module that no longer exists, a subdirectory, a bytecode cache) is removed first.
    mkdir -p "$2"
    for old in "$2"/* "$2"/.[!.]*; do
        [ -e "$old" ] || [ -L "$old" ] || continue
        case "$old" in *.py) [ -f "$1/$(basename -- "$old")" ] && [ ! -L "$old" ] && continue ;; esac
        rm -rf -- "$old"
    done
    for f in "$1"/*.py; do
        [ -f "$f" ] || continue
        put 0644 "$f" "$2/$(basename -- "$f")"
    done
}

fix_dirs() {
    # Directories created by mkdir -p follow the umask (0755); make sure of it and of the owner.
    for d in "$@"; do
        chmod 0755 "$d"
        if [ "$(id -u)" -eq 0 ] && [ -z "$PREFIX" ]; then chown root:root "$d"; fi
    done
}

do_install() {
    GROUP=$(group_name)
    case "$GROUP" in '' | *[!A-Za-z0-9_.-]*) die "the group name holds a character that is not allowed" ;; esac
    check_group_gid
    check_user
    ensure_identity
    mkdir -p "$LIB/bin" "$LIB/tld_verify_runner" "$ETC" "$CLIENT/bin" "$CLIENT/tld_verify_runner" "$UNIT_DIR" \
        "$(dirname -- "$TMPFILES")"
    fix_dirs "$LIB" "$LIB/bin" "$LIB/tld_verify_runner" "$ETC" "$(dirname -- "$CLIENT")" "$CLIENT" "$CLIENT/bin" "$CLIENT/tld_verify_runner"

    put 0755 "$SRC/bin/tld-verify-launcher" "$LIB/bin/tld-verify-launcher"
    put_tree "$SRC/tld_verify_runner" "$LIB/tld_verify_runner"

    put 0644 "$SRC/systemd/tldverify.slice" "$UNIT_DIR/tldverify.slice"
    put_text 0644 "$SRC/systemd/tld-verify-launcher.socket" "$UNIT_DIR/tld-verify-launcher.socket"
    put 0644 "$SRC/systemd/tld-verify-launcher.service" "$UNIT_DIR/tld-verify-launcher.service"
    put_text 0644 "$SRC/systemd/tmpfiles.conf" "$TMPFILES"

    # The client: its first line names the interpreter, `-I` keeps the caller's environment out of the import.
    mkdir -p "$CLIENT/bin"
    tmp=$(mktemp "${TMPDIR:-/tmp}/tld-verify-client.XXXXXX") || die "cannot prepare the client"
    { printf '#!%s -I\n' "$CLIENT_PYTHON"; tail -n +2 "$SRC/bin/tld-verify-runner"; } > "$tmp"
    put 0755 "$tmp" "$CLIENT/bin/tld-verify-runner"
    rm -f -- "$tmp"
    put_tree "$SRC/tld_verify_runner" "$CLIENT/tld_verify_runner"
    if [ -f "$SRC/acceptance/accept.py" ]; then
        mkdir -p "$CLIENT/acceptance"
        fix_dirs "$CLIENT/acceptance"
        put 0755 "$SRC/acceptance/accept.py" "$CLIENT/acceptance/accept.py"
    fi

    put_new 0644 "$SRC/config/launcher.example.json" "$LAUNCHER_JSON"
    put_new 0644 "$SRC/config/client.example.json" "$CLIENT_JSON"

    say "installed below ${PREFIX:-/}; nothing was enabled or started"
    say "edit $LAUNCHER_JSON and $CLIENT_JSON, then run systemctl daemon-reload, systemd-tmpfiles --create and enable the socket yourself"
}

active() {
    command -v systemctl >/dev/null 2>&1 || return 1
    systemctl is-active --quiet "$1"
}

# reconcile: as root, run the launcher as the service user, so its lock file belongs to that user.
reconcile() {
    if [ "$(id -u)" -eq 0 ] && getent passwd "$USER_NAME" >/dev/null 2>&1; then
        command -v runuser >/dev/null 2>&1 || die "runuser is missing, so --reconcile cannot run as $USER_NAME: nothing was removed"
        # The unit gets Docker access from SupplementaryGroups=docker; runuser must give the same group.
        primary=$(id -gn "$USER_NAME") || die "cannot read the primary group of $USER_NAME: nothing was removed"
        runuser -u "$USER_NAME" -g "$primary" -G docker -- "$LIB/bin/tld-verify-launcher" --config "$LAUNCHER_JSON" --reconcile
    else
        "$LIB/bin/tld-verify-launcher" --config "$LAUNCHER_JSON" --reconcile
    fi
}

do_uninstall() {
    for unit in $UNITS; do
        if active "$unit"; then die "$unit is active: stop it first; nothing was removed"; fi
    done
    if [ -e "$LIB" ]; then
        { [ -x "$LIB/bin/tld-verify-launcher" ] && [ -f "$LAUNCHER_JSON" ]; } ||
            die "cannot run --reconcile (launcher or launcher.json is missing): nothing was removed"
        reconcile || die "reconcile failed: nothing was removed"
    fi
    rm -rf -- "$LIB"
    for f in tldverify.slice $UNITS; do rm -f -- "$UNIT_DIR/$f"; done
    rm -f -- "$TMPFILES"
    rm -rf -- "$CLIENT/bin" "$CLIENT/tld_verify_runner" "$CLIENT/acceptance"
    rmdir -- "$ETC" "$CLIENT" 2>/dev/null || true
    say "removed; the user, the group and the JSON files stay"
}

case "$ACTION" in
    install) do_install ;;
    uninstall) do_uninstall ;;
esac
