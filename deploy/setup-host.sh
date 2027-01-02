#!/bin/sh
# Sets up a Linux host's shared Argus settings: one file, /etc/argus/suite.env, that every Argus service here can read,
# in a container or not, and no other local user can. Run it once, before the first service. It needs no Python.
#
#   sh setup-host.sh           show what is missing, ask once, then do it (with sudo where root is needed)
#   sh setup-host.sh --check   show what is missing and change nothing (exit 0: nothing is, 1: something is, 2: it can't go on)
#
# Options:  --token-for SERVICE   add a random ARGUS_<SERVICE>_API_TOKEN unless it has a value (lens, curator, ...;
#                                 repeat it for more)
#           --gpu-lock            also make the directory for the GPU lock that GPU services share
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
LOCK_FILE=$LOCK_DIR/argus-gpu.lock
LOCK_FILE_MODE=660
LOCK_CONF=/etc/tmpfiles.d/argus-gpu.conf
LOCK_LINE="d $LOCK_DIR $LOCK_MODE root $GROUP -"
DOCS=https://github.com/smk762/argus-cortex/blob/main/docs
URL=https://raw.githubusercontent.com/smk762/argus-cortex/main/deploy/setup-host.sh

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

quoted() { # so that a shell reads it back as one word
    case $1 in
    *[!A-Za-z0-9._/@+-]*) printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")" ;;
    *) printf '%s' "$1" ;;
    esac
}

# all_steps runs twice: planning shows each command, and applying looks again and runs the text that was shown.
phase=plan joined=no undone=no unchecked="" tmp="" STEP='  * '
planning() { [ "$phase" = plan ]; }
step() { say "$STEP$*"; }
fact() { ! planning || say "  - $*"; }
note() { ! planning || say "    Note: $*"; }
run() { if planning; then say "      $1"; else eval "$1"; fi; }

check_system() {
    [ "$(uname -s)" = Linux ] || die "this sets up a Linux host, and this is $(uname -s).
Give each service its settings in its own .env file instead. For services that run without Docker, put the shared ones
in ~/.config/argus/suite.env (mode 600)."
    for tool in getent stat awk install mktemp cmp; do
        command -v "$tool" >/dev/null || die "$tool is not installed. Install it, then run this again."
    done
    command -v docker >/dev/null || return 0
    if ! security=$(timeout 10 docker info --format '{{.SecurityOptions}}' 2>/dev/null); then
        unchecked="could not ask Docker whether it is rootless"
    elif [ "$(id -u)" = 0 ] && [ -n "$user" ]; then
        unchecked="asked root's Docker, not $user's, whether it is rootless"
    fi
    case $security in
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
        run "${sudo}groupadd --gid $GID $GROUP"
    fi
    [ -n "$user" ] || return 0
    case " $(id -nG "$user") " in
    *" $GROUP "*) ;;
    *)
        step "Add $user to the group, so your shell and services can read the file"
        if run "${sudo}usermod -aG $GROUP $(quoted "$user")"; then joined=yes; else undone=yes; fi
        ;;
    esac
}

setup_dir() {
    [ ! -L "$DIR" ] || die "$DIR is a symbolic link, which a container can't be relied on to follow.
Put a real directory there, then run this again."
    if [ ! -e "$DIR" ]; then
        step "Create $DIR, the directory containers mount"
        run "${sudo}install -d -o root -g root -m 755 $DIR"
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
        run "${sudo}chown root:root $DIR"
        run "${sudo}chmod 755 $DIR"
    fi
    [ -x "$DIR" ] || die "you can't look inside $DIR, so this can't tell what is missing.
Run it with sudo:  sudo $self"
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
        repair_file
    fi
    [ -e "$FILE" ] && [ -z "$missing" ] || write_file
    [ ! -e "$own" ] || fact "$own stays as it is, and your own shell and services read it
    instead of $FILE. To have one file, move its lines: $DOCS/paved-roads.md (3b)"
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
    [ "$1:$2" = "0:$GID" ] || run "${sudo}chown root:$GROUP $FILE"
    [ "$3" = 640 ] || run "${sudo}chmod 640 $FILE"
}

