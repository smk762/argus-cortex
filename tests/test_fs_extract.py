"""argus_cortex.fs.extract_tar: nothing an archive holds lands outside its destination."""

from __future__ import annotations

import errno
import io
import os
import shutil
import tarfile
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from argus_cortex.fs import _move, extract_tar

KINDS = {"dir": tarfile.DIRTYPE, "symlink": tarfile.SYMTYPE, "hardlink": tarfile.LNKTYPE, "fifo": tarfile.FIFOTYPE}


def archive(*members: tuple[str, str, str]) -> tarfile.TarFile:
    """A tar of ``(kind, name, link target)`` members; a ``file`` holds ``x``."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for kind, name, target in members:
            info = tarfile.TarInfo(name)
            if kind == "file":
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
                continue
            info.type, info.linkname, info.mode = KINDS[kind], target, 0o755
            tar.addfile(info)
    buf.seek(0)
    return tarfile.open(fileobj=buf)


@pytest.fixture
def dest(tmp_path: Path) -> Path:
    d = tmp_path / "out"
    d.mkdir()
    (d / "kept.txt").write_text("prior")
    return d


def test_a_plain_tree_is_unpacked_into_a_new_or_an_existing_destination(tmp_path: Path, dest: Path) -> None:
    for target in (tmp_path / "new" / "deep", dest):
        with archive(("file", "a/b.txt", ""), ("symlink", "a/c", "b.txt"), ("file", "/srv/abs.txt", "")) as tar:
            assert extract_tar(tar, target) == []
        assert (target / "a" / "c").is_symlink() and (target / "a" / "c").read_bytes() == b"x"
        assert (target / "srv" / "abs.txt").is_file()  # an absolute name stays under the destination
    assert (dest / "kept.txt").read_text() == "prior"
    with archive() as tar:  # no members
        extract_tar(tar, tmp_path / "empty")
    assert list((tmp_path / "empty").iterdir()) == []


REFUSED = [
    ("file", "../evil", ""),
    ("file", "a/../../evil", ""),
    ("symlink", "up", "../../etc/passwd"),
    ("symlink", "abs", "/etc/passwd"),
    ("symlink", "a/", ".."),
    ("symlink", "back", "../stage/x"),
    ("hardlink", "gone", "no-such-member"),
    ("hardlink", ".", "."),
    ("fifo", "pipe", ""),
    ("file", "planted.txt/under", ""),  # a member under another that is a file
    ("file", "n" * 300, ""),
]


@pytest.mark.parametrize("bad", REFUSED)
def test_what_leaves_the_root_is_refused_and_dest_is_unchanged(tmp_path: Path, dest: Path, bad) -> None:
    for target in (dest, tmp_path / "missing"):
        with archive(("file", "planted.txt", ""), bad) as tar, pytest.raises(tarfile.TarError):
            extract_tar(tar, target)
    assert [p.name for p in dest.iterdir()] == ["kept.txt"] and not (tmp_path / "missing").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["out"]  # no evil file, and no temporary tree left behind


def _pax_nul() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo("a")
        info.pax_headers = {"path": "a\0b"}
        tar.addfile(info)
    return buf.getvalue()


def _cut_gzip() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("a")
        info.size = 200_000
        tar.addfile(info, io.BytesIO(os.urandom(info.size)))
    return buf.getvalue()[:100_000]


@pytest.mark.parametrize("raw", [_pax_nul(), _cut_gzip()], ids=["nul in a pax name", "cut gzip"])
def test_a_malformed_archive_is_a_tar_error(dest: Path, raw: bytes) -> None:
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar, pytest.raises(tarfile.TarError):
        extract_tar(tar, dest)
    assert [p.name for p in dest.iterdir()] == ["kept.txt"]


def test_a_full_disk_is_not_blamed_on_the_archive(dest: Path, monkeypatch) -> None:
    def full(self, *args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "makefile", full)
    with archive(("file", "a", "")) as tar, pytest.raises(OSError) as caught:
        extract_tar(tar, dest)
    assert caught.value.errno == errno.ENOSPC


def test_escaping_links_can_be_left_out_but_escaping_files_never(dest: Path) -> None:
    with archive(("file", "ok.txt", ""), ("symlink", "up", "../../etc/passwd")) as tar:
        assert extract_tar(tar, dest, drop_escaping_links=True) == ["up"]
    assert (dest / "ok.txt").is_file() and not os.path.lexists(dest / "up")
    with archive(("file", "../evil", "")) as tar, pytest.raises(tarfile.TarError):
        extract_tar(tar, dest, drop_escaping_links=True)


def test_a_link_out_and_back_through_the_staging_name_is_refused(dest: Path, monkeypatch) -> None:
    """``../<staging name>/x`` resolves inside the staging tree, then leads out of dest after the rename.

    Hiding the staging directory's name is not the check: the filter is told to allow the member, and the
    name is fixed, so only the stored target can refuse it.
    """
    monkeypatch.setattr(tarfile, "data_filter", lambda member, path: member)
    monkeypatch.setattr("argus_cortex.fs.secrets.token_hex", lambda n: "ab" * n)
    stage = "stage-" + "ab" * 16
    members = [("file", "x", ""), ("symlink", "back", f"../{stage}/x")]
    with archive(*members) as tar, pytest.raises(tarfile.ExtractError, match="back"):
        extract_tar(tar, dest)
    assert [p.name for p in dest.iterdir()] == ["kept.txt"]
    with archive(*members) as tar:
        assert extract_tar(tar, dest, drop_escaping_links=True) == ["back"]
    assert (dest / "x").read_bytes() == b"x" and not os.path.lexists(dest / "back")


def test_a_dotdot_after_an_in_tree_symlink_is_refused(dest: Path, monkeypatch) -> None:
    """``sub -> .`` then ``sub/../<stage>/x``: normpath cancels ``sub/..``, the OS follows ``sub`` first.

    After the staging directory is renamed onto dest, that stored target leads out of dest.
    """
    monkeypatch.setattr(tarfile, "data_filter", lambda member, path: member)
    monkeypatch.setattr("argus_cortex.fs.secrets.token_hex", lambda n: "ab" * n)
    stage = "stage-" + "ab" * 16
    members = [
        ("file", "x", ""),
        ("symlink", "sub", "."),
        ("symlink", "link", f"sub/../{stage}/x"),
    ]
    with archive(*members) as tar, pytest.raises(tarfile.ExtractError, match="link"):
        extract_tar(tar, dest)
    assert [p.name for p in dest.iterdir()] == ["kept.txt"]
    with archive(*members) as tar:
        dropped = extract_tar(tar, dest, drop_escaping_links=True)
    assert "link" in dropped
    assert (dest / "x").read_bytes() == b"x" and not os.path.lexists(dest / "link")


def test_a_link_that_walks_up_and_stays_in_the_tree_is_kept(dest: Path) -> None:
    with archive(("file", "a/b.txt", ""), ("symlink", "a/c", "../a/b.txt")) as tar:
        assert extract_tar(tar, dest) == []
    assert (dest / "a" / "c").is_symlink() and (dest / "a" / "c").read_bytes() == b"x"


def test_a_link_the_data_filter_lets_through_is_still_refused(dest: Path, monkeypatch) -> None:
    """CPython 3.13.5's filter passed a hard link to an escaping symlink: the links are checked again."""
    monkeypatch.setattr(tarfile, "data_filter", lambda member, path: member)
    members = [("file", "planted.txt", ""), ("symlink", "up", "../../etc/passwd")]
    with archive(*members) as tar, pytest.raises(tarfile.ExtractError, match="up"):
        extract_tar(tar, dest)
    assert [p.name for p in dest.iterdir()] == ["kept.txt"]
    with archive(*members) as tar:
        assert extract_tar(tar, dest, drop_escaping_links=True) == ["up"]
    assert not os.path.lexists(dest / "up")


