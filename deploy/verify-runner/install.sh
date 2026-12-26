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
#
# Every check comes before the first change: a refusal ("nothing was changed") leaves the host as it was. Each
# destination and every directory above it must be a real directory (never a link) of root, or of the user who runs a
# --prefix-root install, that group and others cannot write; only above the --prefix-root directory a sticky directory
# such as /tmp is accepted. Files are written to new names made by mktemp in their own directory and renamed into place.
set -eu
umask 022

SRC=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PREFIX=""
CLIENT_PYTHON="/usr/bin/python3"
CLIENT_GID=""
USER_NAME="tld-verify"
DEFAULT_GROUP="tld-verify-client"
UNITS="tld-verify-launcher.socket tld-verify-launcher.service"
PACKAGE="tld_verify_runner"
# The effective user as the kernel sees this shell: the owner of its /proc entry. Files and directories of the
# installation may belong to root or, for a --prefix-root install by an unprivileged user, to that user; nobody else.
ME=$(stat -c %u "/proc/$$" 2>/dev/null) || ME=""
case "$ME" in '' | *[!0-9]*) printf '%s\n' "install.sh: cannot tell which user runs the script" >&2; exit 1 ;; esac
TEMPS=""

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
need_getent() {
    command -v getent >/dev/null 2>&1 && return 0
    [ -n "$PREFIX" ] || die "getent is required to check the accounts: nothing was changed"
    return 1
}

check_group_gid() {
    need_getent || return 0
    entry=$(getent group "$GROUP" 2>/dev/null) || return 0
    [ -n "$entry" ] || return 0
    have=$(printf '%s\n' "$entry" | cut -d: -f3)
    [ "$have" = "$CLIENT_GID" ] || die "group $GROUP exists with id $have, not $CLIENT_GID: nothing was changed"
}

# An account that already has the name must be an ordinary service account: not root, no login shell, not in the root
# group, and in no group besides its own primary group (the unit adds docker itself with SupplementaryGroups=).
check_user() {
    need_getent || return 0
    entry=$(getent passwd "$USER_NAME" 2>/dev/null) || entry=""
    if [ -z "$entry" ]; then
        # useradd would give the new account the existing group of that name as its primary group
        own=$(getent group "$USER_NAME" 2>/dev/null) || own=""
        [ -z "$own" ] || [ "$(printf '%s\n' "$own" | cut -d: -f3)" != 0 ] ||
            die "the group $USER_NAME has group id 0: nothing was changed"
        return 0
    fi
    uid=$(printf '%s\n' "$entry" | cut -d: -f3)
    gid=$(printf '%s\n' "$entry" | cut -d: -f4)
    shell=$(printf '%s\n' "$entry" | cut -d: -f7)
    [ "$uid" != 0 ] || die "the account $USER_NAME has user id 0: nothing was changed"
    case "$gid" in '' | *[!0-9]*) die "the account $USER_NAME has no numeric primary group: nothing was changed" ;; esac
    [ "$gid" != 0 ] || die "the account $USER_NAME has the primary group 0: nothing was changed"
    primary=$(getent group "$gid" 2>/dev/null | cut -d: -f1) || primary=""
    [ "$primary" = "$USER_NAME" ] ||
        die "the primary group of the account $USER_NAME is ${primary:-group id $gid}, not its own group $USER_NAME: nothing was changed"
    case "$shell" in */nologin | */false) ;; *) die "the account $USER_NAME has a login shell: nothing was changed" ;; esac
    all=$(getent group) || die "cannot list the groups to check $USER_NAME: nothing was changed"
    extra=$(printf '%s\n' "$all" | awk -F: -v user="$USER_NAME" -v gid="$gid" '
        $3 != gid { n = split($4, members, ","); for (i = 1; i <= n; i++) if (members[i] == user) print $1 }')
    [ -z "$extra" ] || die "the account $USER_NAME is a member of other groups ($(printf '%s' "$extra" | tr '\n' ' ')): nothing was changed"
}

