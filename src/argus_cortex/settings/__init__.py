"""One owner-only file for the settings every Argus service on a host shares.

Each service keeps its own configuration. What repeats across them (the GPU broker's URL and token, where the
detector servers are, store credentials) goes in one **suite file** instead of a copy per repo::

    # ~/.config/argus/suite.env  (mode 600)
    ARGUS_GPU_BROKER_URL=http://vramstoker.lan:8120
    ARGUS_GPU_BROKER_TOKEN=...
    ARGUS_NUDENET_URL=http://retina.lan:8130

``get(name)`` reads the process environment first and the suite file second, so anything set for one service still
wins. Everything cortex itself reads (``gpu``, ``store``, ``auth``, ``server.env_flag``, ``peers``) goes through it,
so a service picks the file up with no code change. ``apply()`` copies the file's values into ``os.environ`` for
code that reads the environment directly (a service's own settings, ``HF_TOKEN``). A service declares what it reads
as :class:`Setting` values (:mod:`argus_cortex.settings.declared`), which also render its ``.env.example``.

* **Where.** ``ARGUS_ENV_FILE`` names the file (``off`` or ``none`` disables it). Unset, the first of
  ``$XDG_CONFIG_HOME/argus/suite.env`` (``~/.config/argus/suite.env``) and ``/etc/argus/suite.env`` that exists.
* **In a container** the file is ``/etc/argus/suite.env``, owned by root with group ``argus`` (gid ``SUITE_GID``)
  and mode 640. Mount the *directory* ``/etc/argus`` read-only and give the service ``group_add: ["8120"]``. That
  one file works for an image that runs as root, for one that does not, and for a host user in the group, and no
  other local user can read it. A bind mount of your own mode-600 file works for neither kind of image. Every
  container that mounts ``/etc/argus`` sees every file in it, so keep only ``suite.env`` there, and put in it only
  values every argus container may hold (ADR-0013). The first time a process reads ``/etc/argus/suite.env`` it
  lists that directory once and logs a warning naming anything else there, by name only.
  ``python -m argus_cortex.settings --container`` prints the steps; ``--as UID:GID`` checks a file against a
  container's user before you start it, and names any other file beside it.
* **Blank is unset.** ``NAME=`` in the environment (what compose's ``${NAME:-}`` produces) falls through to the file.
* **Owner-only, or it is not read.** On POSIX the file must belong to this user or root, must not be writable by
  group or others, and must never be readable by others, root-owned or not. Only a root-owned file may be readable
  by its group, and only when that group is ``argus`` (the ``root:argus`` 640 layout above, ADR-0011). A refused or
  unreadable file, or a missing one that ``ARGUS_ENV_FILE`` names, is a warning, then every feature it would have
  configured is off, except a read-only switch (a name ending in ``_READ_ONLY``): that reads as on, so writes stay
  refused, until the file can be read (ADR-0025).
* **An unusable file is not "no token".** When the file exists but is refused or unreadable, ``ARGUS_ENV_FILE`` names
  one that doesn't exist, or a symbolic link in its place leads to nothing, a route guarded by a
  token that is not in the environment answers ``503``, on loopback too (ADR-0025, :mod:`argus_cortex.auth`). The
  log names the file, what is wrong and how to fix it (:mod:`argus_cortex.settings.repair`).
* **Values are never logged.** Warnings and ``python -m argus_cortex.settings`` name variables and the file, and
  nothing else.
* **Re-read when it changes** (one ``stat`` per lookup), so rotating a token needs no restart. A value
  a service reads once at startup, or through :func:`apply`, does.

Standard library only.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import shlex
import stat
import threading
import time
import types
from collections.abc import Collection, Iterator, Mapping
from pathlib import Path
from typing import NamedTuple, overload

from argus_cortex.settings import repair

__all__ = [
    "ENV_FILE_VAR",
    "EnvExampleSync",
    "FALSY",
    "MAX_FILE_BYTES",
    "SUITE_GID",
    "SUITE_GROUP",
    "Setting",
    "SettingsRefused",
    "TRUTHY",
    "apply",
    "env_flag",
    "environ",
    "get",
    "get_float",
    "get_int",
    "parse_env",
    "read_suite_file",
    "render_env_example",
    "service_env",
    "source",
    "suite_file",
    "suite_file_candidates",
    "suite_settings",
    "sync_env_example",
]

_log = logging.getLogger(__name__)

ENV_FILE_VAR = "ARGUS_ENV_FILE"
SUITE_DIR = "argus"
SUITE_FILE = "suite.env"
SYSTEM_SUITE_FILE = "/etc/argus/suite.env"
SUITE_GROUP = "argus"
SUITE_GID = 8120
"""The group that may read a host's ``/etc/argus/suite.env`` (root-owned, mode 640). The number is fixed so a compose
file can name it in ``group_add`` whatever user its image runs as."""
_CONTAINER_HINT = "for a container, see: python -m argus_cortex.settings --container"
DISABLED = frozenset({"off", "none"})
MAX_FILE_BYTES = 64 * 1024

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Variables apply() never sets: they change which code a process or its children load (the shell, the dynamic
# loader, an interpreter's startup options, git's helper commands), or which proxy and CA bundle its HTTP clients
# trust. Matched whole, in any case: http_proxy is usually lower-case.
_NOT_APPLIED = re.compile(
    r"(PATH|IFS|ENV|BASH_ENV|BASH_FUNC_.*|LD_.*|DYLD_.*|PYTHON.*"
    r"|NODE_OPTIONS|NODE_PATH|JAVA_TOOL_OPTIONS|JDK_JAVA_OPTIONS|_JAVA_OPTIONS"
    r"|PERL5OPT|PERL5LIB|RUBYOPT|RUBYLIB|GIT_.*"
    r"|SSL_CERT_FILE|SSL_CERT_DIR|REQUESTS_CA_BUNDLE|CURL_CA_BUNDLE|(HTTPS?|FTP|ALL|NO)_PROXY"
    r"|" + ENV_FILE_VAR + ")",
    re.IGNORECASE,
)


_TRAILING_COMMENT = re.compile(r"\s+#.*")
# Only \r\n, \r and \n end a line: str.splitlines also breaks on \f, \v, \x1c-\x1e, \x85, U+2028 and U+2029, which
# would cut a literal value short and shift every line number reported after it.
_LINE_END = re.compile(r"\r\n|\r|\n")
_EXPORT = re.compile(r"\Aexport\s+")  # the keyword, then any whitespace (a tab included)


class SettingsRefused(ValueError):
    """The suite file exists but will not be read. The message names the file and the reason, never a value."""


def parse_env(text: str) -> tuple[dict[str, str], list[int]]:
    """Parse ``NAME=value`` lines into a dict, with the 1-based numbers of the lines that were not understood.

    Blank lines and ``#`` comments are skipped, and a leading ``export`` is allowed. A value that opens with a quote
    is the text up to the matching closing quote, which may be followed only by a `` #`` comment; anything else
    after it, or no closing quote, makes the line bad. There is no interpolation, escaping or line continuation: a
    value is literal. An unquoted value ends at `` #``. A later line wins.

    A bad line whose name is valid still sets that name, to the line's whole value text, quotes included. A typo then
    reaches the caller as a value it does not recognise, which it refuses or warns about, rather than as unset, which
    for a protection flag or a token can mean switched off. A line whose value holds a NUL is the exception: it is
    bad and sets nothing, so an earlier line for that name stays in force (the environment cannot hold a NUL, and a
    corrupted line must not replace a value that was valid).
    """
    values: dict[str, str] = {}
    bad: list[int] = []
    for number, raw in enumerate(_LINE_END.split(text), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = _EXPORT.sub("", line, count=1)
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or not _NAME.fullmatch(name):
            bad.append(number)
            continue
        if "\x00" in value:
            bad.append(number)
            continue
        unstripped, value = value, value.strip()
        if value[:1] in ("'", '"'):
            close = value.find(value[0], 1)
            rest = value[close + 1 :] if close > 0 else ""
            if close < 0 or (rest and not _TRAILING_COMMENT.fullmatch(rest)):
                if not bad or bad[-1] != number:
                    bad.append(number)
            else:
                value = value[1:close]
        else:
            # Split before stripping, so the space in "FOO= # note" still marks a comment and FOO is blank.
            value = re.split(r"\s+#", unstripped, maxsplit=1)[0].strip()
        values[name] = value
    return values, bad


def suite_file_candidates() -> tuple[Path, ...]:
    """Where the suite file is looked for, in order. Empty when ``ARGUS_ENV_FILE`` is ``off`` or ``none``."""
    named = os.environ.get(ENV_FILE_VAR, "").strip()
    if named.lower() in DISABLED:
        return ()
    if named:
        try:
            return (Path(named).expanduser(),)
        except RuntimeError:  # no such home directory: kept as written, and _find() refuses it
            return (Path(named),)
    out: list[Path] = []
    config_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    # A relative XDG_CONFIG_HOME is ignored, as the XDG spec says: it would name a file under whatever directory
    # the process was started in.
    if config_home and Path(config_home).is_absolute():
        out.append(Path(config_home) / SUITE_DIR / SUITE_FILE)
    else:
        with contextlib.suppress(RuntimeError):  # no home directory (a bare container user)
            out.append(Path.home() / ".config" / SUITE_DIR / SUITE_FILE)
    out.append(Path(SYSTEM_SUITE_FILE))
    return tuple(out)


def suite_file() -> Path | None:
    """The suite file that would be read: the first candidate that exists, or ``None``.

    One that is at fault for not being there or cannot be checked (:class:`_Found`) is returned too, as
    :func:`suite_settings` stops there rather than read a later candidate. Reading it then raises the ``OSError``."""
    return _find().path


class _Found(NamedTuple):
    """The first candidate that is there, or that should be: *problem* then says why it can't be used."""

    path: Path | None = None
    st: os.stat_result | None = None
    problem: str | None = None


