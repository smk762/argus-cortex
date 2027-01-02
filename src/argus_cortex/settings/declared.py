"""Declared settings: one list per service that is read at runtime and rendered as its ``.env.example``.

A service lists what it reads once, as :class:`Setting` values, and reads each one through it::

    from argus_cortex.settings import Setting, service_env

    CORS_ORIGINS = Setting(
        service_env("lens", "CORS_ORIGINS"),          # ARGUS_LENS_CORS_ORIGINS
        "Origins a browser may call the API from, comma-separated.",
        aliases=("LENS_CORS_ORIGINS",),                # the old name, still read
    )
    SETTINGS = (CORS_ORIGINS, ...)

    origins = CORS_ORIGINS.get()

``python -m argus_cortex.settings --env-example argus_lens.config:SETTINGS`` writes ``.env.example`` from that list,
and ``--check`` fails when the committed file differs, as ``schema --check`` does for a wire schema. The file can then
no longer drift from the code.

* **The name convention** is ``ARGUS_<SERVICE>_<NAME>`` (:func:`service_env`) for a service's own variable, and
  ``ARGUS_<PEER>_URL`` for a peer (:mod:`argus_cortex.peers`). ADR-0010 records why.
* **Old names keep working.** :meth:`Setting.get` reads the name, then each alias in order. Reading a value from an
  alias logs a deprecation warning once, naming both variables and never the value. When the new name is set, an
  alias that is also set is ignored, with a warning once.
* **Every line of the rendered file is commented out**, so copying it to ``.env`` changes nothing until a line is
  uncommented: a default written into ``.env`` would hide the suite file's value for that variable.
* **A protection fails closed.** With ``protects=True`` a switch such as read-only reads as on while the suite file is
  unusable and the environment doesn't set it (ADR-0026). Mark only a switch whose *on* value protects something.
* **A secret has no default and no example value.** Its line renders as ``# NAME=``.

Standard library only.
"""

from __future__ import annotations

import importlib
import logging
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from argus_cortex import settings as _settings

__all__ = [
    "EnvExampleSync",
    "Setting",
    "load_declared",
    "render_env_example",
    "service_env",
    "sync_env_example",
]

_log = logging.getLogger(__name__)

_VAR = re.compile(r"[A-Z][A-Z0-9_]*")
_SERVICE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_warned: set[tuple[str, str]] = set()
_told_on: dict[tuple[str, str], float] = {}


def service_env(service: str, name: str) -> str:
    """The variable for a service's own setting: ``service_env("lens", "CORS_ORIGINS")`` → ``ARGUS_LENS_CORS_ORIGINS``.

    *service* is the package name without ``argus-`` (lower case, single hyphens); *name* is upper-case.
    """
    if service.startswith("argus-"):
        raise ValueError(f"pass the service without its argus- prefix: {service.removeprefix('argus-')!r}")
    if not _SERVICE.fullmatch(service):
        raise ValueError(f"not a service name: {service!r} (lower-case letters, digits and single hyphens)")
    if not _VAR.fullmatch(name):
        raise ValueError(f"not a variable suffix: {name!r} (upper-case letters, digits and underscores)")
    prefix = f"ARGUS_{service.upper().replace('-', '_')}_"
    if name.startswith("ARGUS_"):
        raise ValueError(f"{name!r} already carries a prefix; pass the part after {prefix}")
    return prefix + name


def _one_line(value: str, what: str) -> None:
    # parse_env ends a line only at \r or \n, but editors and other .env readers may also break on what
    # str.splitlines does: \v, \f, \x1c-\x1e, \x85, \u2028 and \u2029.
    if value.splitlines() not in ([], [value]):
        raise ValueError(f"{what} must be one line")