# Sets $missing to the names that have no value in the file, by settings.parse_env's rules. Only a file read to its end
# gives an answer: a refused sudo must not pass for "no value".
find_missing() { # [sudo ]
    answer=$({ eval "${1}cat $FILE" && printf '\n#end'; } | tr '\r\000' '\n\001' | awk -v names="$names" '
        BEGIN { count = split(names, name, " "); for (i in name) wanted[name[i]] = 1 }
        NR == 1 { sub(/^\357\273\277/, "") }
        { last = $0; gsub(/^[ \t]+|[ \t]+$/, "") }
        /\001/ { unclear = 1 }
        /^#/ { next }
        # Python counts more characters as blank than awk does.
        /[^\t -~]/ { for (i in name) if (index($0, name[i])) unclear = 1 }
        {
            sub(/^export[ \t]+/, "")
            at = index($0, "=")
            key = substr($0, 1, at - 1)
            sub(/[ \t]+$/, "", key)
            if (!at || !(key in wanted)) next
            value = substr($0, at + 1)
            # In quotes, up to the closing one, if only a comment follows. Otherwise up to a comment.
            if (match(value, /^[ \t]*("[^"]*"|\047[^\047]*\047)([ \t]+#.*)?$/)) {
                sub(/^[ \t]*/, "", value)
                value = substr(value, 2, index(substr(value, 2), substr(value, 1, 1)) - 1)
            } else if (value !~ /^[ \t]*["\047]/) sub(/[ \t]+#.*/, "", value)
            set[key] = value ~ /[^ \t]/
        }
        END {
            if (last != "#end") print "unread"
            else if (unclear) print "unclear"
            else { printf "ok"; for (i = 1; i <= count; i++) if (!set[name[i]]) printf " %s", name[i] }
        }')
    case $answer in
    ok*) missing=${answer#ok} ;;
    unclear) die "$FILE has characters in it that make it unclear whether a token is set.
Save it as plain UTF-8 text (sudoedit $FILE), then run this again." ;;
    *) die "could not read $FILE, so this can't tell which tokens are set." ;;
    esac
    for name in $names; do
        case "$missing " in *" $name "*) ;; *) say "  - $name has a value already, which is kept" ;; esac
    done
}

file_key() { [ ! -L "$FILE" ] && [ -f "$FILE" ] && stat -c '%i %s %y' "$FILE" || echo none; }

# Create the file, or add the missing tokens. The new content is complete, checked and on the disk before it takes the
# old file's place. A token only goes through a pipe: never into a variable, an argument or the output.
write_file() {
    old="${sudo}cat $FILE" feed=""
    if [ "$key" = none ]; then
        step "Create $FILE (group $GROUP, mode 640) from the template in this script: every line is a comment"
        old=template
        size=$(($(template | wc -c))) # without the blanks some wc print
    else
        size=$(stat -c %s "$FILE")
    fi
    total=$size
    for name in $missing; do
        step "Add $name with a new random value$unless"
        feed="$feed
          printf '\\n$name='; od -An -v -tx1 -N32 /dev/urandom | tr -d ' \\n'; echo;"
        total=$((total + ${#name} + 67)) # two line ends, "=" and 64 digits
    done
    [ -z "$missing" ] || note "a service then refuses changes from callers without its token. Argus services read it from the file."
    run "tmp=\$(${sudo}mktemp $DIR/.suite.env.XXXXXX)"
    run "{ $old;$feed } | ${sudo}tee \"\$tmp\" >/dev/null"
    run "${sudo}chown root:$GROUP \"\$tmp\""
    run "${sudo}chmod 640 \"\$tmp\""
    run "${sudo}sync \"\$tmp\""
    run "$old | ${sudo}cmp -n $size - \"\$tmp\"" # what was there is still there
    planning || [ "$(stat -c %s "$tmp")" = "$total" ] || die "the new file is not complete, so $FILE is as it was."
    planning || [ "$(file_key)" = "$key" ] || die "$FILE changed while this ran, so it is left as it is. Run this again."
    run "${sudo}mv -fT \"\$tmp\" $FILE"
    ! planning || say "      ${sudo}rm -f \"\$tmp\"    # only if it stops before the line above"
    tmp=""
}

setup_lock() {
    command -v systemd-tmpfiles >/dev/null || die "--gpu-lock needs systemd-tmpfiles: /run is emptied at boot.
Have this run as root at each boot instead, and leave out --gpu-lock:
    install -d -o root -g $GROUP -m $LOCK_MODE $LOCK_DIR"
    [ ! -L "$LOCK_DIR" ] || die "$LOCK_DIR is a symbolic link. Remove it, then run this again."
    if [ ! -e "$LOCK_CONF" ]; then
        step "Have $LOCK_DIR made at every boot ($LOCK_CONF: $LOCK_LINE)"
        run "echo '$LOCK_LINE' | ${sudo}tee $LOCK_CONF >/dev/null"
    elif [ "$(cat "$LOCK_CONF")" != "$LOCK_LINE" ]; then
        die "$LOCK_CONF exists with other content. If you don't need it, make it this one line:
$LOCK_LINE"
    fi
    if [ "$(stat -c '%u %g %a' "$LOCK_DIR" 2>/dev/null)" != "0 $GID $LOCK_MODE" ]; then
        step "Make $LOCK_DIR now (group $GROUP, mode $LOCK_MODE)"
        run "${sudo}systemd-tmpfiles --create $LOCK_CONF"
    fi
    # Any service may have made the lock file, so its owner can be anyone.
    if [ -e "$LOCK_FILE" ] || [ -L "$LOCK_FILE" ]; then
        case $(stat -c '%F %g %a' "$LOCK_FILE") in
        regular*" $GID $LOCK_FILE_MODE") ;;
        *) die "$LOCK_FILE is not an ordinary file of group $GROUP, mode $LOCK_FILE_MODE, so some services can't use it.
Stop the GPU services, then:  sudo rm $LOCK_FILE
and run this again. The next GPU job makes a new one." ;;
        esac
    fi
    [ ! -e /tmp/argus-gpu ] || note "GPU services that still lock in /tmp/argus-gpu must all move at once: $DOCS/gpu.md"
}

all_steps() {
    setup_group
    setup_dir
    setup_file
    [ "$gpu_lock" = no ] || setup_lock
}

finish() {
    say ""
    if [ -z "$user" ]; then
        say "No user was added to the group. To let one read the file:  usermod -aG $GROUP NAME"
    elif [ "$undone" = yes ]; then
        say "Not done: $user is not in the group $GROUP, because usermod failed (see above). For an account from a directory"
        say "such as LDAP, ask whoever manages it to add $user to gid $GID. Containers don't need this."
    elif [ "$joined" = yes ] || { [ "$sudo" ] && ! id -G | grep -qw "$GID"; }; then # this login predates the group
        say "Left to do: log out and in again, so that $user gets the group $GROUP. Then restart your own services."
    fi
    if [ "$gpu_lock" = yes ] && [ ! -x "$LOCK_DIR" ]; then
        say "Not checked: the lock file in $LOCK_DIR, which this login can't see. Check again after the next login."
    fi
    [ -z "$unchecked" ] || say "Not checked: this $unchecked. A rootless one can't use the file."
    say "Edit the settings:  sudoedit $FILE"
    say "Check them:         $self --check"
}

confirm() {
    [ "$yes" = no ] || return 0
    [ -t 0 ] || die "there is no terminal to ask on. Add --yes to go ahead without asking."
    printf '\nGo ahead? [y/N] '
    read -r answer || answer=""
    case $answer in
    [Yy]*) ;;
    *)
        say "Stopped. Nothing was changed."
        exit 2
        ;;
    esac
}