def _find() -> _Found:
    named = bool(os.environ.get(ENV_FILE_VAR, "").strip())
    for path in suite_file_candidates():
        if named and str(path).startswith("~"):  # never a path under the working directory
            return _Found(path, None, repair.no_home(path))
        try:
            return _Found(path, os.stat(path))
        except (FileNotFoundError, NotADirectoryError):  # the latter: a service account's HOME=/dev/null
            if (problem := repair.absent(path, named)) is not None:
                return _Found(path, None, problem)
        except OSError as exc:
            # Not "absent": a later candidate must not stand in for a file that exists but cannot be stat'ed.
            return _Found(
                path,
                None,
                f"{path} cannot be checked ({exc.strerror or type(exc).__name__}), so this service can't tell whether "
                f"it has a suite file; if it uses none, set {ENV_FILE_VAR}=off in its environment and restart it. "
                f"Otherwise let it reach the file; to see where the path stops, run: namei -l {shlex.quote(str(path))}",
            )
    return _Found()


def _check_regular(path: Path, st: os.stat_result) -> None:
    """Refuse a directory, a device or a pipe. Ask before opening it: a directory can't be opened and a pipe blocks."""
    if not stat.S_ISREG(st.st_mode):
        raise SettingsRefused(repair.not_a_file(path, st))