def test_an_escaping_directory_symlink_is_dropped_without_breaking_os_walk(
    tmp_path: Path, dest: Path, monkeypatch
) -> None:
    """An escaping symlink to an existing directory appears in os.walk's dirnames; unlinking it must prune it."""
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr(tarfile, "data_filter", lambda member, path: member)
    members = [("file", "ok.txt", ""), ("symlink", "escape_dir", str(outside))]
    with archive(*members) as tar, pytest.raises(tarfile.ExtractError, match="links that lead out of the tree"):
        extract_tar(tar, dest)
    assert [p.name for p in dest.iterdir()] == ["kept.txt"]
    with archive(*members) as tar:
        assert extract_tar(tar, dest, drop_escaping_links=True) == ["escape_dir"]
    assert (dest / "ok.txt").is_file() and not os.path.lexists(dest / "escape_dir")


def _cross_device(monkeypatch) -> None:
    """Make every rename out of the staging tree fail with ``EXDEV``, including ``os.rename``."""
    real_path = Path.rename
    real_os = os.rename

    def from_stage(path: object) -> bool:
        return any(part.startswith("stage-") for part in Path(path).parts)

    def cross_device_path(self: Path, target):
        if from_stage(self):
            raise OSError(errno.EXDEV, "cross-device")
        return real_path(self, target)

    def cross_device_os(src, dst, *args, **kwargs):
        if from_stage(src):
            raise OSError(errno.EXDEV, "cross-device")
        return real_os(src, dst, *args, **kwargs)

    monkeypatch.setattr(Path, "rename", cross_device_path)
    monkeypatch.setattr(os, "rename", cross_device_os)


