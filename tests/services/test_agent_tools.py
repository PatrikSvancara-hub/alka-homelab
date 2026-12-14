"""F4 regression tests — workspace containment in src.services.agent_tools.

The workspace boundary must decide BEFORE any I/O: no content read/write,
no cache access, no mkdir, no backup may happen for a path that resolves
outside the working directory. Rejection is an unsuccessful ToolResult,
never an escaped ValueError.

Run on POSIX (Linux/macOS) for the full signal — the symlink test skips
only where the OS refuses to create symlinks (Windows without dev mode).
"""

from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.services import agent_tools
from src.services.agent_tools import (
    ToolCall,
    _exec_file_read,
    _exec_file_write,
    _file_cache,
    _file_cache_clear_all,
)


@pytest.fixture(autouse=True)
def _clean_file_cache():
    """Process-lifetime cache must not leak between tests."""
    _file_cache_clear_all()
    yield
    _file_cache_clear_all()


def _cache_keys() -> list[str]:
    return list(_file_cache)


def _mk_workspace(tmp_path: Path) -> Path:
    wd = tmp_path / "wd"
    wd.mkdir()
    return wd


def _mk_sibling_evil(tmp_path: Path) -> Path:
    """Directory whose path is a strict string-prefix extension of the wd.

    ``str(resolved).startswith(str(wd))`` accepts it; containment must not.
    """
    evil = tmp_path / "wd-evil"
    evil.mkdir()
    return evil


async def test_file_write_rejects_sibling_prefix_escape_without_side_effects(
    tmp_path: Path,
) -> None:
    wd = _mk_workspace(tmp_path)
    evil = _mk_sibling_evil(tmp_path)
    victim = evil / "leak.txt"

    res = await _exec_file_write(ToolCall("file_write", {"path": str(victim), "content": "x"}), wd)

    assert not res.success
    assert "outside working directory" in (res.error or "")
    assert not victim.exists()
    assert not (evil / "leak.txt.bak").exists()
    assert list(evil.iterdir()) == []
    assert _cache_keys() == []


async def test_file_read_rejects_sibling_prefix_escape_without_caching(
    tmp_path: Path,
) -> None:
    wd = _mk_workspace(tmp_path)
    evil = _mk_sibling_evil(tmp_path)
    victim = evil / "victim.txt"
    victim.write_text("TOPSECRET", encoding="utf-8")

    res = await _exec_file_read(ToolCall("file_read", {"path": str(victim)}), wd)

    assert not res.success
    assert "outside working directory" in (res.error or "")
    assert "TOPSECRET" not in res.output + (res.error or "")
    assert _cache_keys() == []