def _check_owner_only(path: Path, st: os.stat_result, process: repair.Process | None = None) -> None:
    """Refuse a file that is not owner-only, for this process or, given *process*, for that one."""
    _check_regular(path, st)
    if st.st_size > MAX_FILE_BYTES:
        raise _too_large(path)
    if os.name != "posix":
        return
    process = process or repair.this_process()
    mode = stat.S_IMODE(st.st_mode)
    if st.st_uid not in (0, process.uid):
        fault = "belongs to another user"
    elif mode & (stat.S_IWGRP | stat.S_IWOTH):
        fault = "is writable by group or others"
    elif mode & stat.S_IROTH:
        fault = "is readable by others"
    elif st.st_uid != 0 and mode & stat.S_IRGRP:
        fault = "is readable by group"
    elif mode & stat.S_IRGRP and st.st_gid not in _suite_gids():
        # Root-owned and group-readable: only the suite group may read it (ADR-0011), not users, staff or adm.
        fault = f"is readable by a group that is not {SUITE_GROUP} ({SUITE_GID})"
    else:
        return
    raise SettingsRefused(repair.refused(path, st, fault, process))


def _suite_gids() -> frozenset[int]:
    """The gids that may read a root-owned suite file: :data:`SUITE_GID`, and the host's ``argus`` group if its gid
    differs. A container usually has no ``argus`` group name, only the gid from ``group_add``."""
    gids = {SUITE_GID}
    with contextlib.suppress(ImportError, KeyError):
        import grp  # POSIX only, and only reached on POSIX

        gids.add(grp.getgrnam(SUITE_GROUP).gr_gid)
    return frozenset(gids)


def _too_large(path: Path) -> SettingsRefused:
    return SettingsRefused(f"{path} is larger than {MAX_FILE_BYTES} bytes; make it smaller ({repair.reread_note()})")


