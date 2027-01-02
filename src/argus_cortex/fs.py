"""Paths from outside stay under their root (the suite's paved road for path traversal).

Any path built from request input, a manifest, an archive member or another service's answer
goes through :func:`safe_join` before it touches the filesystem, and any id or slug that becomes
a path segment goes through :func:`safe_name`. Both refuse with :class:`PathRefused` (a
``ValueError``), never a framework exception, so a server maps it to a ``400`` at its edge.

Design and the reasoning behind each choice: ``docs/paved-roads.md``. Stdlib only.

What these helpers don't cover: the check-then-use race. A path is checked when it's resolved;
a symlink swapped in afterwards by someone who can write under the root is not caught. Callers
writing into a directory others can write to need ``O_NOFOLLOW`` / ``openat``.

An archive is unpacked through :func:`extract_tar`, which lets nothing it writes land outside the
destination and leaves the destination as it was when the archive is refused.

Two more helpers are about durability, not confinement. :func:`fsync_dir` fsyncs a directory, and is a
no-op only where the platform cannot fsync one. :func:`write_atomic` writes bytes or text to a temporary
file in the same directory, fsyncs it, and ``os.replace``s it into place, so a crash leaves the previous
file or the new one.
"""

from __future__ import annotations

import contextlib
import errno
import os
import posixpath
import re
import secrets
import shutil
import stat
import tarfile
import tempfile
import time
import zlib
from collections.abc import Callable, Collection
from pathlib import Path, PurePosixPath, PureWindowsPath

__all__ = [
    "SAFE_NAME",
    "PathRefused",
    "count_files",
    "extract_tar",
    "fsync_dir",
    "is_safe_name",
    "is_within",
    "process_umask",
    "safe_basename",
    "safe_join",
    "safe_name",
    "slug_id",
    "write_atomic",
]

#: A single path segment: starts alphanumeric (so never ``.`` or ``..``), then letters, digits,
#: ``.``, ``_`` or ``-``. Used with ``fullmatch``, so a trailing newline can't slip through.
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# Upload filenames: Unicode letters and digits (people upload "фото.jpg"), plus spaces and
# ``._()+,=@~-``; never a separator, a control character or a leading dot.
_BASENAME = re.compile(r"[^\W_][\w .()+,=@~-]*")


class PathRefused(ValueError):
    """A path or name from outside was refused. The message names the *label*, not the value."""


def _refuse(label: str, why: str) -> PathRefused:
    return PathRefused(f"{label}: {why}")


def _resolve(path: Path) -> Path:
    """*path* with every symlink followed, or ``OSError`` when that cannot be finished.

    ``Path.resolve(strict=False)`` stops at a symlink loop and returns the rest of the path as written, so
    ``loop/../link`` came back as an unfollowed ``link`` that could point anywhere. A resolved path resolves to
    itself; one that does not is refused. From Python 3.13 a loop resolves to itself (``loop``, ``loop/x``) or is
    stepped back out of (``loop/../link``), so the OS is asked about both paths, and ``ELOOP`` is refused. Before
    3.13 a loop is a ``RuntimeError``, raised here as the ``OSError`` it stands for.
    """
    looped = OSError(errno.ELOOP, f"{path.name!r} does not resolve to a fixed path (a symlink loop?)")
    try:
        resolved = path.resolve(strict=False)
        fixed = resolved.resolve(strict=False) == resolved
    except RuntimeError as exc:
        raise looped from exc
    if not fixed:
        raise looped
    for spelling in (path, resolved):
        try:
            os.stat(spelling)
        except OSError as exc:  # any other failure (it need not exist yet) is the caller's to meet
            if exc.errno == errno.ELOOP:
                raise looped from exc
    return resolved