async def test_absolute_path_outside_workspace_is_rejected(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("data", encoding="utf-8")

    res_read = await _exec_file_read(ToolCall("file_read", {"path": str(outside)}), wd)
    assert not res_read.success
    assert "outside working directory" in (res_read.error or "")

    elsewhere = tmp_path / "elsewhere" / "file.txt"
    res_write = await _exec_file_write(
        ToolCall("file_write", {"path": str(elsewhere), "content": "x"}), wd
    )
    assert not res_write.success
    assert "outside working directory" in (res_write.error or "")
    assert not elsewhere.parent.exists()
    assert _cache_keys() == []


async def test_symlink_to_outside_workspace_is_rejected(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    real = tmp_path / "real.txt"
    real.write_text("OUTSIDE", encoding="utf-8")
    link = wd / "link.txt"
    try:
        link.symlink_to(real)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")

    res = await _exec_file_read(ToolCall("file_read", {"path": "link.txt"}), wd)
    assert not res.success
    assert "outside working directory" in (res.error or "")
    assert "OUTSIDE" not in res.output + (res.error or "")

    res_w = await _exec_file_write(ToolCall("file_write", {"path": "link.txt", "content": "x"}), wd)
    assert not res_w.success
    assert "outside working directory" in (res_w.error or "")
    assert real.read_text(encoding="utf-8") == "OUTSIDE"
    assert _cache_keys() == []


async def test_absolute_path_inside_workspace_is_allowed(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    target = wd / "sub" / "note.txt"

    res_w = await _exec_file_write(
        ToolCall("file_write", {"path": str(target), "content": "hello"}), wd
    )
    assert res_w.success, res_w.error
    assert target.read_text(encoding="utf-8") == "hello"

    res_r = await _exec_file_read(ToolCall("file_read", {"path": str(target)}), wd)
    assert res_r.success, res_r.error
    assert "hello" in res_r.output


async def test_relative_write_read_roundtrip(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)

    res_w = await _exec_file_write(
        ToolCall("file_write", {"path": "a/b.txt", "content": "roundtrip"}), wd
    )
    assert res_w.success, res_w.error
    assert f"Written {len('roundtrip')} bytes to" in res_w.output
    assert str(Path("a") / "b.txt") in res_w.output

    res_r = await _exec_file_read(ToolCall("file_read", {"path": "a/b.txt"}), wd)
    assert res_r.success, res_r.error
    assert "roundtrip" in res_r.output
    assert (wd / "a" / "b.txt").read_text(encoding="utf-8") == "roundtrip"


async def test_secret_blocklist_applies_to_read_and_write(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    env_file = wd / ".env"
    env_file.write_text("TOKEN=1", encoding="utf-8")

    res_r = await _exec_file_read(ToolCall("file_read", {"path": ".env"}), wd)
    assert not res_r.success
    assert "Read denied" in (res_r.error or "")
    assert "TOKEN=1" not in res_r.output + (res_r.error or "")

    res_w = await _exec_file_write(ToolCall("file_write", {"path": ".env", "content": "x"}), wd)
    assert not res_w.success
    assert "Write denied" in (res_w.error or "")
    assert env_file.read_text(encoding="utf-8") == "TOKEN=1"

    res_pem = await _exec_file_write(
        ToolCall("file_write", {"path": "keys/id.pem", "content": "x"}), wd
    )
    assert not res_pem.success
    assert "Write denied" in (res_pem.error or "")
    assert not (wd / "keys").exists()
    assert _cache_keys() == []


async def test_successful_write_invalidates_read_cache(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    target = wd / "f.txt"
    target.write_text("v1", encoding="utf-8")

    res_r1 = await _exec_file_read(ToolCall("file_read", {"path": "f.txt"}), wd)
    assert res_r1.success and "v1" in res_r1.output
    assert len(_cache_keys()) == 1

    res_w = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "v2"}), wd)
    assert res_w.success, res_w.error
    assert _cache_keys() == []

    res_r2 = await _exec_file_read(ToolCall("file_read", {"path": "f.txt"}), wd)
    assert res_r2.success and "v2" in res_r2.output


def _tmp_leftovers(wd: Path) -> list[str]:
    return sorted(p.name for p in wd.iterdir() if p.name.endswith(".tmp"))


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")


async def test_write_refuses_existing_backup_symlink(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("orig", encoding="utf-8")
    external = tmp_path / "external.txt"
    external.write_text("EXT", encoding="utf-8")
    bak = wd / "f.txt.bak"
    _symlink_or_skip(bak, external)

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "new"}), wd)

    assert not res.success
    assert "Backup failed" in (res.error or "")
    assert "symlink" in (res.error or "")
    assert f.read_text(encoding="utf-8") == "orig"
    assert external.read_text(encoding="utf-8") == "EXT"
    assert bak.is_symlink()
    assert _tmp_leftovers(wd) == []


async def test_write_refuses_dangling_backup_symlink(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("orig", encoding="utf-8")
    bak = wd / "f.txt.bak"
    dangling = tmp_path / "nope-dangling.bin"
    _symlink_or_skip(bak, dangling)

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "new"}), wd)

    assert not res.success
    assert "Backup failed" in (res.error or "")
    assert f.read_text(encoding="utf-8") == "orig"
    assert bak.is_symlink()
    assert not dangling.exists()
    assert _tmp_leftovers(wd) == []