def _stat_key(path: Path, st: os.stat_result) -> tuple[object, ...]:
    # ctime moves on every write, even when mtime is set back, so an in-place same-size rewrite is seen too.
    return (str(path), st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_mode, st.st_uid)


_NO_SETTINGS: Mapping[str, str] = types.MappingProxyType({})


class _Loaded(NamedTuple):
    """One read of the suite file. *problem* says why a file that exists gives no settings, and how to fix it.

    *garbled* holds the words on lines that did not parse, with their line numbers. They can include a secret: only
    ever look a variable's name up in it. *raw* names the variables whose value is such a line's text, as it stands.
    """

    values: Mapping[str, str] = _NO_SETTINGS
    problem: str | None = None
    path: Path | None = None
    garbled: Mapping[str, int] = types.MappingProxyType({})
    raw: frozenset[str] = frozenset()
    bad: tuple[int, ...] = ()
    doubt: str | None = None  # why a name that is not in *values* may still be in the file


def _read_suite_file_with_stat(path: Path) -> tuple[_Loaded, os.stat_result]:
    """What the file holds, and the stat of the file that was read."""
    with open(path, "rb") as handle:
        # Checked and keyed on the open descriptor, so the file that was checked is the file that is read and cached.
        st = os.fstat(handle.fileno())
        _check_owner_only(path, st)
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise _too_large(path)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SettingsRefused(f"{path} is not UTF-8 text; save it as UTF-8 ({repair.reread_note()})") from exc
    values, bad = parse_env(text)
    if bad:
        _warn_once(path, f"lines that are not NAME=value: {', '.join(map(str, bad))}")
    lines = _LINE_END.split(text) if bad else []
    garbled = {word: number for number in bad for word in _NAME.findall(lines[number - 1])}
    raw = {
        name: number
        for number in bad
        for name, value in parse_env(lines[number - 1])[0].items()
        if values[name] == value
    }
    garbled |= raw  # of several bad lines that name a variable, the one its value came from
    # Its values still stand, but a name it lacks may be there in an encoding this can't read (UTF-16).
    doubt = f"{path} holds NUL bytes, so it is not plain text; save it as UTF-8" if "\x00" in text else None
    loaded = _Loaded(
        types.MappingProxyType(values), None, path, types.MappingProxyType(garbled), frozenset(raw), tuple(bad), doubt
    )
    return loaded, st


def read_suite_file(path: str | os.PathLike[str]) -> dict[str, str]:
    """Read one suite file, strictly: raises :class:`SettingsRefused` if it is not owner-only, and ``OSError`` if it
    cannot be opened. Lines that do not parse are reported with a warning that gives their numbers; see
    :func:`parse_env` for what a bad line still sets."""
    return dict(_read_strictly(Path(path)).values)


def _read_strictly(path: Path) -> _Loaded:
    _check_regular(path, os.stat(path))
    return _read_suite_file_with_stat(path)[0]


_READ_SUITE_FILE = read_suite_file


_lock = threading.Lock()
_cache: tuple[tuple[object, ...], _Loaded, float] | None = None  # the file's key, what it held, until when
_PROBLEM_TTL_S = 2.0
"""How long a refusal stands without a change to the file: the group database it depends on can change alone."""
_warned: set[tuple[str, str]] = set()
_scanned: set[str] = set()
_MAX_NAMED = 20


def _warn_once(path: Path, message: str) -> None:
    key = (str(path), message)
    with _lock:
        if key in _warned:
            return
        _warned.add(key)
    _log.warning("suite settings file %s: %s", path, message)


def _other_entries(path: Path) -> list[str]:
    """The names of the entries beside *path* in its directory, sorted; raises ``OSError`` if it cannot be listed.

    Everything counts, hidden files and directories included: an editor's swap file, a backup or an interrupted
    atomic write's temporary file holds a full copy of the secrets, and a container that mounts the directory can
    read it as easily as the suite file. A name that is not printable is shown escaped, so it cannot forge a log line.
    """
    with os.scandir(path.parent) as entries:
        names = [entry.name for entry in entries if entry.name != path.name]
    return sorted(name if name.isprintable() else ascii(name) for name in names)