def safe_join(
    root: str | os.PathLike[str],
    user_path: str | os.PathLike[str],
    *,
    allow_root: bool = False,
    allow_absolute: bool = False,
    label: str = "path",
) -> Path:
    """*user_path* under *root*, resolved, or :class:`PathRefused`.

    The **resolved** path (symlinks followed) must be under the resolved *root*, and that
    resolved path is what's returned, so what was checked is what gets used.

    * The root itself is refused unless ``allow_root=True``.
    * An absolute *user_path* is refused unless ``allow_absolute=True``, and then it must still
      resolve under *root*.
    * Empty input, a NUL byte, or a backslash (a Windows separator) is refused.
    * ``~`` is not expanded.
    * A path that can't be resolved (a symlink loop, an OS error) is refused.
    """
    raw = os.fspath(user_path)
    if not isinstance(raw, str):
        raise _refuse(label, "must be text")
    if not raw:
        raise _refuse(label, "is empty")
    if "\x00" in raw:
        raise _refuse(label, "contains a NUL byte")
    if "\\" in raw:
        raise _refuse(label, "contains a backslash")
    candidate = PurePosixPath(raw)
    if candidate.is_absolute() and not allow_absolute:
        raise _refuse(label, "must be relative")
    try:
        base = _resolve(Path(root))
        resolved = _resolve(base / candidate)
    except (OSError, RuntimeError, ValueError) as exc:
        raise _refuse(label, "could not be resolved") from exc
    if resolved == base:
        if allow_root:
            return resolved
        raise _refuse(label, "is the root itself")
    if not resolved.is_relative_to(base):
        raise _refuse(label, "is outside its root")
    return resolved


def is_within(root: str | os.PathLike[str], path: str | os.PathLike[str]) -> bool:
    """Whether *path* resolves to *root* or somewhere under it. Never raises."""
    try:
        base = _resolve(Path(root))
        p = _resolve(Path(path))
    except (OSError, RuntimeError, ValueError):
        return False
    return p == base or p.is_relative_to(base)


def safe_name(
    value: str,
    *,
    pattern: re.Pattern[str] = SAFE_NAME,
    max_len: int = 128,
    label: str = "name",
    error: Callable[[str], Exception] = PathRefused,
) -> str:
    """*value* if it is one safe path segment (an id, a slug), else :class:`PathRefused`.

    The default pattern must start alphanumeric, so ``.``, ``..`` and hidden names never match.
    It uses ``fullmatch``: ``re.match`` with ``$`` accepts a trailing newline. A custom *pattern*
    is applied the same way, and ``.`` / ``..`` are refused whatever it allows.

    *error* makes the exception from the refusal's message, for a stage whose callers catch its own:
    ``safe_name(job_id, label="job id", error=AtlasError)``.
    """
    if not isinstance(value, str) or not value:
        why = "is empty"
    elif len(value) > max_len:
        why = f"is longer than {max_len} characters"
    elif value in {".", ".."} or not pattern.fullmatch(value):
        why = "is not a safe name"
    else:
        return value
    refusal = _refuse(label, why)
    raise refusal if error is PathRefused else error(str(refusal))


def is_safe_name(value: str, *, pattern: re.Pattern[str] = SAFE_NAME, max_len: int = 128) -> bool:
    """Whether *value* is one safe path segment (see :func:`safe_name`). Never raises."""
    try:
        safe_name(value, pattern=pattern, max_len=max_len)
    except PathRefused:
        return False
    return True


def _slugify(text: str) -> str:
    s = text.strip().lower()
    out = "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in s).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return out


def slug_id(value: str, *, fallback_prefix: str = "imported", max_len: int = 64) -> str:
    """A safe ASCII lowercase slug (matching :data:`SAFE_NAME`) derived from free text.

    Non-ASCII-alphanumeric runs collapse to a single ``-`` and leading/trailing dashes are stripped. When *value*
    yields nothing, falls back to ``f"{fallback_prefix}-{int(time.time())}-{secrets.token_hex(4)}"``,
    slugified and capped to *max_len*. The prefix is cut first, then the timestamp, so the random token that keeps
    two ids apart goes last.
    """
    out = _slugify(value or "")[:max_len].strip("-")
    if out:
        return out
    suffix = f"{int(time.time())}-{secrets.token_hex(4)}"
    prefix = _slugify(fallback_prefix or "")[: max(0, max_len - len(suffix) - 1)].strip("-")
    return f"{prefix}-{suffix}" if prefix else suffix[-max_len:].strip("-")


