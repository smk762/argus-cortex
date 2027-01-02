#!/bin/sh
# Sets up a Linux host's shared Argus settings: one file, /etc/argus/suite.env, that every Argus service here can read,
# in a container or not, and no other local user can. Run it once, before the first service. It needs no Python.
#
#   sh setup-host.sh           show what is missing, ask once, then do it (with sudo where root is needed)
#   sh setup-host.sh --check   show what is missing and change nothing (exit 0: nothing is, 1: something is)
#
# Options:  --token-for SERVICE   add a random ARGUS_<SERVICE>_API_TOKEN unless it has a value (lens, curator, ...;
#                                 repeat it for more)
#           --gpu-lock            also make the directory for the GPU lock that GPU services share
#           --move-own            start the shared file from your own ~/.config/argus/suite.env, and remove that one
#           --yes                 don't ask
#
# Running it again changes only what is still wrong. It never changes or removes a value, and never shows one.
# It starts no service. The same steps by hand: docs/paved-roads.md, section 3b, in
# https://github.com/smk762/argus-cortex
set -eu
umask 022
LC_ALL=C
PATH=$PATH:/usr/sbin:/sbin # groupadd and usermod, which an ordinary user's PATH may lack
export LC_ALL PATH

# argus_cortex.settings and argus_cortex.gpu own these values; tests/test_setup_host.py compares them.
GROUP=argus
GID=8120
DIR=/etc/argus
FILE=$DIR/suite.env
LOCK_DIR=/run/argus-gpu
LOCK_MODE=3770
LOCK_CONF=/etc/tmpfiles.d/argus-gpu.conf
LOCK_LINE="d $LOCK_DIR $LOCK_MODE root $GROUP -"
DOCS=https://github.com/smk762/argus-cortex/blob/main/docs

template() {
    cat <<'END'
# Argus suite settings: what every Argus service on this host shares.
# Every Argus container can read all of this file, so keep out anything only one service needs (ADR-0013).
# Owner root, group argus, mode 640. Edit it with: sudoedit /etc/argus/suite.env
# A variable set in a service's own environment wins over this file. NAME=value, no interpolation.

# GPU broker (vramstoker). A URL and a token are all a GPU service needs.
# ARGUS_GPU_BROKER_URL=http://vramstoker-host:8120
# ARGUS_GPU_BROKER_TOKEN=

# Peers: where services find each other, as ARGUS_<PEER>_URL (argus_cortex.peers).
# ARGUS_NUDENET_URL=http://retina-host:8130
# ARGUS_SINGGUARD_URL=
# ARGUS_OCR_URL=
# ARGUS_COMFYUI_URL=http://gpu-host:8188
# ARGUS_OLLAMA_URL=http://gpu-host:11434

# Optional stores (argus_cortex.store). Unset: that store is a no-op.
# CORTEX_PG_URL=
# CORTEX_QDRANT_URL=
# CORTEX_S3_ENDPOINT=
# CORTEX_S3_ACCESS_KEY=
# CORTEX_S3_SECRET_KEY=
# CORTEX_S3_BUCKET=
END
}

say() { printf '%s\n' "$*"; }
die() { # exit 2. Every refusal comes up while planning, before anything has changed.
    printf 'setup-host: %s\n' "$*" >&2
    ! planning || say "Nothing was changed." >&2
    exit 2
}

# all_steps runs twice. Planning prints each command; applying looks again, then runs the same commands.
phase=plan joined=no STEP='  * '
exec 3>&1 # so a planned command shows even where the real one's output is dropped
planning() { [ "$phase" = plan ]; }
step() {
    say "$STEP$*"
}
fact() { ! planning || say "  - $*"; }
note() { ! planning || say "    Note: $*"; }
root() {
    if planning; then
        say "      ${sudo:+sudo }$*" >&3
    else
        ${sudo:+sudo} "$@"
    fi
}

check_system() {
    [ "$(uname -s)" = Linux ] || die "this sets up a Linux host, and this is $(uname -s).
Give each service its settings in its own .env file instead. For services that run without Docker, put the shared ones
in ~/.config/argus/suite.env (mode 600)."
    for tool in getent stat awk install; do
        command -v "$tool" >/dev/null || die "$tool is not installed. Install it, then run this again."
    done
    # Asked as you: under sudo, the answer would be about root's Docker.
    docker_security=$(timeout 10 docker info --format '{{.SecurityOptions}}' 2>/dev/null) || docker_security=""
    case $docker_security in
    *name=rootless* | *name=userns*) die "your Docker is rootless or remaps user ids, so a container sees root's files as