def test_a_destination_on_another_filesystem_is_copied_into(dest: Path, monkeypatch) -> None:
    _cross_device(monkeypatch)
    with archive(("file", "sub/a.txt", ""), ("symlink", "sub/l", "a.txt")) as tar:
        extract_tar(tar, dest)
    assert (dest / "sub" / "a.txt").read_bytes() == b"x" and (dest / "sub" / "l").is_symlink()


def test_a_cross_filesystem_move_lands_on_an_existing_empty_directory(dest: Path, monkeypatch) -> None:
    """``rename`` replaces an empty directory; the ``EXDEV`` fallback must not nest ``src`` inside it."""
    _cross_device(monkeypatch)
    (dest / "sub").mkdir()
    with archive(("file", "sub/a.txt", ""), ("symlink", "sub/l", "a.txt")) as tar:
        extract_tar(tar, dest)
    assert (dest / "sub" / "a.txt").read_bytes() == b"x" and (dest / "sub" / "l").is_symlink()
    assert not (dest / "sub" / "sub").exists()


def test_a_cross_filesystem_move_refuses_a_nonempty_destination_directory(dest: Path, monkeypatch) -> None:
    """``rename`` raises when the destination directory is not empty; the fallback must do the same."""
    _cross_device(monkeypatch)
    (dest / "sub").mkdir()
    (dest / "sub" / "kept.txt").write_text("prior")
    with archive(("file", "sub/a.txt", "")) as tar, pytest.raises(OSError) as caught:
        extract_tar(tar, dest)
    assert caught.value.errno == errno.ENOTEMPTY
    assert (dest / "sub" / "kept.txt").read_text() == "prior"
    assert not (dest / "sub" / "a.txt").exists()
    assert not (dest / "sub" / "sub").exists()


@pytest.mark.parametrize(("kind", "code"), [("file", errno.ENOTDIR), ("dir", errno.ENOTEMPTY)])
def test_a_clash_with_what_dest_holds_moves_nothing_in(dest: Path, kind: str, code: int) -> None:
    clash = dest / "m"
    if kind == "dir":
        clash.mkdir()
        (clash / "old").write_text("prior")
    else:
        clash.write_text("prior")
    before = sorted(p.relative_to(dest) for p in dest.rglob("*"))
    with archive(("file", "a", ""), ("file", "m/n", ""), ("file", "z", "")) as tar, pytest.raises(OSError) as caught:
        extract_tar(tar, dest)
    assert caught.value.errno == code
    assert sorted(p.relative_to(dest) for p in dest.rglob("*")) == before


def _exdev_rename(monkeypatch) -> None:
    """Make ``Path.rename`` fail with ``EXDEV``, so ``_move`` takes the copy fallback."""

    def cross_device(self: Path, target):
        raise OSError(errno.EXDEV, "cross-device")

    monkeypatch.setattr(Path, "rename", cross_device)


def test_a_cross_filesystem_move_onto_itself_keeps_the_source(tmp_path: Path, monkeypatch) -> None:
    """``rename`` onto the same path is a no-op; the fallback must not unlink the only copy."""
    _exdev_rename(monkeypatch)
    src = tmp_path / "a.txt"
    src.write_text("keep")
    _move(src, src)
    assert src.read_text() == "keep"