def safe_basename(filename: str, *, max_len: int = 255, label: str = "filename") -> str:
    """The last component of a client-supplied filename, if it's safe to use as one segment.

    Both ``/`` and ``\\`` count as separators (browsers send either), so ``..\\..\\x.png`` gives
    ``x.png``. The result must start with a letter or digit (Unicode included) and contain no
    control characters; letters, digits, ``_``, spaces and ``.()+,=@~-`` are allowed, and it is at
    most *max_len* bytes in UTF-8 (the filesystem's limit). Otherwise :class:`PathRefused`.
    """
    if not isinstance(filename, str):
        raise _refuse(label, "must be text")
    name = PureWindowsPath(PurePosixPath(filename.strip()).name).name.strip()
    if not name:
        raise _refuse(label, "has no name")
    if len(name.encode("utf-8")) > max_len:  # filesystems cap a name in bytes (NAME_MAX), not characters
        raise _refuse(label, f"is longer than {max_len} bytes")
    if not _BASENAME.fullmatch(name):
        raise _refuse(label, "is not a safe filename")
    return name


def _member_filter(drop_escaping_links: bool):
    def keep(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
        if (member.issym() or member.islnk()) and member.name.endswith("/"):
            # A link named "a/" is created at "a", but some CPython releases (3.13.5, Debian trixie's) judge its
            # target from inside "a/": "a/" -> ".." passed the data filter and linked out of dest.
            member = member.replace(name=member.name.rstrip("/"), deep=False)
        try:
            if (member.issym() or member.islnk()) and os.path.normpath(member.name) == ".":
                # A link in place of the root itself: 3.12.13 and 3.13.5 let "." -> "." through, 3.14 refuses it.
                raise tarfile.OutsideDestinationError(member, path)
            return tarfile.data_filter(member, path)
        except tarfile.FilterError:
            if drop_escaping_links and (member.issym() or member.islnk()):
                return None
            raise

    return keep


# What a malformed archive raises besides TarError: a NUL in a pax name (ValueError), a compressed stream that is cut
# short or corrupt.
_MALFORMED: tuple[type[Exception], ...] = (ValueError, EOFError, zlib.error)
with contextlib.suppress(ImportError):  # a CPython built without liblzma
    from lzma import LZMAError

    _MALFORMED += (LZMAError,)
# An OSError that only the archive's own members can cause in a fresh, empty tree. gzip and bz2 give theirs no errno.
_MEMBER_ERRNOS = frozenset({None, errno.EEXIST, errno.ENOTDIR, errno.EISDIR, errno.ENAMETOOLONG, errno.ELOOP})


def extract_tar(tar: tarfile.TarFile, dest: str | os.PathLike[str], *, drop_escaping_links: bool = False) -> list[str]:
    """Unpack every member of *tar* under *dest*: no ``..`` out of it, no link that leads out of it, no device
    file; an absolute member name is kept under *dest*. Returns the links that were left out.

    A refused archive raises ``tarfile.TarError`` and leaves *dest* as it was: members are unpacked into a
    temporary directory beside *dest* and moved in only after every check passes. With ``drop_escaping_links`` a
    link that leads out is left out instead of refusing the archive; every other refusal still raises.

    tarfile's ``data`` filter does most of this, but is only as good as the interpreter's: CPython 3.13.5 let a
    hard link to an escaping symlink through as a copy of that symlink, and a malformed link raises ``KeyError``
    or ``RecursionError``. So every link is checked again after unpacking, and those two become ``ExtractError``, as do
    a corrupt stream, a name the filesystem can't hold and members that clash with each other.

    A member that can't replace what *dest* already holds (a directory onto a non-empty one, or onto a file) raises
    ``OSError`` before anything is moved in: trees are not merged.

    Not covered: the unpacked size. Cap it from the members' declared sizes first when the archive is a client's.
    """
    dest = Path(dest)
    parent = dest.parent  # the same filesystem as dest, so moving the checked tree in is a rename
    parent.mkdir(parents=True, exist_ok=True)
    dropped: list[str] = []
    member_filter = _member_filter(drop_escaping_links)

    def keep(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
        kept = member_filter(member, path)
        if kept is None:
            dropped.append(member.name)
        return kept

    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        stage = Path(tmp) / f"stage-{secrets.token_hex(16)}"
        try:
            tar.extractall(stage, filter=keep)
        except KeyError as exc:
            raise tarfile.ExtractError(f"a link to a member the archive doesn't hold: {exc}") from exc
        except RecursionError as exc:
            raise tarfile.ExtractError("a link that leads back to itself") from exc
        except _MALFORMED as exc:
            raise tarfile.ExtractError(f"the archive is malformed: {exc}") from exc
        except OSError as exc:  # a full disk or a denied write is not the archive's doing, so it stays an OSError
            if exc.errno not in _MEMBER_ERRNOS:
                raise
            raise tarfile.ExtractError(f"a member that can't be unpacked: {exc.strerror or exc}") from exc
        escaped = _remove_escaping_links(stage)
        if escaped and not drop_escaping_links:
            raise tarfile.ExtractError(f"links that lead out of the tree: {', '.join(escaped[:5])}")
        _commit_extracted(stage, dest)
    return [*dropped, *escaped]


def _commit_extracted(stage: Path, dest: Path) -> None:
    """Move a checked tree into *dest*. A missing *dest* is that tree renamed; an existing one keeps its inode."""
    if not stage.is_dir():  # an archive with no members
        dest.mkdir(parents=True, exist_ok=True)
    elif not dest.exists():
        _move(stage, dest)
    else:
        children = list(stage.iterdir())
        for child in children:  # all of them before the first move, so a clash leaves dest as it was
            _refuse_clash(child, dest / child.name)
        for child in children:
            _move(child, dest / child.name)


def _refuse_clash(src: Path, dst: Path) -> None:
    """Raise the ``OSError`` that renaming *src* onto *dst* would, without moving anything."""
    if not os.path.lexists(dst):
        return
    src_dir = src.is_dir() and not src.is_symlink()
    dst_dir = dst.is_dir() and not dst.is_symlink()
    if src_dir and not dst_dir:
        code = errno.ENOTDIR
    elif dst_dir and not src_dir:
        code = errno.EISDIR
    elif src_dir and any(dst.iterdir()):
        code = errno.ENOTEMPTY
    else:
        return
    raise OSError(code, os.strerror(code), str(dst))


def _move(src: Path, dst: Path) -> None:
    """Rename *src* to *dst*; across filesystems (*dest* is a mount point) copy it, links kept as links."""
    try:
        src.rename(dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy_onto(src, dst)


def _same_dirent(src: Path, dst: Path) -> bool:
    """True when *src* and *dst* name the same directory entry. Links are compared as links."""
    try:
        left, right = os.lstat(src), os.lstat(dst)
    except OSError:
        return False
    return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


def _discard(path: Path) -> None:
    """Remove *path* if it is still there. A directory is removed with its contents."""
    if not os.path.lexists(path):
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _copy_onto(src: Path, dst: Path) -> None:
    """Copy *src* onto *dst* with ``rename`` semantics, then remove *src*. Links stay links.

    ``shutil.move`` would put *src* inside *dst* when *dst* is an existing directory, so the same
    extract would land at a different path depending on whether the two sides share a filesystem.

    The copy is written beside *dst* and then swapped into place, so a failed copy leaves *dst*
    as it was.
    """
    if os.path.lexists(src) and os.path.lexists(dst) and _same_dirent(src, dst):
        return  # rename onto itself, or onto another hard link of the same inode, is a no-op
    src_dir = src.is_dir() and not src.is_symlink()
    if src_dir:
        src_res = Path(os.path.realpath(src))
        dst_res = Path(os.path.realpath(dst))
        if dst_res == src_res or dst_res.is_relative_to(src_res):
            raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), str(dst))
    dst_exists = os.path.lexists(dst)
    dst_dir = dst_exists and dst.is_dir() and not dst.is_symlink()
    if dst_exists:
        if src_dir and dst_dir:
            if any(dst.iterdir()):
                raise OSError(errno.ENOTEMPTY, os.strerror(errno.ENOTEMPTY), str(dst))
        elif src_dir or dst_dir:
            raise OSError(errno.EISDIR, os.strerror(errno.EISDIR), str(dst))
    tmp = dst.parent / f".{dst.name}.{secrets.token_hex(8)}.copy"
    try:
        if src.is_symlink() or not src.is_dir():
            shutil.copy2(src, tmp, follow_symlinks=False)
        else:
            shutil.copytree(src, tmp, symlinks=True)
        if dst_dir:
            held = dst.parent / f".{dst.name}.{secrets.token_hex(8)}.held"
            dst.rename(held)
            try:
                os.replace(tmp, dst)
            except OSError:
                held.rename(dst)
                raise
            held.rmdir()
        else:
            os.replace(tmp, dst)
    except BaseException:
        _discard(tmp)
        raise
    if src.is_symlink() or not src.is_dir():
        src.unlink()
    else:
        shutil.rmtree(src)


def _stored_target_leaves_tree(tree: Path, link: Path) -> bool:
    """True when *link*'s stored target leaves the tree once this directory is renamed.

    ``realpath`` follows the link where it sits now. ``../<this directory's name>/x`` resolves
    back inside the staging tree, then points outside after the rename onto the destination.
    The stored target is what remains, so it is judged on its own, not through that name.
    """
    target = os.readlink(link)
    if os.name == "nt":  # the host will treat ``\`` as a separator; POSIX stores it literally
        target = target.replace("\\", "/")
        if len(target) >= 2 and target[1] == ":":
            return True
    if posixpath.isabs(target):
        return True
    # Walk component by component. ``posixpath.normpath`` cancels ``sub/..`` as text, but the OS
    # follows ``sub`` first: if it is a symlink, ``..`` leaves the directory ``sub`` points at, which
    # after the rename can be outside the destination.
    rel_parent = link.relative_to(tree).parent
    walked: list[str] = [] if rel_parent == Path(".") else list(rel_parent.parts)
    for part in target.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            here = tree
            for name in walked:
                here = here / name
                if here.is_symlink():
                    return True
            if not walked:
                return True
            walked.pop()
            continue
        walked.append(part)
    resolved = "/".join(walked) if walked else "."
    return resolved == ".." or resolved.startswith("../") or posixpath.isabs(resolved)


def _remove_escaping_links(tree: Path) -> list[str]:
    """Remove every symlink under *tree* that leads out of it; their paths, relative to *tree*. A directory
    that can't be listed raises ``ExtractError`` rather than being passed over."""
    root = Path(os.path.realpath(tree))
    out: list[str] = []

    def unreadable(exc: OSError) -> None:
        if tree.is_dir():  # no members, no tree: nothing to check
            raise tarfile.ExtractError(f"can't check {exc.filename} for links out of the tree") from exc

    def is_escaping(p: Path) -> bool:
        # realpath, not resolve(): before 3.13 resolve() raises on a looping link. The stored target is
        # checked as well: following it can walk back into this directory through its own name.
        return p.is_symlink() and (
            _stored_target_leaves_tree(tree, p) or not Path(os.path.realpath(p)).is_relative_to(root)
        )

    for dirpath, dirnames, filenames in os.walk(tree, onerror=unreadable):
        kept_dirs: list[str] = []
        for name in dirnames:
            p = Path(dirpath) / name  # nosemgrep: inter-path-join os.walk's names; this checks for links out
            if is_escaping(p):
                p.unlink()
                out.append(str(p.relative_to(tree)))
            else:
                kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in filenames:
            p = Path(dirpath) / name  # nosemgrep: inter-path-join os.walk's names; this checks for links out
            if is_escaping(p):
                p.unlink()
                out.append(str(p.relative_to(tree)))
    return out


# A directory fsync the platform or filesystem does not support. Anything else (EIO, EACCES, ENOENT) is a real
# failure: the rename may not be durable, and swallowing it would report success.
_DIR_FSYNC_UNSUPPORTED = frozenset(
    err
    for err in (
        errno.EINVAL,
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOSYS", None),
    )
    if err is not None
)


def fsync_dir(directory: Path | str) -> None:
    """Make a rename in *directory* durable, when the platform can.

    Opens *directory* read-only and fsyncs it. When the platform or the filesystem cannot fsync a
    directory (``EINVAL``, ``ENOTSUP``, ``EOPNOTSUPP``, ``ENOSYS``), this is a silent no-op: the
    rename has already happened, and raising would not undo it. Any other ``OSError`` (``EIO``,
    ``EACCES``, a missing directory) is raised, so a durability failure is not reported as success.
    Windows cannot open a directory at all (``EACCES``), so there it is always a no-op.
    """
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(directory, flags)
    except OSError as exc:
        if exc.errno in _DIR_FSYNC_UNSUPPORTED:
            return
        raise
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _DIR_FSYNC_UNSUPPORTED:
            raise
    finally:
        os.close(fd)


def process_umask() -> int:
    """The process umask, read without changing it: ``os.umask`` can only read by setting, and another thread may be
    creating a file at that moment.

    For a file made with ``mkstemp`` (``0o600``) that other users should read: ``chmod(0o666 & ~process_umask())``.
    :func:`write_atomic` does it with *honour_umask*.
    """
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("Umask:"):
                return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):
        pass  # no /proc: see what a create is left with
    with tempfile.TemporaryDirectory(prefix="argus-umask-") as folder:
        fd = os.open(Path(folder) / "probe", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o777)
        try:
            return 0o777 & ~stat.S_IMODE(os.fstat(fd).st_mode)
        finally:
            os.close(fd)