nobody's and can't use $FILE.
Pass the values with env_file: in each compose file instead: $DOCS/paved-roads.md (3b, Rootless Docker)" ;;
    esac
}

setup_group() {
    gid=$(getent group "$GROUP" | cut -d: -f3)
    holder=$(getent group "$GID" | cut -d: -f1)
    if [ -n "$gid" ] && [ "$gid" != "$GID" ]; then
        die "the group $GROUP exists with gid $gid, and containers need gid $GID.
To change it:  sudo groupmod --gid $GID $GROUP
Files with gid $gid leave the group until you run chgrp $GROUP on them; to list them:  sudo find / -xdev -gid $gid
Restart the services in the group too, then run this again."
    elif [ -z "$gid" ] && [ -n "$holder" ]; then
        die "gid $GID belongs to another group here, $holder, and containers need it for $GROUP.
Everyone in $holder would read the shared settings. If that is fine, use $holder in place of $GROUP and follow the steps
by hand: $DOCS/paved-roads.md (3b). If not, give $holder another gid (sudo groupmod --gid NUMBER $holder, then
chgrp its files) and run this again."
    elif [ -z "$gid" ]; then
        command -v groupadd >/dev/null || die "groupadd is not installed (on Alpine: apk add shadow)."
        step "Create the group $GROUP with gid $GID, the one containers join"
        root groupadd --gid "$GID" "$GROUP"
    fi
    [ -n "$user" ] || return 0
    case " $(id -nG "$user") " in
    *" $GROUP "*) ;;
    *)
        step "Add $user to the group, so your shell and services can read the file"
        root usermod -aG "$GROUP" "$user"
        joined=yes
        ;;
    esac
}

setup_dir() {
    [ ! -L "$DIR" ] || die "$DIR is a symbolic link, which a container can't be relied on to follow.
Put a real directory there, then run this again."
    if [ ! -e "$DIR" ]; then
        step "Create $DIR, the directory containers mount"
        root install -d -o root -g root -m 755 "$DIR"
        return
    fi
    [ -d "$DIR" ] || die "$DIR is not a directory. Move it away, then run this again."
    # shellcheck disable=SC2046 # four words without spaces
    set -- $(stat -c '%u %g %a %U:%G' "$DIR")
    safe=no enter=no
    case $3 in *[2367]? | *[2367]) ;; *) [ "$1" != 0 ] || safe=yes ;; esac
    case $3 in *[1357]) enter=yes ;; *[1357]?) [ "$2" != "$GID" ] || enter=yes ;; esac
    if [ "$safe$enter" != yesyes ]; then
        step "Make $DIR root's, mode 755 (now $4, mode $3)"
        [ "$safe" = yes ] || note "only root can add, replace or remove files there afterwards."
        [ "$enter" = yes ] || note "containers can't enter it now. Afterwards every local user can list it."
        root chown root:root "$DIR"
        root chmod 755 "$DIR"
    fi
    [ -x "$DIR" ] || die "you can't look inside $DIR, so this can't tell what is missing.
Run it with sudo:  sudo sh $0"
    # shellcheck disable=SC2010,SC2012 # names for a person to read; -q hides control characters
    others=$(ls -Aq "$DIR" 2>/dev/null | grep -Fvx "${FILE##*/}" | tr '\n' ' ')
    [ -z "$others" ] || fact "$DIR also holds: $others
    Containers that mount $DIR can see these, and may be able to read them: keep only ${FILE##*/} there."
}

setup_file() {
    if [ -L "$FILE" ]; then
        die "$FILE is a symbolic link to $(readlink "$FILE"). In a container it may lead nowhere.
Put the file itself there:  sudo cp --remove-destination THE-REAL-FILE $FILE
then run this again to set its owner and mode."
    elif [ -d "$FILE" ]; then
        die "$FILE is a directory. Docker makes one when a compose file mounts a missing file.
Stop the containers that mount it, then:  sudo rmdir $FILE
and run this again. If rmdir says it is not empty, look at what is in it first."
    elif [ -e "$FILE" ]; then
        [ -f "$FILE" ] || die "$FILE is not an ordinary file. Move it away, then run this again."
        [ "$move_own" = no ] || [ ! -e "$own" ] || die "$FILE exists already, so $own can't be moved there.
Copy the lines you need with sudoedit $FILE, remove your own file, and run this without --move-own."
        repair_file
    elif [ "$move_own" = yes ]; then
        [ -f "$own" ] && [ ! -L "$own" ] || die "there is no ordinary file at $own to move."
        step "Move $own to $FILE (group $GROUP, mode 640)"
        note "every Argus container will read every value in it. Take out what only one service needs first."
        # Renamed into place once complete, and your copy goes only after that: an interruption loses nothing.
        root install -o root -g "$GROUP" -m 640 "$own" "$FILE.new"
        root mv "$FILE.new" "$FILE"
        root rm "$own"
    else
        step "Create $FILE from a template with every line commented out (group $GROUP, mode 640)"
        template | root install -o root -g "$GROUP" -m 640 /dev/stdin "$FILE.new"
        root mv "$FILE.new" "$FILE"
        [ ! -e "$own" ] || fact "$own stays as it is, and your own shell and services read it instead of the
    shared file. To start the shared file from it, stop here and run this with --move-own."
        return
    fi
    [ "$move_own" = yes ] || [ ! -e "$own" ] || fact "you also have $own, which stays as it is.
    Your own shell and services read that one instead of $FILE. To have one file, copy the lines you need
    across with sudoedit, then remove yours."
}