@dataclass(frozen=True)
class Setting:
    """One variable a service reads: its *name*, what it is for (*help*), and how ``.env.example`` shows it.

    *default* is what the service uses when the variable is unset; *example* is a value to show instead when the
    default is unset or is not a useful hint. *aliases* are older names, read after *name*. *secret* marks a token
    or password: it may have neither a default nor an example. *section* groups lines under a heading in the
    rendered file. *protects* marks an on/off switch whose *on* value protects something: see :meth:`get`.
    """

    name: str
    help: str
    default: str | None = None
    example: str | None = None
    aliases: tuple[str, ...] = ()
    secret: bool = False
    section: str = ""
    protects: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.aliases, str):  # aliases=("X") is a common slip; it is a string, not a tuple
            raise TypeError(f"{self.name}: aliases must be a tuple of names, not a string")
        object.__setattr__(self, "aliases", tuple(self.aliases))  # a list would leave the frozen Setting unhashable
        for var in (self.name, *self.aliases):
            if not _VAR.fullmatch(var):
                raise ValueError(f"not a variable name: {var!r} (upper-case letters, digits and underscores)")
        if len(set((self.name, *self.aliases))) != 1 + len(self.aliases):
            raise ValueError(f"{self.name}: an alias repeats the name or another alias")
        if not self.help.strip():
            raise ValueError(f"{self.name}: help is required")
        if self.secret and (self.default is not None or self.example is not None):
            raise ValueError(f"{self.name}: a secret has no default or example value")
        if self.protects and (self.secret or (self.default or "").lower() not in _settings.TRUTHY | _settings.FALSY):
            raise ValueError(f"{self.name}: protects is for an on/off switch")
        for what, value in (("default", self.default), ("example", self.example), ("section", self.section)):
            if value is not None:
                _one_line(value, f"{self.name}: {what}")
        for what, value in (("default", self.default), ("example", self.example)):
            # The rendered line is NAME=value unquoted: refuse a value that would not read back as itself (surrounding
            # whitespace included: get() returns the default as declared, but a value read back is stripped).
            if value is None:
                continue
            parsed, bad = _settings.parse_env(f"{self.name}={value}")
            if bad or parsed.get(self.name) != value:
                raise ValueError(f"{self.name}: {what} would not read back from .env.example as written")

    def _found(self) -> tuple[str, str, str] | None:
        """``(where, var, value)`` for the first of name and aliases set in the environment, else in the suite file.

        Every name is tried in the environment before any in the file, so the suite file never overrides a
        variable the process was given, even under an old name. A value :func:`~argus_cortex.settings.apply` copied
        into the environment from the file still counts as the file's.
        """
        names = (self.name, *self.aliases)
        for var in names:
            value = os.environ.get(var, "").strip()
            if value and not _settings._applied_from_file(var):
                return "env", var, value
        file = _settings.suite_settings()
        for var in names:
            value = file.get(var, "").strip()
            if not value and _settings._applied_from_file(var):
                value = os.environ.get(var, "").strip()
            if value:
                return "file", var, value
        return None

    def get(self) -> str | None:
        """The value: from *name*, else the first alias set, else *default*. The environment is read first (name,
        then aliases), then the suite file the same way; blank is unset.

        With *protects*, the value is ``"1"`` when the environment doesn't set the switch and the suite file is unusable,
        in doubt (NUL bytes), or has a damaged line that names the switch or an alias (ADR-0026). Unlike a token, an *off*
        on a good line, or one :func:`~argus_cortex.settings.apply` copied, doesn't stand then: the damaged line may
        have said on. An error in the log says why and what to fix, at most once per ``settings.UNUSABLE_LOG_EVERY_S``. :meth:`source` still
        says where a value was found."""
        found = self._found()
        if self.protects and (found is None or (found[0] == "file" and found[2].lower() not in _settings.TRUTHY)):
            # Without the value that was found: with it, a good line would count as the answer, as it does for a token.
            if (problem := _settings._unusable((self.name, *self.aliases), form="<1 or 0>")) is not None:
                if _settings._log_due(_told_on, (self.name, problem)):
                    _log.error(
                        "%s is treated as on, because the suite file can't say whether it is off: %s. After the fix, "
                        "restart the service if it reads this switch at startup. To choose without the file, set %s to "
                        "1 or 0 in the service's own environment and restart it",
                        self.name,
                        problem,
                        self.name,
                    )
                return "1"
            found = self._found()  # again: the file may have been fixed between the two reads above
        if found is None:
            return self.default
        _, var, value = found
        if var != self.name:
            _warn_once(var, f"{var} is an old name for {self.name}; it is still read, but rename it")
        else:
            for alias in self.aliases:
                if _settings.get(alias) is not None:
                    _warn_once(alias, f"{alias} is ignored because {self.name} is set; remove it")
        return value

    def source(self) -> str | None:
        """Where :meth:`get` finds the value: ``"env:<NAME>"``, ``"file:<NAME>"``, ``"default"`` or ``None``."""
        found = self._found()
        if found is None:
            return "default" if self.default is not None else None
        where, var, _ = found
        return f"{where}:{var}"