def _warn_about_neighbours(path: Path) -> None:
    """Once per process and path: warn if the mounted directory holds anything besides the suite file (ADR-0013).

    Only for the file in the system directory, the one containers mount; a host user's own directory is mounted
    nowhere. Names only, never content. Never raises: a directory that cannot be listed is a debug line.
    """
    if path.parent != Path(SYSTEM_SUITE_FILE).parent:
        return
    with _lock:
        if str(path) in _scanned:
            return
        _scanned.add(str(path))
    try:
        others = _other_entries(path)
    except OSError as exc:
        _log.debug("suite settings directory %s: not listed (%s)", path.parent, type(exc).__name__)
        return
    if not others:
        return
    shown = ", ".join(others[:_MAX_NAMED])
    if len(others) > _MAX_NAMED:
        shown += f" and {len(others) - _MAX_NAMED} more"
    _log.warning(
        "suite settings directory %s also holds %s: every container that mounts it can read them; keep only %s there "
        "(ADR-0013)",
        path.parent,
        shown,
        path.name,
    )


def suite_settings() -> Mapping[str, str]:
    """The suite file's values, read-only, or an empty mapping when there is no usable file. Never raises.

    The file is the first candidate that exists (:func:`suite_file`). If it is refused or cannot be read, that is
    reported once in the log and there are no settings: a later candidate is not read in its place, so a user file
    with the wrong mode is fixed, not silently replaced by the system file's values.
    """
    return _load_suite_file().values


def _unusable(names: Collection[str], found: str = "") -> str | None:
    """Why the suite file cannot say whether any of *names* is set, or ``None`` when it can or there is no file.

    Either the whole file is unusable, or a line naming one of *names* did not parse. *found* is the value the lookup
    gave, if any: it is good unless it is the text of such a line, so a value from the environment never needs the file.
    The text names the file and the fix, never a value; it is for the log, not for a reply.
    """
    loaded = _load_suite_file()
    if found:
        names = [name for name in names if name in loaded.raw and loaded.values[name].strip() == found]
        if not names:
            return None
    if loaded.problem is not None or loaded.path is None:
        return loaded.problem
    for name in names:
        if (number := loaded.garbled.get(name)) is not None:
            # apply() put the line's text into the environment, which wins over the file until the process ends.
            then = "then restart the service" if _applied_from_file(name) else repair.reread_note()
            return (
                f"{loaded.path} line {number} names {name} but is not NAME=value; write it as {name}=<token> ({then})"
            )
    return loaded.doubt and f"{loaded.doubt} ({repair.reread_note()})"


def _load_suite_file() -> _Loaded:
    global _cache
    path, st, problem = _find()
    if path is None:
        return _Loaded()
    if st is None:  # not cached: the file may appear, or become reachable, at any time
        _warn_once(path, f"not read: {problem}")
        return _Loaded(problem=problem)
    key = _stat_key(path, st)
    with _lock:
        if _cache is not None and _cache[0] == key and time.monotonic() < _cache[2]:
            return _cache[1]
    loaded = _Loaded()
    cache_key: tuple[object, ...] | None = key
    try:
        _check_regular(path, st)
        # A read-only view: every caller shares the cached mapping, so none may change it for the others.
        if read_suite_file is _READ_SUITE_FILE:
            loaded, read_st = _read_suite_file_with_stat(path)
            cache_key = _stat_key(path, read_st)
        else:
            loaded = _Loaded(types.MappingProxyType(read_suite_file(path)), None, path)
            try:
                post_st = os.stat(path)
            except OSError:
                cache_key = None
            else:
                if _stat_key(path, post_st) != key:
                    cache_key = None
    except FileNotFoundError:  # removed since the stat, and asked again next time
        return _Loaded(problem=repair.absent(path, bool(os.environ.get(ENV_FILE_VAR, "").strip())))
    except SettingsRefused as exc:
        _warn_once(path, f"not read: {exc}")
        loaded = _Loaded(problem=str(exc))
    except PermissionError:
        _warn_once(path, f"not read: this process cannot open it ({_CONTAINER_HINT})")
        loaded = _Loaded(problem=repair.cannot_open(path, st))
    except Exception as exc:
        # Never raises: a malformed or unexpected failure must not crash every settings caller. Not cached: it may
        # pass (too many open files) without the file changing, and a guarded route is closed until it does.
        _warn_once(path, f"not read ({type(exc).__name__})")
        return _Loaded(
            problem=f"{path} could not be read ({getattr(exc, 'strerror', None) or type(exc).__name__}); it is tried again "
            f"on the next request ({repair.reread_note()})"
        )
    else:
        _warn_about_neighbours(path)
    if loaded.problem is not None:
        try:
            post_st = os.stat(path)
        except OSError:
            cache_key = None
        else:
            if _stat_key(path, post_st) != key:
                cache_key = None
    if cache_key is not None:
        with _lock:
            _cache = (cache_key, loaded, math.inf if loaded.problem is None else time.monotonic() + _PROBLEM_TTL_S)
    return loaded


