"""``python -m argus_cortex.settings``: show which suite file is in use and what it sets, or create one.

``--container`` prints how to set a host up so its containers can read the file, and ``--as UID[:GID,...]`` says
whether a container running as that user would read it. ``--env-example MODULE:ATTRIBUTE [--check]`` writes (or
checks) a service's ``.env.example`` from the settings it declares. It prints variable names and where each comes from, never
a value.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shlex
import stat
import sys
from pathlib import Path

from argus_cortex.settings import (
    DISABLED,
    ENV_FILE_VAR,
    SUITE_GID,
    SUITE_GROUP,
    SYSTEM_SUITE_FILE,
    SettingsRefused,
    _check_owner_only,
    _find,
    _other_entries,
    _read_strictly,
    source,
    suite_file_candidates,
)
from argus_cortex.settings.declared import load_declared, render_env_example, sync_env_example
from argus_cortex.settings.repair import DOCS, Process, absent, cannot_open, no_home

TEMPLATE = """\
# Argus suite settings: what every Argus service on this host shares.
# Keep this file owner-only (chmod 600); a group- or world-readable copy is not read.
# Containers cannot read it from here: run `python -m argus_cortex.settings --container`.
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
"""


def _init(path: Path) -> int:
    if path.exists():
        print(f"{path} already exists; not overwritten", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Created owner-only from the start, never widened and then narrowed.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(TEMPLATE)
    print(f"created {path} (mode 600)")
    return 0


def _show() -> int:
    candidates = suite_file_candidates()
    if not candidates:
        print(f"suite file: disabled ({ENV_FILE_VAR})")
        return 0
    path, st, problem = _find()
    if path is None:
        print("suite file: none. Looked for:")
        for candidate in candidates:
            print(f"  {candidate}")
        print("Create one with: python -m argus_cortex.settings --init")
        return 0
    if st is None:
        print(f"suite file: {path}\n  NOT READ: {problem}", file=sys.stderr)
        return 1
    try:
        loaded = _read_strictly(path)
    except (SettingsRefused, OSError) as exc:
        reason: object = exc if isinstance(exc, SettingsRefused) else type(exc).__name__
        if isinstance(exc, PermissionError):
            with contextlib.suppress(OSError):  # its directory may be the part that is closed
                reason = cannot_open(path, os.stat(path))
        print(f"suite file: {path}\n  NOT READ: {reason}", file=sys.stderr)
        return 1
    print(f"suite file: {path}")
    if path.parent == Path(SYSTEM_SUITE_FILE).parent:  # the directory containers mount
        _say_neighbours(path)
    names = sorted(name for name, value in loaded.values.items() if value.strip())
    if not names:
        print("  sets nothing")
    for name in names:
        note = "overridden by this process's environment" if source(name) == "env" else "in use"
        print(f"  {name}: {note}")
    for number in loaded.bad:
        print(
            f"  line {number} is not NAME=value: if it sets a token, the routes that need it are closed",
            file=sys.stderr,
        )
    if loaded.doubt:
        print(f"  {loaded.doubt}: the routes whose token is not listed above are closed", file=sys.stderr)
    return 1 if loaded.bad or loaded.doubt else 0


SETUP_SCRIPT = "https://raw.githubusercontent.com/smk762/argus-cortex/main/deploy/setup-host.sh"

CONTAINER_STEPS = """\
Containers read the suite file from {system}: owned by root, group {group} (gid {gid}), mode 640.
One file then serves an image that runs as root, one that does not, and you; no other local user can read it.

On the host, once. A script does it (it shows each change and asks first; `--check` changes nothing, and
`--gpu-lock` makes the GPU lock directory below too). Download it, read it, run it
(the link works from the first release after 0.30.0 on):

  curl -fsSLO {script}
  sh setup-host.sh

Or by hand:

  sudo groupadd --gid {gid} {group}
  sudo usermod -aG {group} "$USER"
  sudo install -d -m 755 {system_dir}
  sudo install -o root -g {group} -m 640 {mine} {system} && rm {mine}

The group takes effect at your next login. The ``rm`` runs only after ``install`` succeeds, so a failed install
leaves your copy. Removing your own copy then keeps one file: with none of your own, your shell reads {system}
too.

Edit it afterwards with: sudoedit {system}

In each service's compose file:

    volumes:
      - {system_dir}:{system_dir}:ro
    group_add:
      - "{gid}"

Mount the directory because a single-file mount keeps the old file after an editor or `install` replaces it, so a
rotated token would not reach the container; and because a host with no suite file then still starts (Docker
creates an empty directory). `group_add` is harmless for an image that runs as root.