repair_file() {
    # shellcheck disable=SC2046 # five words without spaces
    set -- $(stat -c '%u %g %a %U %G' "$FILE")
    if [ "$1:$2" != "0:$GID" ] || [ "$3" != 640 ]; then
        step "Give $FILE to root, group $GROUP, mode 640 (now $4:$5, mode $3). Its content stays as it is"
        loses=""
        [ "$1" = 0 ] || loses="the user $4 (uid $1), "
        case $3 in *[4567]?) [ "$2" = "$GID" ] || loses="${loses}the group $5 (gid $2), " ;; esac
        case $3 in *[4567]) loses="${loses}every other local user, " ;; esac
        [ -z "$loses" ] || note "this takes access from ${loses%, }, unless in the group $GROUP.
    A service or container that reads the file that way must join gid $GID first."
        case $3 in *[2367]? | *[2367]) note "others could change this file until now: check its values." ;; esac
        case $3 in *[4567]) note "every local user could read it until now: consider replacing the tokens in it." ;; esac
    fi
    [ "$1:$2" = "0:$GID" ] || root chown "root:$GROUP" "$FILE"
    [ "$3" = 640 ] || root chmod 640 "$FILE"
}

# Does NAME have a value in FILE? 0: yes, 1: no or blank, more: can't read it. The rules are settings.parse_env's.
has_value() { # NAME FILE [sudo]
    # shellcheck disable=SC2016 # awk's $0
    ${3:+sudo} awk -v name="$1" '
        NR == 1 { sub(/^\357\273\277/, "") }
        { sub(/\r$/, ""); sub(/^[ \t]*(export[ \t]+)?/, "") }
        index($0, name) == 1 {
            value = substr($0, length(name) + 1)
            if (sub(/^[ \t]*=/, "", value)) found = value !~ /^[ \t]*(""|\047\047)?[ \t]*$|^[ \t]+#/
        }
        END { exit !found }' "$2"
}

# The token only ever goes through a pipe: never in a variable, an argument or the output.
token_line() { # NAME
    od -An -v -tx1 -N32 /dev/urandom | awk -v name="$1" '
        { gsub(/ /, ""); token = token $0 }
        END { if (length(token) == 64) printf "\n%s=%s\n", name, token }'
}

add_token() { # SERVICE
    name=ARGUS_$(printf '%s' "$1" | tr 'a-z-' 'A-Z_')_API_TOKEN
    from=$FILE unless="" status=0
    [ -e "$FILE" ] || [ "$move_own" = no ] || from=$own
    if ! planning; then
        has_value "$name" "$FILE" "$sudo" || status=$?
        [ "$status" -le 1 ] || die "could not read $FILE"
    elif [ ! -e "$from" ]; then
        status=1
    elif [ -r "$from" ]; then
        has_value "$name" "$from" || status=$?
    else
        status=1 unless=", unless it has a value (you can't read $from yet, so that is checked when this runs)"
    fi
    if [ "$status" = 0 ]; then
        fact "$name has a value already, which is kept"
        return
    fi
    step "Add $name with a new random value to $FILE$unless"
    note "$1 then refuses changes from any caller without this token. Argus services read it from the file."
    token_line "$name" | root tee -a "$FILE" >/dev/null
    planning || has_value "$name" "$FILE" "$sudo" || die "could not add $name to $FILE"
}