stopped() { # on any exit while applying
    status=$?
    [ -z "$tmp" ] || eval "${sudo}rm -f \"\$tmp\""
    [ "$status" = 0 ] || say "Stopped before the end. Fix what is said above, then run this again: it carries on from there." >&2
}

main() {
    self="sh $(quoted "$0")"
    [ -f "$0" ] || self="curl -fsSLO $URL && sh setup-host.sh" # piped into sh
    check=no yes=no gpu_lock=no names="" missing="" unless=""
    while [ $# -gt 0 ]; do
        case $1 in
        --check) check=yes ;;
        --yes) yes=yes ;;
        --gpu-lock) gpu_lock=yes ;;
        --token-for)
            shift
            # argus_cortex.peers' rule for a name. What was typed is not repeated: it may be a token.
            case ${1:-} in
            "" | [!a-z]* | *[!a-z0-9-]* | *- | *--*)
                die "--token-for takes a service's name in lower case, such as lens, and makes the token itself"
                ;;
            esac
            name=ARGUS_$(printf '%s' "$1" | tr 'a-z-' 'A-Z_')_API_TOKEN
            case "$names " in *" $name "*) ;; *) names="$names $name" ;; esac
            ;;
        -h | --help)
            [ -f "$0" ] || die "see $URL"
            sed -n '2,/^set -eu/{/^#/s/^# \{0,1\}//p;}' "$0"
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
        sudo="sudo "
    fi
    check_system
    config=$(getent passwd "${user:-root}" | cut -d: -f6)/.config
    case ${XDG_CONFIG_HOME:-} in /*) config=$XDG_CONFIG_HOME ;; esac
    own=$config/argus/suite.env

    say "Shared Argus settings on this host ($FILE)."
    missing=$names key=$(file_key) # taken before the file is looked through
    if [ -n "$names" ] && [ "$key" != none ]; then
        if [ -r "$FILE" ]; then find_missing ""; else unless=", if it has none"; fi
    fi
    plan=$(all_steps) # a refusal ends the script here, with only its own message shown
    if [ -n "$unless" ]; then
        plan="${STEP}Read $FILE, to see which tokens have a value
      ${sudo}cat $FILE    # only looked through, never shown
$plan"
    fi
    [ -z "$plan" ] || say "$plan"
    case $plan in
    *"$STEP"*)
        if [ "$check" = yes ]; then
            say ""
            say "Nothing was changed. To do the steps above, run this again without --check."
            exit 1
        fi
        [ -z "$sudo" ] || command -v sudo >/dev/null || die "this needs root, and sudo is not installed. Run it as root."
        confirm
        say ""
        say "Doing it:"
        # Before anything changes, and once: a token that can't be looked up must not be replaced.
        [ -z "$unless" ] || find_missing "$sudo"
        unless="" phase=apply
        trap stopped EXIT
        trap 'exit 130' HUP INT TERM
        all_steps
        say "Done."
        ;;
    *)
        if [ -z "$unchecked" ]; then say "Everything is in place: nothing to change."; else say "Nothing to change."; fi
        ;;
    esac
    finish
    [ "$undone" = no ] || exit 1
}

# Last line, so a download cut short runs nothing.
main "$@"
