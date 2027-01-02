"""What to do about a suite file cortex won't use, worded for the state it is actually in (ADR-0025).

A command is given only where it is right for what was seen: the file's owner, group and mode, the group database, and
this process's user, groups and container. None takes a file from an owner or a group that may be using it. Where no
command is safe, the text says who owns the file, what this service needs and where the choices are described.

The text goes to the log and the command line, never into a reply. Standard library only.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import stat
from pathlib import Path
from typing import NamedTuple

SUITE_GROUP = "argus"
SUITE_GID = 8120
CONTAINER_HINT = "for a container, see: python -m argus_cortex.settings --container"
DOCS_HEADING = "Fixing a suite file a service can't use"
DOCS = f'argus-cortex\'s docs/paved-roads.md, "{DOCS_HEADING}"'
_WRITABLE = stat.S_IWGRP | stat.S_IWOTH
_REREAD = "the token is read again on the next request"


class Process(NamedTuple):
    """The process that has to read the file."""

    uid: int
    gids: frozenset[int]
    user: str | None = None  # its name here, None when it has none
    container: bool = False
    remapped: bool = False  # its user ids are not the host's: rootless Docker, a user namespace


def _lines(path: str) -> list[str]:
    with contextlib.suppress(OSError):
        return Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    return []


def _mount_points() -> set[str]:
    """This process's mount points; empty where there is no ``/proc``."""
    fields = (line.split(" ") for line in _lines("/proc/self/mountinfo"))
    # A space or a backslash in a path is written as its octal code.
    return {re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), f[4]) for f in fields if len(f) > 4}


def this_process() -> Process:
    uid, user = os.geteuid(), None
    with contextlib.suppress(ImportError, KeyError):
        import pwd  # POSIX only, and only reached on POSIX

        user = pwd.getpwuid(uid).pw_name
    container = (
        any(map(os.path.exists, ("/.dockerenv", "/run/.containerenv"))) or "KUBERNETES_SERVICE_HOST" in os.environ
    )
    uid_map = _lines("/proc/self/uid_map")
    remapped = bool(uid_map) and uid_map[0].split() != ["0", "0", "4294967295"]
    return Process(uid, frozenset({os.getegid(), *os.getgroups()}), user, container, remapped)


def _group(key: str | int) -> tuple[str, int, tuple[str, ...]] | None:
    """A group's name, gid and listed members, by name or gid, or ``None`` when this system has no such group."""
    with contextlib.suppress(ImportError, KeyError):
        import grp  # POSIX only, and only reached on POSIX

        entry = grp.getgrnam(key) if isinstance(key, str) else grp.getgrgid(key)
        return entry.gr_name, entry.gr_gid, tuple(entry.gr_mem)
    return None


def suite_gids() -> frozenset[int]:
    """The gids that may read a root-owned suite file: :data:`SUITE_GID`, and the host's ``argus`` group if its gid
    differs. A container usually has no ``argus`` group name, only the gid from ``group_add``."""
    named = _group(SUITE_GROUP)
    return frozenset({SUITE_GID, named[1]} if named else {SUITE_GID})


def _mounted(path: Path) -> tuple[bool, bool]:
    """Whether the file is a mount by itself, and whether it is on any mount but the root one."""
    points = _mount_points()
    real = Path(os.path.realpath(path))
    alone = any(str(p) in points for p in (path, real))
    return alone, alone or any(str(p) in points for p in real.parents if str(p) != "/")


def reread_note(path: Path) -> str:
    """When a fixed file is seen: at once, unless it is mounted by itself and was replaced, not edited in place."""
    if _mounted(path)[0]:
        return (
            f"no restart is needed if the file is changed in place: {_REREAD}; but it is mounted by itself, so if it "
            "is replaced, as most editors do, recreate the container"
        )
    return f"no restart is needed: {_REREAD}"


def _run(path: Path, command: str, process: Process, note: str) -> str:
    if process.container and _mounted(path)[1]:
        return (
            f"on the host, run: {command} ({note}; use the file's own path there if the compose file mounts it from "
            "somewhere else)"
        )
    return f"run: {command} ({note})"


def not_a_file(path: Path, st: os.stat_result) -> str:
    """What is at *path* when it is not a regular file, and what to do."""
    if not stat.S_ISDIR(st.st_mode):
        return (
            f"{path} is not a regular file; name the suite file in ARGUS_ENV_FILE, or set ARGUS_ENV_FILE=off if this "
            "service uses none, and restart it"
        )
    try:
        with os.scandir(path) as entries:
            empty = next(entries, None) is None
    except OSError:
        empty = False
    if not empty:
        return (
            f"{path} is a directory, not a file; name the file itself in ARGUS_ENV_FILE and restart the service, or "
            "put the file at that path"
        )
    said = f"{path} is an empty directory, not a file"
    process = this_process()
    if process.container or _mounted(path)[0]:
        return (
            f"{said}: Docker makes one when a compose file mounts a single file that does not exist on the host. On "
            "the host, remove that empty directory (rmdir), then create the file there or correct the mount, and "
            f"recreate the container ({CONTAINER_HINT})"
        )
    sudo = "" if os.access(path.parent, os.W_OK) else "sudo "
    return (
        f"{said}; run: {sudo}rmdir {shlex.quote(str(path))} (then create the file there, mode 600; no restart is "
        f"needed: {_REREAD}. If a compose file mounts it, Docker made the directory because the file was missing: "
        "recreate that container too)"
    )