setup_lock() {
    command -v systemd-tmpfiles >/dev/null || die "--gpu-lock needs systemd-tmpfiles: /run is emptied at boot.
Have this run as root at each boot instead, and leave out --gpu-lock:
    install -d -o root -g $GROUP -m $LOCK_MODE $LOCK_DIR"
    [ ! -L "$LOCK_DIR" ] || die "$LOCK_DIR is a symbolic link. Remove it, then run this again."
    if [ ! -e "$LOCK_CONF" ]; then
        step "Have $LOCK_DIR made at every boot ($LOCK_CONF: $LOCK_LINE)"
        say "$LOCK_LINE" | root tee "$LOCK_CONF" >/dev/null
    elif [ "$(cat "$LOCK_CONF")" != "$LOCK_LINE" ]; then
        die "$LOCK_CONF exists with other content. If you don't need it, make it this one line:
$LOCK_LINE"
    fi
    if [ "$(stat -c '%u %g %a' "$LOCK_DIR" 2>/dev/null)" != "0 $GID $LOCK_MODE" ]; then
        step "Make $LOCK_DIR now (group $GROUP, mode $LOCK_MODE)"
        root systemd-tmpfiles --create "$LOCK_CONF"
    fi
    [ ! -e /tmp/argus-gpu ] || note "GPU services that still lock in /tmp/argus-gpu must all move at once: $DOCS/gpu.md"
}

all_steps() {
    setup_group
    setup_dir
    setup_file
    for service in $services; do add_token "$service"; done
    [ "$gpu_lock" = no ] || setup_lock
}

finish() {
    say ""
    if [ -z "$user" ]; then
        say "No user was added to the group. To let one read the file:  usermod -aG $GROUP NAME"
    elif [ "$joined" = yes ] || { [ "$sudo" ] && ! id -G | grep -qw "$GID"; }; then # this login predates the group
        say "Left to do:       log out and in again, so that $user gets the group $GROUP. Then restart your own services."
    fi
    say "Your settings:    sudoedit $FILE  (only what every Argus container may read)"
    say "In compose files: the volume $DIR:$DIR:ro and group_add: [\"$GID\"]; most Argus ones have both"
    say "To check:         sh $0 --check"
    say "                  docker compose exec SERVICE python -m argus_cortex.settings  (names only, no values)"
}

confirm() {
    [ "$yes" = no ] || return 0
    [ -t 0 ] || die "there is no terminal to ask on. Add --yes to go ahead without asking."
    printf '\nGo ahead? [y/N] '
    read -r answer || answer=""
    case $answer in [Yy]*) ;; *) die "stopped, as you asked." ;; esac
}

usage() { sed -n '2,/^set -eu/{/^#/s/^# \{0,1\}//p;}' "$0"; }

main() {
    check=no yes=no gpu_lock=no move_own=no services=""
    while [ $# -gt 0 ]; do
        case $1 in
        --check) check=yes ;;
        --yes) yes=yes ;;
        --gpu-lock) gpu_lock=yes ;;
        --move-own) move_own=yes ;;
        --token-for)
            shift
            # argus_cortex.peers' rule for a name. What was typed is not repeated: it may be a token.
            case ${1:-} in
            "" | [!a-z]* | *[!a-z0-9-]* | *- | *--*)
                die "--token-for takes a service's name in lower case, such as lens, and makes the token itself"
                ;;
            esac
            services="$services $1"
            ;;
        -h | --help)
            usage
            return
            ;;
        *) die "unknown option (see --help)" ;;
        esac
        shift
    done

    sudo="" user=$(id -un)
    if [ "$(id -u)" = 0 ]; then
        user=${SUDO_USER:-}
        [ "$user" != root ] || user=""
    else
        sudo=sudo
    fi
    check_system
    config=$(getent passwd "${user:-root}" | cut -d: -f6)/.config
    case ${XDG_CONFIG_HOME:-} in /*) config=$XDG_CONFIG_HOME ;; esac
    own=$config/argus/suite.env

    say "Shared Argus settings on this host ($FILE)."
    plan=$(all_steps 3>&1) # a refusal ends the script here, with only its own message shown
    say "$plan"
    case $plan in
    *"$STEP"*)
        if [ "$check" = yes ]; then
            say ""
            say "Nothing was changed. To do the steps above, run this again without --check."
            exit 1
        fi
        [ -z "$sudo" ] || command -v sudo >/dev/null || die "this needs root, and sudo is not installed. Run it as root."
        confirm
        phase=apply
        trap '[ $? = 0 ] || say "Stopped at the error above. Fix it, then run this again: it carries on from there." >&2' EXIT
        say ""
        say "Doing it:"
        all_steps
        say ""
        say "Done."
        ;;
    *) say "Everything is in place: nothing to change." ;;
    esac
    finish
}

# Last line, so a download cut short runs nothing.
main "$@"