async def test_backup_publication_does_not_follow_raced_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deterministic race: symlink planted right before publication, not by timing."""
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("orig", encoding="utf-8")
    external = tmp_path / "external.txt"
    external.write_text("EXT", encoding="utf-8")
    bak = wd / "f.txt.bak"
    probe = wd / "probe-link"
    _symlink_or_skip(probe, external)
    probe.unlink()

    real_replace = os.replace

    def racing_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        os.symlink(str(external), str(dst))
        real_replace(src, dst)

    monkeypatch.setattr(agent_tools.os, "replace", racing_replace)

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "new"}), wd)

    assert res.success, res.error
    assert not bak.is_symlink()
    assert bak.read_text(encoding="utf-8") == "orig"
    assert external.read_text(encoding="utf-8") == "EXT"
    assert f.read_text(encoding="utf-8") == "new"
    assert _tmp_leftovers(wd) == []


async def test_backup_metadata_copy_refuses_raced_temporary_substitution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deterministic: attacker swaps the temp NAME for a symlink to their
    external file right before the metadata step. Metadata must never leave
    the held descriptor — the external file must be untouched and the
    substituted entry must not be published."""
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("orig", encoding="utf-8")
    external = tmp_path / "external.bin"
    external.write_bytes(b"EXT")
    ext_mode_before = external.stat().st_mode
    ext_mtime_before = external.stat().st_mtime_ns

    probe = wd / "probe-link"
    _symlink_or_skip(probe, external)
    probe.unlink()

    real_apply = agent_tools._apply_backup_metadata

    def _swap_with_symlink(fd: int, src_st: object) -> None:
        p = next(wd.glob("f.txt.bak.*.tmp"))
        p.unlink()
        p.symlink_to(external)
        real_apply(fd, src_st)

    monkeypatch.setattr(agent_tools, "_apply_backup_metadata", _swap_with_symlink)

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "new"}), wd)

    assert not res.success
    assert "Backup failed" in (res.error or "")
    assert external.stat().st_mode == ext_mode_before
    assert external.stat().st_mtime_ns == ext_mtime_before
    assert external.read_bytes() == b"EXT"
    assert not (wd / "f.txt.bak").exists()
    assert f.read_text(encoding="utf-8") == "orig"
    assert _tmp_leftovers(wd) == []