def fix(path: Path, st: os.stat_result, process: Process) -> str:
    """What makes the regular file at *path*, seen as *st*, one that *process* reads and cortex accepts."""
    mode, quoted, gids = stat.S_IMODE(st.st_mode), shlex.quote(str(path)), suite_gids()
    first = "someone else could have changed it, so check its values first; then " if mode & _WRITABLE else ""
    if st.st_uid == process.uid:
        # The group keeps its access only where cortex allows one: root's file, the suite group.
        wanted = 640 if st.st_uid == 0 and st.st_gid in gids else 600
        # A service account or a container's user is rarely who reads the log.
        sudo = "sudo " if process.container or process.uid < 1000 else ""
        return first + _run(path, f"{sudo}chmod {wanted} {quoted}", process, reread_note(path))
    if process.remapped and (process.container or st.st_uid == _overflow_uid()):
        return (
            "user ids are remapped here (rootless Docker or a user namespace), so changing the file's owner or group "
            "does not help; pass its values in the service's environment instead, in compose with env_file:, and "
            f"recreate the container ({CONTAINER_HINT})"
        )
    if st.st_uid != 0:
        return (
            f"its owner's services may be using it, so leave its owner and mode alone; this service (uid {process.uid}) "
            "needs a file that it or root owns: give it its own and name that in ARGUS_ENV_FILE, or move the host to "
            f"the shared root-owned file. The choices are in {DOCS} ({CONTAINER_HINT})"
        )
    if st.st_gid not in gids and st.st_gid != 0:
        return (
            f"group {st.st_gid} may be using it, so leave its group alone; this service (uid {process.uid}) can read a "
            f"root-owned file only through group {SUITE_GROUP}. The choices are in {DOCS} ({CONTAINER_HINT})"
        )
    return first + _share_with(path, st, process, gids)


def _share_with(path: Path, st: os.stat_result, process: Process, gids: frozenset[int]) -> str:
    """Every step that lets a process that isn't root read root's file, through the suite group.

    The file's group is the suite's already, or root's. Moving it from root's takes nothing from a service: cortex
    refuses a file that group root can read, and root reads it as its owner.
    """
    named = _group(SUITE_GROUP)
    if st.st_gid in gids:
        gid = st.st_gid
    elif held := process.gids & gids:
        gid = min(held)
    else:
        gid = named[1] if named and not process.container else SUITE_GID
    quoted, steps = shlex.quote(str(path)), []
    joins = gid not in process.gids
    group = _group(gid)
    if not process.container and joins and group is None and process.user is not None:
        # usermod refuses a gid that has no group. A process started by uid needs none.
        steps.append(f"sudo groupadd --gid {gid} {SUITE_GROUP if named is None else f'{SUITE_GROUP}-{gid}'}")
    if st.st_gid != gid:
        steps.append(f"sudo chgrp {gid} {quoted}")
    mode = stat.S_IMODE(st.st_mode)
    if not mode & stat.S_IRGRP or mode & (_WRITABLE | stat.S_IROTH):
        steps.append(f"sudo chmod 640 {quoted}")
    if not joins:
        return _run(path, " && ".join(steps), process, reread_note(path))
    if process.container:
        add = f'add group_add: ["{gid}"] to this service in its compose file and recreate the container'
        return _run(path, " && ".join(steps), process, f"then {add}") if steps else add
    again = "restart the service, after a new login if it runs in a user's session"
    if process.user is None:
        do = f"start the service (uid {process.uid}, which has no user name here) with group {gid}"
        return _run(path, " && ".join(steps), process, f"then {do}") if steps else do
    if group is None or process.user not in group[2]:
        steps.append(f"sudo usermod -aG {gid} {shlex.quote(process.user)}")
    if not steps:
        return f"user {process.user} is in group {gid} by now, but this process started without it: {again}"
    return _run(path, " && ".join(steps), process, f"then {again}")


def _overflow_uid() -> int:
    return int((_lines("/proc/sys/fs/overflowuid") or ["65534"])[0])


def cannot_open(path: Path, st: os.stat_result, process: Process) -> str:
    """What to do about a file that exists and that *process* was not allowed to open."""
    mode = stat.S_IMODE(st.st_mode)
    said = (
        f"{path} exists but this process cannot open it (mode {mode:o}, owner {st.st_uid}:{st.st_gid}, this process "
        f"is uid {process.uid})"
    )
    allowed = mode & (
        stat.S_IRUSR if st.st_uid == process.uid else stat.S_IRGRP if st.st_gid in process.gids else stat.S_IROTH
    )
    if allowed:
        return f"{said}; its mode allows that, so something else forbids it: an ACL, SELinux or AppArmor"
    return f"{said}; {fix(path, st, process)}"
