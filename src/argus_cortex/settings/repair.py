"""What the log says about a suite file cortex won't use (ADR-0025).

A command is given in two cases only: this process owns the file and no other group is involved (``chmod 600``), or
an empty directory is in its place (``rmdir``). Anything else depends on who else uses the file, which cortex can't
see, so the text says what is wrong, what this service needs and which docs section has the recipes.

For the log and the command line, never a reply. Standard library only.
"""

from __future__ import annotations

import os
import shlex
import stat
from pathlib import Path
from typing import NamedTuple

DOCS_HEADING = "Fixing a suite file a service can't use"
DOCS = f'argus-cortex\'s docs/paved-roads.md, "{DOCS_HEADING}"'
_REREAD = "the token is read again on the next request"


class Process(NamedTuple):
    """The process that has to read the file."""

    uid: int
    gids: tuple[int, ...]
    container: bool


def in_container() -> bool:
    return (
        os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv") or "KUBERNETES_SERVICE_HOST" in os.environ
    )


def this_process() -> Process:
    """POSIX only."""
    return Process(os.geteuid(), tuple(sorted({os.getegid(), *os.getgroups()})), in_container())


def reread_note() -> str:
    """When a file whose content was corrected is seen."""
    if in_container():
        return f"{_REREAD}, but a file mounted by itself must be edited in place, or the container recreated"
    return f"no restart is needed: {_REREAD}"


def not_a_file(path: Path, st: os.stat_result) -> str:
    """What is at *path* when it is not a regular file, and what to do."""
    if not stat.S_ISDIR(st.st_mode):
        return (
            f"{path} is not a regular file; name the suite file in ARGUS_ENV_FILE, or set ARGUS_ENV_FILE=off if this "
            "service uses none, and restart it"
        )
    try:
        empty = not os.listdir(path)
    except OSError:
        empty = False
    if not empty:
        return f"{path} is a directory, not a file; name the file itself in ARGUS_ENV_FILE and restart the service"
    if in_container():
        return (
            f"{path} is an empty directory, not a file. Docker makes one when a compose file mounts a single file that "
            f"does not exist on the host: see {DOCS}"
        )
    sudo = "" if os.access(path.parent, os.W_OK) else "sudo "
    return (
        f"{path} is an empty directory, not a file; run: {sudo}rmdir {shlex.quote(str(path))} (then create the file "
        f"there; no restart is needed: {_REREAD})"
    )


def refused(path: Path, st: os.stat_result, fault: str, process: Process) -> str:
    """Why the regular file at *path*, seen as *st*, is not used by *process*, and what to do."""
    mode = stat.S_IMODE(st.st_mode)
    said = f"{path} {fault} (owner {st.st_uid}, group {st.st_gid}, mode {mode:o}); "
    if mode & (stat.S_IWGRP | stat.S_IWOTH):
        said += "others could have changed it, so check its values first; "
    # A group with its owner's number, or root's, is nobody else's. Any other may be there for a reason.
    if st.st_uid == process.uid and st.st_gid in (process.uid, 0) and mode != 0o600 and not process.container:
        sudo = "sudo " if process.uid < 1000 else ""  # nobody logs in as a service account
        return f"{said}run: {sudo}chmod 600 {shlex.quote(str(path))} (no restart is needed: {_REREAD})"
    who = f"uid {process.uid}, groups {', '.join(map(str, process.gids)) or 'none'}"
    return (
        f"{said}this service ({who}{', in a container' if process.container else ''}) needs a file it owns with mode "
        f"600, or root's file with group argus{' (gid 8120)' if process.container else ''}, mode 640 and itself in that "
        f"group: see {DOCS}"
    )


def cannot_open(path: Path, st: os.stat_result) -> str:
    """What to do about a file that exists and that this process was not allowed to open."""
    if not hasattr(os, "geteuid"):  # not POSIX
        return f"{path} exists but this process cannot open it; let the service's user read it"
    return refused(path, st, "exists but this process cannot open it", this_process())