Keep only {system_name} in {system_dir}: every container that mounts it can read every file there, so put any
other secret, backup or per-service file somewhere else. Every argus container reads every value in
{system_name}, so put in it only values every argus container may hold (an HF token: a fine-grained read-only
one); a secret only one service needs goes in that service's own environment or secret. A service logs a
warning naming anything else it finds in {system_dir} (ADR-0013).

Not this: bind-mounting your own mode-600 file. A non-root image cannot open it, and a root image refuses it
because it belongs to another user. Rootless Docker and user-namespace remapping show a root-owned file as
nobody's, so there pass values instead (compose `env_file:` with `required: false`).

Check before starting a container: python -m argus_cortex.settings --as <uid>:{gid}
"""


GPU_LOCK_STEPS = """
The host GPU lease (ARGUS_GPU_COORDINATOR=lease, or a broker's fallback) shares one lock file between every GPU
service on the host. Its directory is {lock_dir}: root, group {group}, mode {dir_mode:o} (setgid, so the lock file
gets group {group}; cortex makes it {file_mode:o}). /run is emptied at boot, so a tmpfiles.d line makes it:

  echo '{tmpfiles_line}' | sudo tee /etc/tmpfiles.d/argus-gpu.conf
  sudo systemd-tmpfiles --create /etc/tmpfiles.d/argus-gpu.conf

In each GPU service's compose file, mount it at the same path (group_add above covers the group):

    volumes:
      - ${{ARGUS_GPU_LOCK_DIR:-{lock_dir}}}:{lock_dir}
    environment:
      - ARGUS_GPU_LEASE_PATH={lock_dir}/{lock_name}

Moving from /tmp/argus-gpu: stop the GPU services, set up {lock_dir}, change each compose file (or ARGUS_GPU_LOCK_DIR
in its .env), start them again, then remove /tmp/argus-gpu and any tmpfiles.d line that made it.
"""


def _gpu_lock_steps() -> str:
    from argus_cortex import gpu  # noqa: PLC0415 - only this command needs it

    return GPU_LOCK_STEPS.format(
        lock_dir=gpu.LOCK_DIR,
        lock_name=gpu.LOCK_NAME,
        group=SUITE_GROUP,
        dir_mode=gpu.LOCK_DIR_MODE,
        file_mode=gpu.LOCK_FILE_MODE,
        tmpfiles_line=gpu.TMPFILES_LINE,
    )


def _container() -> int:
    candidates = [c for c in suite_file_candidates() if str(c) != SYSTEM_SUITE_FILE]
    # os.path's expanduser leaves "~" when there is no home; Path's raises
    mine = candidates[0] if candidates else Path(os.path.expanduser("~/.config/argus/suite.env"))
    print(
        CONTAINER_STEPS.format(
            system=SYSTEM_SUITE_FILE,
            system_dir=str(Path(SYSTEM_SUITE_FILE).parent),
            system_name=Path(SYSTEM_SUITE_FILE).name,
            group=SUITE_GROUP,
            gid=SUITE_GID,
            mine=mine,
            script=SETUP_SCRIPT,
        ),
        end="",
    )
    print(_gpu_lock_steps(), end="")
    return 0


def _parse_user(spec: str) -> tuple[int, list[int]]:
    uid, _, groups = spec.partition(":")
    return int(uid), [int(g) for g in groups.split(",") if g.strip()]


def _refusal_for(path: Path, st: os.stat_result, uid: int, gids: list[int]) -> str | None:
    """Why a process with these ids would not read the file with this owner, group and mode, or ``None``."""
    mode = stat.S_IMODE(st.st_mode)
    if uid == 0:
        can_open = True
    elif st.st_uid == uid:
        can_open = bool(mode & stat.S_IRUSR)
    elif st.st_gid in gids:
        can_open = bool(mode & stat.S_IRGRP)
    else:
        can_open = bool(mode & stat.S_IROTH)
    if not can_open:
        return "cannot open it"
    try:
        _check_owner_only(path, st, Process(uid, tuple(gids), container=True))
    except SettingsRefused as exc:
        return str(exc)
    return None


def _say_neighbours(path: Path) -> None:
    """Warn about other files beside the suite file: a container mounts the directory, so it can read them all."""
    try:
        others = _other_entries(path)
    except OSError as exc:
        print(
            f"could not list {path.parent} ({type(exc).__name__}); other files beside {path.name} were not checked",
            file=sys.stderr,
        )
        return
    if others:
        print(
            f"also in {path.parent}, readable by every container that mounts it: {', '.join(others)}; "
            f"keep only {path.name} there",
            file=sys.stderr,
        )


def _as_user(spec: str) -> int:
    """Would a process running as *spec* (``UID[:GID,...]``) read the suite file? Looks at owner, group and mode."""
    try:
        uid, gids = _parse_user(spec)
    except ValueError:
        print("--as takes numeric ids: UID or UID:GID[,GID...]", file=sys.stderr)
        return 2
    # A container reads the file mounted at the system path (or the one ARGUS_ENV_FILE names), never this user's own.
    # Do not pick suite_file_candidates()[0]: a single host-user candidate is not what a container sees.
    named = os.environ.get(ENV_FILE_VAR, "").strip()
    if named.lower() in DISABLED:
        print(
            f"suite file: {ENV_FILE_VAR} disables it, so nothing to check "
            "(a container with no file starts with no shared settings)"
        )
        return 0
    path = suite_file_candidates()[0] if named else Path(SYSTEM_SUITE_FILE)
    problem = no_home(path) if str(path).startswith("~") else None
    if problem or not path.exists():
        if problem := problem or absent(path, bool(named)):
            print(
                f"{problem}\nA service started with these settings refuses the requests a token guards", file=sys.stderr
            )
            return 1
        print(f"suite file: no {path}, so nothing to check (a container with no file starts with no shared settings)")
        return 0
    _say_neighbours(path)
    st = os.stat(path)
    who = f"uid {uid}" + (f" with groups {', '.join(map(str, gids))}" if gids else "")
    facts = f"owner {st.st_uid}, group {st.st_gid}, mode {stat.S_IMODE(st.st_mode):o}"
    reason = _refusal_for(path, st, uid, gids)
    if reason is not None:
        print(f"{who} would NOT read {path} ({facts}): {reason}", file=sys.stderr)
        print("Set the host up with: python -m argus_cortex.settings --container", file=sys.stderr)
        print(f"If other services use the file, first see {DOCS}", file=sys.stderr)
        return 1
    print(f"{who} would read {path} ({facts})")
    print("  its content was not read: to check that, run python -m argus_cortex.settings inside the container")
    return 0


def _env_example(spec: str, out: Path, *, title: str, check: bool) -> int:
    try:
        declared = load_declared(spec)
        command = f"python -m argus_cortex.settings --env-example {shlex.quote(spec)}"
        # The header names --out as given, so an absolute path under the working directory is written relative to
        # it: otherwise the file would carry one machine's checkout path and be stale on every other.
        shown = out
        if out.is_absolute() and out.is_relative_to(Path.cwd()):
            shown = out.relative_to(Path.cwd())
        if shown != Path(".env.example"):
            command += f" --out {shlex.quote(str(shown))}"
        if title:
            command += f" --title {shlex.quote(title)}"
        rendered = render_env_example(declared, command=command, title=title)
    except (ImportError, AttributeError, TypeError, ValueError) as exc:
        print(f"--env-example {spec}: {exc}", file=sys.stderr)
        return 1
    try:
        result = sync_env_example(rendered, out, check=check, command=command)
    except OSError as exc:
        print(f"--env-example {spec}: {out}: {exc.strerror or type(exc).__name__}", file=sys.stderr)
        return 1
    print(result.message, file=sys.stdout if result.ok else sys.stderr)
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m argus_cortex.settings", description=__doc__)
    parser.add_argument("--init", action="store_true", help="create the suite file (owner-only) from a template")
    parser.add_argument("--container", action="store_true", help="print how to share the file with containers")
    parser.add_argument(
        "--as",
        dest="as_user",
        metavar="UID[:GID,...]",
        help="say whether a process with these numeric ids (a container's user and group_add) would read the file",
    )
    parser.add_argument(
        "--env-example",
        metavar="MODULE:ATTRIBUTE",
        help="write .env.example from a service's declared settings (a sequence of argus_cortex.settings.Setting)",
    )
    parser.add_argument("--out", type=Path, default=Path(".env.example"), help="where --env-example writes")
    parser.add_argument("--title", default="", help="the first line of the file written by --env-example")
    parser.add_argument("--check", action="store_true", help="with --env-example: fail if the file is stale")
    args = parser.parse_args(argv)
    if args.check and not args.env_example:
        parser.error("--check needs --env-example")
    if args.env_example:
        return _env_example(args.env_example, args.out, title=args.title, check=args.check)
    if args.container:
        return _container()
    if args.as_user:
        return _as_user(args.as_user)
    if args.init:
        candidates = suite_file_candidates()
        if not candidates:
            print(f"{ENV_FILE_VAR} disables the suite file", file=sys.stderr)
            return 1
        if str(candidates[0]).startswith("~"):
            print(no_home(candidates[0]), file=sys.stderr)
            return 1
        return _init(candidates[0])
    return _show()


if __name__ == "__main__":
    raise SystemExit(main())