def _warn_once(var: str, message: str) -> None:
    key = (var, message)
    if key not in _warned:
        _warned.add(key)
        _log.warning("settings: %s", message)


def _comment(text: str) -> list[str]:
    return [f"# {line}".rstrip() for line in text.strip().splitlines()]


def render_env_example(declared: Iterable[Setting], *, command: str, title: str = "") -> str:
    """``.env.example`` for *declared*, in the order given, grouped by ``section`` in order of first appearance (the
    settings with no section first, so none of them sits under another section's heading).

    *command* regenerates the file and is named in its header. Raises ``ValueError`` when a name or alias is
    declared twice.
    """
    items = list(declared)
    seen: dict[str, str] = {}
    for item in items:
        if not isinstance(item, Setting):
            raise TypeError(f"not a Setting: {item!r}")
        for var in (item.name, *item.aliases):
            if var in seen:
                raise ValueError(f"{var} is declared twice (by {seen[var]} and {item.name})")
            seen[var] = item.name
    _one_line(command, "command")
    _one_line(title, "title")

    # Settings with no section come first: after a "## heading" they would read as part of that section.
    sections: dict[str, list[Setting]] = {"": []}
    for item in items:
        sections.setdefault(item.section, []).append(item)
    if not sections[""]:
        del sections[""]

    out = [f"# {title}" if title else "# Settings this service reads."]
    out += [
        f"# Generated by `{command}` from the settings the service declares: edit those, not this file.",
        "# Every line is commented out. A variable set here wins over the suite file (python -m argus_cortex.settings).",
    ]
    for section, members in sections.items():
        out.append("")
        if section:
            out += [f"## {section}", ""]
        for index, item in enumerate(members):
            if index:
                out.append("")
            out += _comment(item.help)
            if item.aliases:
                out.append(f"# Old name{'s' if len(item.aliases) > 1 else ''}, still read: {', '.join(item.aliases)}.")
            if item.secret:
                out.append("# Secret: keep it out of version control.")
            elif item.default is not None and item.example is not None:
                out.append(f"# Default: {item.default or '(blank)'}.")
            value = "" if item.secret else (item.example if item.example is not None else item.default or "")
            out.append(f"# {item.name}={value}")
    return "\n".join(out) + "\n"


class EnvExampleSync(NamedTuple):
    """The outcome of :func:`sync_env_example`: whether it succeeded, and a message to print."""

    ok: bool
    message: str


def sync_env_example(rendered: str, path: Path, *, check: bool = False, command: str) -> EnvExampleSync:
    """Write *rendered* to *path*, or with *check* compare it with the file committed there. A missing file is
    stale. *command* is named in the stale message."""
    if check:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        if existing != rendered:
            return EnvExampleSync(False, f"{path} is stale: run `{command}` and commit the result.")
        return EnvExampleSync(True, f"{path} is up to date.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rendered, encoding="utf-8")
    return EnvExampleSync(True, f"Wrote {path}")


def load_declared(spec: str) -> tuple[Setting, ...]:
    """The settings named by ``module:ATTRIBUTE`` (a sequence of :class:`Setting`), imported."""
    module_name, sep, attr = spec.partition(":")
    if not sep or not module_name or not attr:
        raise ValueError(f"expected MODULE:ATTRIBUTE, got {spec!r}")
    value = getattr(importlib.import_module(module_name), attr)
    if isinstance(value, Setting) or not isinstance(value, Iterable):
        raise TypeError(f"{spec} is not a sequence of Setting")
    items = tuple(value)
    for item in items:
        if not isinstance(item, Setting):
            raise TypeError(f"{spec} holds something that is not a Setting: {type(item).__name__}")
    return items