def test_a_cross_filesystem_move_into_its_own_subtree_is_refused(tmp_path: Path, monkeypatch) -> None:
    """``rename`` refuses a directory moved into itself; the fallback must not recurse and leave debris."""
    _exdev_rename(monkeypatch)
    src = tmp_path / "a"
    src.mkdir()
    (src / "f.txt").write_text("x")
    with pytest.raises(OSError) as caught:
        _move(src, src / "b")
    assert caught.value.errno == errno.EINVAL
    assert (src / "f.txt").read_text() == "x"
    assert not (src / "b").exists()


def test_a_failed_cross_filesystem_copy_keeps_the_destination(tmp_path: Path, monkeypatch) -> None:
    """``rename`` replaces *dst* atomically; a failed copy must not unlink the previous destination."""
    _exdev_rename(monkeypatch)
    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    src.write_text("new")
    dst.write_text("old")

    def boom(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copy2", boom)
    with pytest.raises(OSError) as caught:
        _move(src, dst)
    assert caught.value.errno == errno.ENOSPC
    assert dst.read_text() == "old"
    assert src.read_text() == "new"


def test_a_failed_cross_filesystem_directory_copy_keeps_the_empty_destination(tmp_path: Path, monkeypatch) -> None:
    """An empty destination directory stays in place when the copy that would replace it fails."""
    _exdev_rename(monkeypatch)
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    (src / "a.txt").write_text("new")
    dst.mkdir()

    def boom(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copytree", boom)
    with pytest.raises(OSError) as caught:
        _move(src, dst)
    assert caught.value.errno == errno.ENOSPC
    assert dst.is_dir() and list(dst.iterdir()) == []
    assert (src / "a.txt").read_text() == "new"


def test_a_cross_filesystem_move_replaces_a_symlink_that_points_at_the_source(tmp_path: Path, monkeypatch) -> None:
    """``rename`` replaces the destination link itself; following it would treat the move as a no-op."""
    _exdev_rename(monkeypatch)
    src = tmp_path / "payload.txt"
    dst = tmp_path / "link"
    src.write_text("payload")
    dst.symlink_to(src)
    _move(src, dst)
    assert dst.is_file() and not dst.is_symlink()
    assert dst.read_text() == "payload"
    assert not os.path.lexists(src)


def test_a_cross_filesystem_move_replaces_the_target_of_a_source_symlink(tmp_path: Path, monkeypatch) -> None:
    """``rename`` moves the source link onto *dst*; following it would leave both paths unchanged."""
    _exdev_rename(monkeypatch)
    src = tmp_path / "link"
    dst = tmp_path / "dst.txt"
    dst.write_text("old")
    src.symlink_to(dst)
    _move(src, dst)
    assert dst.is_symlink()
    assert os.readlink(dst) == str(dst)
    assert not os.path.lexists(src)


NAMES = st.lists(st.sampled_from(["a", "b", ".", "..", "", "c.txt"]), min_size=1, max_size=4).map("/".join)
MEMBERS = st.lists(
    st.tuples(st.sampled_from(["file", "dir", "symlink", "hardlink"]), NAMES.filter(bool), NAMES.filter(bool)),
    max_size=6,
)


@settings(deadline=None)
@given(MEMBERS, st.booleans())
def test_hostile_archives_write_nothing_outside(members, drop: bool) -> None:
    with tempfile.TemporaryDirectory() as outer:
        root = Path(outer)
        sentinel = root / "sentinel"
        sentinel.mkdir()
        (sentinel / "keep").write_text("stay", encoding="utf-8")
        sandbox = root / "sandbox"
        sandbox.mkdir()
        dest = sandbox / "dest"
        with archive(*members) as tar:
            try:
                extract_tar(tar, dest, drop_escaping_links=drop)
            except (tarfile.TarError, OSError):
                assert not dest.exists()  # refused: nothing of it is left
        # The sandbox's parent, and a sentinel beside it, catch a write that never entered dest.
        assert {p.name for p in root.iterdir()} == {"sentinel", "sandbox"}
        assert [p.name for p in sandbox.iterdir()] in ([], ["dest"])
        assert (sentinel / "keep").read_text(encoding="utf-8") == "stay"
        assert [p.name for p in sentinel.iterdir()] == ["keep"]
        for dirpath, dirnames, filenames in os.walk(dest):
            for name in dirnames + filenames:
                real = Path(os.path.realpath(Path(dirpath) / name))
                assert real.is_relative_to(dest.resolve()), f"{name} leads out of the tree"