@overload
def get(name: str) -> str | None: ...
@overload
def get(name: str, default: str) -> str: ...
@overload
def get(name: str, default: str | None) -> str | None: ...
def get(name: str, default: str | None = None) -> str | None:
    """The setting *name*, stripped: from the process environment, else the suite file, else *default*.

    A blank value counts as unset at both levels.
    """
    value = os.environ.get(name, "").strip()
    if value:
        return value
    value = suite_settings().get(name, "").strip()
    return value or default


def get_int(name: str | Setting, default: int) -> int:
    """The setting *name* as an ``int``, read as :func:`get` reads it; *default* when it is unset or blank.

    A value that is not a base-10 integer logs a warning naming the variable (never the value) and gives *default*,
    so a typo is visible in the logs instead of crashing the import that reads it. Bound the result yourself
    (``max(1, get_int(...))``) where zero or a negative number makes no sense.

    *name* may be a declared :class:`Setting`, so a renamed variable's old names are still read. Its own ``default``
    wins over *default*, which then covers a setting that declares none, or a value that is not an integer.
    """
    if isinstance(name, Setting):
        raw, name = name.get(), name.name
    else:
        raw = get(name)
    if raw is None:
        return default
    try:
        return int(raw, 10)
    except ValueError:
        if name not in _not_int:  # once per name: a caller may read it on every request
            _not_int.add(name)
            _log.warning("setting %s is not an integer; using the default %d", name, default)
        return default


_not_int: set[str] = set()
_not_float: set[str] = set()


def get_float(name: str | Setting, default: float) -> float:
    """The setting *name* as a finite ``float``, read as :func:`get_int` reads an int; *default* when unset or blank.

    A value that is not a finite number (unparseable, ``nan``, ``inf``, ``-inf``) logs a warning naming the variable
    (never the value) once per name and returns *default*, instead of crashing the import that reads it.

    *name* may be a declared :class:`Setting`, so a renamed variable's old names are still read.
    """
    if isinstance(name, Setting):
        raw, name = name.get(), name.name
    else:
        raw = get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        if name not in _not_float:  # once per name: a caller may read it on every request
            _not_float.add(name)
            _log.warning("setting %s is not a finite number; using the default %r", name, default)
        return default
    return value


def source(name: str) -> str | None:
    """Where :func:`get` finds *name*: ``"env"``, ``"file"`` or ``None``."""
    if os.environ.get(name, "").strip():
        return "env"
    if suite_settings().get(name, "").strip():
        return "file"
    return None


class _Environ(Mapping[str, str]):
    """The process environment with the suite file behind it, as a read-only mapping. Blank values are absent."""

    def __getitem__(self, name: str) -> str:
        value = get(name)
        if value is None:
            raise KeyError(name)
        return value

    def __iter__(self) -> Iterator[str]:
        seen = {k for k, v in os.environ.items() if v.strip()}
        seen |= {k for k, v in suite_settings().items() if v.strip()}
        return iter(sorted(seen))

    def __len__(self) -> int:
        return sum(1 for _ in self)


environ: Mapping[str, str] = _Environ()
"""``os.environ`` with the suite file behind it, for code that takes an ``env`` mapping."""


def apply(names: Collection[str] | None = None) -> list[str]:
    """Copy suite-file values into ``os.environ`` where the variable is unset or blank; returns the names set.

    For code that reads the environment directly: call it once at startup, before that code runs. *names* limits it
    to those variables. Variables that change what a process or its children load (``PATH``, ``LD_*``, ``DYLD_*``,
    ``PYTHON*``, ``NODE_OPTIONS``, ``JAVA_TOOL_OPTIONS``, ``PERL5OPT``, ``RUBYOPT``, ``GIT_*``, ``BASH_FUNC_*``) or
    which proxy and CA bundle its HTTP clients trust (``HTTP_PROXY`` and its kin, ``SSL_CERT_FILE``, ``REQUESTS_CA_BUNDLE``) are
    never set from the file, in any letter case: set those in the service's own environment. A single name may be
    passed as a plain string.
    """
    wanted = None if names is None else frozenset((names,) if isinstance(names, str) else names)  # not a substring
    applied: list[str] = []
    for name, value in suite_settings().items():
        if wanted is not None and name not in wanted:
            continue
        if not value.strip() or os.environ.get(name, "").strip():
            continue
        if _NOT_APPLIED.fullmatch(name):
            _log.warning("suite settings: %s is not applied to the environment from a file", name)
            continue
        os.environ[name] = value.strip()
        _applied[name] = value.strip()
        applied.append(name)
    return sorted(applied)