async def test_backup_metadata_never_touches_hardlinked_external(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hardlink swap right after our handles are open: follow_symlinks
    cannot protect a PATHNAME chmod/utime (same inode), so metadata must
    travel descriptors-only. The external inode must stay untouched and
    the substituted entry must not be published."""
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("orig", encoding="utf-8")
    external = tmp_path / "external.bin"
    external.write_bytes(b"EXT")
    ext_mode_before = external.stat().st_mode
    ext_mtime_before = external.stat().st_mtime_ns
    try:
        probe = wd / "probe-link"
        os.link(external, probe)
        probe.unlink()
    except OSError as exc:
        pytest.skip(f"hardlinks unsupported on this platform: {exc}")

    real_apply = agent_tools._apply_backup_metadata

    def _swap_with_hardlink(fd: int, src_st: object) -> None:
        p = next(wd.glob("f.txt.bak.*.tmp"))
        p.unlink()
        os.link(external, p)
        real_apply(fd, src_st)

    monkeypatch.setattr(agent_tools, "_apply_backup_metadata", _swap_with_hardlink)

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "new"}), wd)

    assert not res.success
    assert "Backup failed" in (res.error or "")
    assert external.stat().st_mode == ext_mode_before
    assert external.stat().st_mtime_ns == ext_mtime_before
    assert external.read_bytes() == b"EXT"
    assert not (wd / "f.txt.bak").exists()
    assert f.read_text(encoding="utf-8") == "orig"


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="xattrs are POSIX-only")
async def test_backup_preserves_user_xattrs(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("orig", encoding="utf-8")
    try:
        os.setxattr(f, "user.alka_audit", b"keepme")
    except OSError as exc:
        pytest.skip(f"xattrs unsupported here: {exc}")

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "new"}), wd)

    assert res.success, res.error
    bak = wd / "f.txt.bak"
    assert bak.read_text(encoding="utf-8") == "orig"
    assert os.getxattr(bak, "user.alka_audit") == b"keepme"


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="xattrs are POSIX-only")
def test_backup_preserves_xattrs_on_read_only_source_mode(tmp_path: Path) -> None:
    """Source mode 0400 must not block the destination's xattr copy
    (ordering regression: attributes are applied before final mode).
    Direct-helper test — the executor's own write_text cannot overwrite a
    0400 source, which would mask what this test targets."""
    from src.services.agent_tools import _create_backup_safely

    f = tmp_path / "f.txt"
    f.write_text("orig", encoding="utf-8")
    try:
        os.setxattr(f, "user.alka_audit", b"keepme")
    except OSError as exc:
        pytest.skip(f"xattrs unsupported here: {exc}")
    f.chmod(0o400)

    reason = _create_backup_safely(f.resolve())

    assert reason is None, reason
    bak = tmp_path / "f.txt.bak"
    assert bak.read_text(encoding="utf-8") == "orig"
    assert os.getxattr(bak, "user.alka_audit") == b"keepme"
    assert bak.stat().st_mode & 0o777 == 0o400


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="xattrs are POSIX-only")
async def test_backup_preserves_empty_user_xattr(tmp_path: Path) -> None:
    """Empty-value xattr (the size-0 class that raced the old manual
    buffer logic) must survive via the fd-based os.* APIs."""
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("orig", encoding="utf-8")
    try:
        os.setxattr(f, "user.alka_empty", b"")
    except OSError as exc:
        pytest.skip(f"xattrs unsupported here: {exc}")

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "new"}), wd)

    assert res.success, res.error
    bak = wd / "f.txt.bak"
    assert os.getxattr(bak, "user.alka_empty") == b""


async def test_overwrite_creates_backup_with_original_content(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("ORIGINAL", encoding="utf-8")

    res = await _exec_file_write(
        ToolCall("file_write", {"path": "f.txt", "content": "UPDATED"}), wd
    )

    assert res.success, res.error
    assert f.read_text(encoding="utf-8") == "UPDATED"
    assert (wd / "f.txt.bak").read_text(encoding="utf-8") == "ORIGINAL"
    assert _tmp_leftovers(wd) == []
    assert sorted(p.name for p in wd.iterdir()) == ["f.txt", "f.txt.bak"]


async def test_backup_does_not_read_an_unverified_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mismatch from the handle lookup must stop before reading the source."""
    wd = _mk_workspace(tmp_path)
    target = wd / "f.txt"
    target.write_bytes(b"ORIGINAL")

    with target.open("rb") as source:
        tracked = Mock(wraps=source)
        monkeypatch.setattr(
            agent_tools, "open", Mock(return_value=nullcontext(tracked)), raising=False
        )
        handle_path = Mock(return_value=str(wd / "other.txt"))
        monkeypatch.setattr(agent_tools, "_backup_source_path", handle_path, raising=False)

        result = await _exec_file_write(
            ToolCall("file_write", {"path": "f.txt", "content": "UPDATED"}), wd
        )

        handle_path.assert_called_once_with(source.fileno())
        tracked.read.assert_not_called()

    assert not result.success
    assert "Backup failed" in (result.error or "")
    assert target.read_bytes() == b"ORIGINAL"
    assert sorted(p.name for p in wd.iterdir()) == ["f.txt"]


async def test_existing_regular_backup_is_replaced(tmp_path: Path) -> None:
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("V2", encoding="utf-8")
    bak = wd / "f.txt.bak"
    bak.write_text("V1-OLD-BACKUP", encoding="utf-8")

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "V3"}), wd)

    assert res.success, res.error
    assert bak.read_text(encoding="utf-8") == "V2"
    assert f.read_text(encoding="utf-8") == "V3"
    assert _tmp_leftovers(wd) == []


async def test_backup_failure_preserves_original_and_cleans_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wd = _mk_workspace(tmp_path)
    f = wd / "f.txt"
    f.write_text("orig", encoding="utf-8")

    def boom(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("injected publication failure")

    monkeypatch.setattr(agent_tools.os, "replace", boom)

    res = await _exec_file_write(ToolCall("file_write", {"path": "f.txt", "content": "new"}), wd)

    assert not res.success
    assert "Backup failed" in (res.error or "")
    assert f.read_text(encoding="utf-8") == "orig"
    assert not (wd / "f.txt.bak").exists()
    assert _tmp_leftovers(wd) == []
    assert sorted(p.name for p in wd.iterdir()) == ["f.txt"]