# -- checks before any change ------------------------------------------------------------------------------------

# check_dir PATH ROLE: a real directory of root (or of the user of a --prefix-root install) that group and others
# cannot write. ROLE "above" (a directory above the --prefix-root directory) may be writable by others when sticky.
check_dir() {
    [ ! -L "$1" ] || die "$1 is a symbolic link: nothing was changed"
    [ -d "$1" ] || die "$1 is not a directory: nothing was changed"
    info=$(stat -c '%u %a' -- "$1") || die "cannot inspect $1: nothing was changed"
    owner=${info% *}
    perm=$((0${info#* }))
    [ "$owner" = 0 ] || [ "$owner" = "$ME" ] || die "$1 belongs to user $owner, not root: nothing was changed"
    if [ $((perm & 18)) -ne 0 ]; then
        { [ "$2" = above ] && [ $((perm & 512)) -ne 0 ]; } || die "$1 is writable by group or others: nothing was changed"
    fi
}

# check_path DIR: the root directory and every existing component of DIR, from the top down.
check_path() {
    check_dir / above
    walked=""
    rest=${1#/}
    while [ -n "$rest" ]; do
        part=${rest%%/*}
        walked="$walked/$part"
        [ -e "$walked" ] || [ -L "$walked" ] || return 0
        role=own
        if [ -n "$PREFIX" ]; then case "$PREFIX/" in "$walked"/?*) role=above ;; esac; fi
        check_dir "$walked" "$role"
        case "$rest" in */*) rest=${rest#*/} ;; *) rest="" ;; esac
    done
}

# check_file PATH: absent, or a regular file that is not a link (it is replaced or kept, never followed), of root (or
# of the user of a --prefix-root install) and not writable by group or others.
check_file() {
    if [ -L "$1" ] || { [ -e "$1" ] && [ ! -f "$1" ]; }; then die "$1 is a link or not a regular file: nothing was changed"; fi
    [ -e "$1" ] || return 0
    info=$(stat -c '%u %a' -- "$1") || die "cannot inspect $1: nothing was changed"
    owner=${info% *}
    perm=$((0${info#* }))
    [ "$owner" = 0 ] || [ "$owner" = "$ME" ] || die "$1 belongs to user $owner, not root: nothing was changed"
    [ $((perm & 18)) -eq 0 ] || die "$1 is writable by group or others: nothing was changed"
}

# check_only DIR NAME...: DIR (when it exists) holds no entry but the names given, hidden names included.
check_only() {
    dir=$1
    shift
    [ -d "$dir" ] || return 0
    for entry in "$dir"/* "$dir"/.[!.]* "$dir"/..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        name=${entry##*/}
        found=""
        for allowed in "$@"; do [ "$name" != "$allowed" ] || found=1; done
        [ -n "$found" ] || die "$entry is not part of the installation; remove it after checking it: nothing was changed"
    done
}

# check_source: the package to copy holds only regular, unlinked .py files with module names. Python's own cache
# directory __pycache__ is never copied; any other directory, bytecode, extension module or link is refused.
check_source() {
    found=""
    for entry in "$SRC/$PACKAGE"/* "$SRC/$PACKAGE"/.[!.]* "$SRC/$PACKAGE"/..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        name=${entry##*/}
        [ "$name" != __pycache__ ] || [ -L "$entry" ] || continue
        case "$name" in
            [!A-Za-z_]* | *[!A-Za-z0-9_.]* | *.*.*) die "the source package holds $name, which is not a module: nothing was changed" ;;
            *.py) ;;
            *) die "the source package holds $name, which is not a module: nothing was changed" ;;
        esac
        { [ -f "$entry" ] && [ ! -L "$entry" ]; } || die "the source package holds $name, which is a link or not a regular file: nothing was changed"
        found=1
    done
    [ -n "$found" ] || die "the source package holds no module: nothing was changed"
}

check_install() {
    check_source
    for d in "$LIB/bin" "$LIB/$PACKAGE" "$ETC" "$CLIENT/bin" "$CLIENT/$PACKAGE" "$CLIENT/acceptance" "$UNIT_DIR" \
        "$(dirname -- "$TMPFILES")"; do
        check_path "$d"
    done
    check_only "$LIB" bin "$PACKAGE"
    check_only "$LIB/bin" tld-verify-launcher
    check_only "$CLIENT" bin "$PACKAGE" acceptance client.json
    check_only "$CLIENT/bin" tld-verify-runner
    check_only "$CLIENT/acceptance" accept.py
    for f in "$LIB/bin/tld-verify-launcher" "$UNIT_DIR/tldverify.slice" "$UNIT_DIR/tld-verify-launcher.socket" \
        "$UNIT_DIR/tld-verify-launcher.service" "$TMPFILES" "$CLIENT/bin/tld-verify-runner" \
        "$CLIENT/acceptance/accept.py" "$LAUNCHER_JSON" "$CLIENT_JSON"; do
        check_file "$f"
    done
}

check_uninstall() {
    # --reconcile runs the installed launcher, which imports the installed package: both must be root's alone
    check_only "$LIB" bin "$PACKAGE"
    check_only "$LIB/bin" tld-verify-launcher
    if [ -e "$LIB/$PACKAGE" ] || [ -L "$LIB/$PACKAGE" ]; then
        for entry in "$LIB/$PACKAGE"/* "$LIB/$PACKAGE"/.[!.]* "$LIB/$PACKAGE"/..?*; do
            [ -e "$entry" ] || [ -L "$entry" ] || continue
            case "${entry##*/}" in
                *.py) check_file "$entry"; [ -f "$entry" ] || die "$entry is not a regular file: nothing was changed" ;;
                *) die "$entry is not part of the installation; remove it after checking it: nothing was changed" ;;
            esac
        done
    fi
    for d in "$LIB/bin" "$LIB/$PACKAGE" "$ETC" "$CLIENT/bin" "$CLIENT/$PACKAGE" "$CLIENT/acceptance" "$UNIT_DIR" "$(dirname -- "$TMPFILES")"; do
        check_path "$d"
    done
    for f in "$LIB/bin/tld-verify-launcher" "$LAUNCHER_JSON" "$UNIT_DIR/tldverify.slice" \
        "$UNIT_DIR/tld-verify-launcher.socket" "$UNIT_DIR/tld-verify-launcher.service" "$TMPFILES"; do
        check_file "$f"
    done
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

# -- changes -----------------------------------------------------------------------------------------------------

# A new name made by mktemp is removed again when the script ends early.
cleanup() {
    for t in $TEMPS; do rm -rf -- "$t"; done
}
trap cleanup EXIT

own() {
    if [ "$ME" -eq 0 ] && [ -z "$PREFIX" ]; then chown root:root "$@"; fi
}

# new_file DEST: sets T to a new, empty file beside DEST (mktemp: exclusive, unpredictable name).
new_file() {
    T=$(mktemp "$(dirname -- "$1")/.tvr-new.XXXXXXXX") || die "cannot create a file beside $1"
    TEMPS="$TEMPS $T"
}

# place MODE TEMP DEST: set the mode and owner of TEMP and rename it over DEST (checked to be no directory or link).
place() {
    chmod "$1" "$2"
    own "$2"
    mv -f -- "$2" "$3"
}

# put MODE SOURCE DEST: a root-owned file that nobody else can write.
put() {
    mkdir -p "$(dirname -- "$3")"
    new_file "$3"
    cat -- "$2" > "$T"
    place "$1" "$T" "$3"
}

# put_text MODE SOURCE DEST: like put, with @CLIENT_GROUP@ filled in.
put_text() {
    mkdir -p "$(dirname -- "$3")"
    new_file "$3"
    sed "s|@CLIENT_GROUP@|$GROUP|g" "$2" > "$T"
    place "$1" "$T" "$3"
}

# put_new MODE SOURCE DEST: only when DEST does not exist.
put_new() {
    if [ -e "$3" ]; then say "keeping $3"; return 0; fi
    put "$1" "$2" "$3"
}

put_tree() {
    # put_tree SOURCE_DIR DEST_DIR: a new directory beside DEST_DIR with the Python files of the source package, mode
    # 0644, renamed into place; the old directory, with whatever else it held (a module that no longer exists, a
    # subdirectory, a bytecode cache), is moved aside and removed. DEST_DIR was checked to be no link.
    parent=$(dirname -- "$2")
    new=$(mktemp -d "$parent/.tvr-new.XXXXXXXX") || die "cannot create a directory beside $2"
    TEMPS="$TEMPS $new"
    for f in "$1"/*.py; do
        cat -- "$f" > "$new/${f##*/}"
        chmod 0644 "$new/${f##*/}"
        own "$new/${f##*/}"
    done
    chmod 0755 "$new"
    own "$new"
    if [ -d "$2" ]; then
        old=$(mktemp -d "$parent/.tvr-old.XXXXXXXX") || die "cannot create a directory beside $2"
        TEMPS="$TEMPS $old"
        mv -- "$2" "$old/$PACKAGE"
    fi
    mv -- "$new" "$2"
}