_applied: dict[str, str] = {}  # what apply() put into os.environ, so a declared Setting still reads it as the file's


def _applied_from_file(name: str) -> bool:
    """Whether *name*'s environment value is the one :func:`apply` copied there from the suite file, unchanged."""
    value = _applied.get(name)
    return value is not None and os.environ.get(name, "").strip() == value


# At the end: declared.py reads get() and source() from this module.
from argus_cortex.settings.declared import (  # noqa: E402
    EnvExampleSync,
    Setting,
    render_env_example,
    service_env,
    sync_env_example,
)

# Recognised env-flag spellings. A *set* value in neither set is a
# misconfiguration (a typo like ``...=enabled``), surfaced by :func:`env_flag`.
TRUTHY: frozenset[str] = frozenset({"1", "true", "yes", "on"})
FALSY: frozenset[str] = frozenset({"0", "false", "no", "off", ""})


def _is_read_only_switch(names: tuple[str, ...]) -> bool:
    """A write-protection switch: ``ARGUS_PROOF_READ_ONLY`` and the old names services still set."""
    return any(var.endswith("_READ_ONLY") for var in names)


def _read_only_closed(names: tuple[str, ...], held: str) -> bool:
    """Whether a read-only switch must read as on because the suite file cannot say it is off.

    Nothing in a refused file is used. The switch is on so a protection an operator set only there is not silently
    dropped (ADR-0025). A value the file did supply, including an explicit off, is left to the caller. The error names
    the variable and the fix, never a value, and repeats at most once every five minutes per variable.
    """
    if not _is_read_only_switch(names) or (problem := _unusable(names)) is None:
        return False
    if any(suite_settings().get(var, "").strip() for var in names):
        return False
    now = time.monotonic()
    with _lock:
        last = _read_only_told.get((held, problem))
        if last is not None and now - last < _READ_ONLY_LOG_EVERY_S:
            return True
        _read_only_told[held, problem] = now
    _log.error(
        "%s can't be read because the suite file is unusable, so the read-only switch is on and writes are refused: %s",
        held,
        problem,
    )
    return True


_READ_ONLY_LOG_EVERY_S = 300.0
_read_only_told: dict[tuple[str, str], float] = {}


def env_flag(name: str | Setting) -> bool:
    """Whether env var *name* is set to a truthy string (``1``/``true``/``yes``/``on``).

    Unset or a recognised falsy value is off. A set-but-unrecognised value (a typo
    like ``ARGUS_PROOF_READ_ONLY=enabled``) raises ``ValueError``. Treating it as
    off would leave a protection flag disabled.

    A read-only switch (a name ending in ``_READ_ONLY``, a declared :class:`Setting`'s old names included) that is
    not set in the environment reads as on when the suite file exists but cannot be used. Treating that as off would
    drop a write protection the file may hold (ADR-0025). A value in the environment still wins, including an
    explicit off. No file, or a safe file that does not set the switch, is still off.

    *name* may be a declared :class:`~argus_cortex.settings.Setting`, so a renamed flag set under an old name stays
    on. The error then names the variable that holds the value.
    """
    if isinstance(name, Setting):
        names = (name.name, *name.aliases)
        raw = (name.get() or "").lower()
        held = (name.source() or "").partition(":")[2] or name.name
    else:
        names = (name,)
        raw = get(name, "").lower()
        held = name
    if raw in TRUTHY:
        return True
    if raw not in FALSY:
        raise ValueError(
            f"env flag {held} is set to an unrecognised value {raw!r}; refusing rather than turning it off"
        )
    # The environment wins, an explicit off included. A blank there is unset and falls through to the file.
    if any(os.environ.get(var, "").strip() for var in names):
        return False
    if _read_only_closed(names, held):
        return True
    return False