def write_atomic(
    path: Path | str,
    data: bytes | str,
    *,
    encoding: str = "utf-8",
    mode: int | None = None,
    preserve_mode: bool = False,
    honour_umask: bool = False,
    dir_fsync: bool = True,
    tmp_prefix: str | None = None,
) -> Path:
    """Replace *path* with *data* so a crash never leaves a half-written file.

    The bytes go to a temporary file in the same directory (created ``0o600``), are flushed and
    fsynced, then moved into place with ``os.replace``. *path* keeps its previous bytes until that
    replace. On any failure before the replace, the temporary file is removed and *path* is left
    as it was.

    When *mode* is given it is applied to the temporary file before the replace. Otherwise
    ``preserve_mode=True`` copies the permission bits of an existing *path*, and ``honour_umask=True``
    gives the file what a plain ``open()`` would (``0o666`` less the umask), for a file other users
    read. With both, the umask is for a new *path* only; *mode* with ``honour_umask`` is a
    :class:`ValueError`. With none of them, the temporary file's ``0o600`` stands. ``dir_fsync`` (the default) then fsyncs the directory so the
    rename itself is durable.

    The temporary file is named ``.<name>.<random>.tmp``. *tmp_prefix* replaces ``.<name>.``, for a caller that finds
    what a crash left by its own pattern (``f"{record_id}."`` gives ``<record_id>.<random>.tmp``). It is one name, so
    a path separator or NUL in it raises :class:`ValueError` before anything is created.

    A ``str`` is encoded with *encoding*; ``bytes`` are written unchanged. Returns *path* as a
    :class:`~pathlib.Path`.
    """
    if isinstance(data, str):
        payload = data.encode(encoding)
    elif isinstance(data, bytes):
        payload = data
    else:
        raise TypeError("data must be bytes or str")
    if honour_umask and mode is not None:
        raise ValueError("pass mode or honour_umask, not both")
    target = Path(path)
    if tmp_prefix is None:
        tmp_prefix = f".{target.name}."
    elif any(sep and sep in tmp_prefix for sep in ("/", "\\", os.altsep, "\0")):
        raise ValueError("tmp_prefix must be part of one file name")
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=tmp_prefix, suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        try:
            fh = os.fdopen(fd, "wb")
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        with fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        elif preserve_mode and target.exists():
            os.chmod(tmp, stat.S_IMODE(target.stat().st_mode))
        elif honour_umask:
            os.chmod(tmp, 0o666 & ~process_umask())
        os.replace(tmp, target)
        if dir_fsync:
            fsync_dir(target.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def count_files(directory: str | os.PathLike[str], suffixes: Collection[str], *, cap: int | None = None) -> int:
    """How many files under *directory*, at any depth, have one of *suffixes* (``{".png", ".jpg"}``, any case).

    Symlinks below *directory* are neither counted nor followed, so the count never leaves the tree. It stops at *cap*.
    A folder that can't be read, or goes away meanwhile, counts as empty: this is a figure for a listing, not a check.
    """
    wanted = {s.lower() for s in suffixes}
    found = 0
    folders = [os.fspath(directory)]
    while folders:
        try:
            with os.scandir(folders.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        folders.append(entry.path)
                    elif os.path.splitext(entry.name)[1].lower() in wanted and entry.is_file(follow_symlinks=False):
                        if cap is not None and found >= cap:
                            return found
                        found += 1
        except OSError:
            continue
    return found