fix_dirs() {
    # Directories created by mkdir -p follow the umask (0755); make sure of it and of the owner.
    for d in "$@"; do
        chmod 0755 "$d"
        own "$d"
    done
}

do_install() {
    GROUP=$(group_name)
    case "$GROUP" in '' | *[!A-Za-z0-9_.-]*) die "the group name holds a character that is not allowed" ;; esac
    check_group_gid
    check_user
    check_install
    ensure_identity
    mkdir -p "$LIB/bin" "$ETC" "$CLIENT/bin" "$UNIT_DIR" "$(dirname -- "$TMPFILES")"
    fix_dirs "$LIB" "$LIB/bin" "$ETC" "$(dirname -- "$CLIENT")" "$CLIENT" "$CLIENT/bin"

    put 0755 "$SRC/bin/tld-verify-launcher" "$LIB/bin/tld-verify-launcher"
    put_tree "$SRC/$PACKAGE" "$LIB/$PACKAGE"

    put 0644 "$SRC/systemd/tldverify.slice" "$UNIT_DIR/tldverify.slice"
    put_text 0644 "$SRC/systemd/tld-verify-launcher.socket" "$UNIT_DIR/tld-verify-launcher.socket"
    put 0644 "$SRC/systemd/tld-verify-launcher.service" "$UNIT_DIR/tld-verify-launcher.service"
    put_text 0644 "$SRC/systemd/tmpfiles.conf" "$TMPFILES"

    # The client: its first line names the interpreter, `-I` keeps the caller's environment out of the import.
    new_file "$CLIENT/bin/tld-verify-runner"
    { printf '#!%s -I\n' "$CLIENT_PYTHON"; tail -n +2 "$SRC/bin/tld-verify-runner"; } > "$T"
    place 0755 "$T" "$CLIENT/bin/tld-verify-runner"
    put_tree "$SRC/$PACKAGE" "$CLIENT/$PACKAGE"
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
    check_uninstall
    if [ -e "$LIB" ]; then
        { [ -x "$LIB/bin/tld-verify-launcher" ] && [ -f "$LAUNCHER_JSON" ]; } ||
            die "cannot run --reconcile (launcher or launcher.json is missing): nothing was removed"
        reconcile || die "reconcile failed: nothing was removed"
    fi
    rm -rf -- "$LIB"
    for f in tldverify.slice $UNITS; do rm -f -- "$UNIT_DIR/$f"; done
    rm -f -- "$TMPFILES"
    rm -rf -- "$CLIENT/bin" "$CLIENT/$PACKAGE" "$CLIENT/acceptance"
    rmdir -- "$ETC" "$CLIENT" 2>/dev/null || true
    say "removed; the user, the group and the JSON files stay"
}

case "$ACTION" in
    install) do_install ;;
    uninstall) do_uninstall ;;
esac
