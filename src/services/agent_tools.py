"""
Tool registry and executor for CLI agent mode.

Enables the LLM agent to invoke tools (file_read, file_write, shell_exec)
via structured ``tool_call`` blocks in its output. Each tool has security
guards and optional approval gating.

Security model:
  - file_read:  no approval, path validated within working_directory
  - file_write: requires approval, denied extensions, max size, auto-backup
  - shell_exec: requires approval, delegated to ShellTools (allowlist-gated)
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4

from src.common.enums.ai.secret_path_deny import (
    DeniedSecretName,
    DeniedSecretSubstring,
    DeniedSecretSuffix,
)
from src.services.shell_tools import ShellTools

logger = logging.getLogger(__name__)


_FILE_CACHE_MAX_ENTRIES: int = 256
_FILE_CACHE_MAX_BYTES: int = 256 * 1024 * 1024

_file_cache: OrderedDict[str, tuple[bytes, int, float, int]] = OrderedDict()
_file_cache_lock = Lock()
_file_cache_bytes: int = 0


def _file_cache_key(project_id: str, abs_path: str) -> str:
    return f"{project_id}::{abs_path}"


def _file_cache_evict_locked(key: str) -> None:
    """Caller MUST hold ``_file_cache_lock``."""
    global _file_cache_bytes
    item = _file_cache.pop(key, None)
    if item is not None:
        _file_cache_bytes -= item[3]


def _file_cache_get(key: str, current_mtime_ns: int) -> bytes | None:
    """Return cached content iff mtime matches; None on stale or miss."""
    with _file_cache_lock:
        item = _file_cache.get(key)
        if item is None:
            return None
        content, mtime_ns, _, _ = item
        if mtime_ns != current_mtime_ns:
            _file_cache_evict_locked(key)
            return None
        _file_cache.move_to_end(key)
        return content


def _file_cache_put(key: str, content: bytes, mtime_ns: int) -> None:
    global _file_cache_bytes
    size = len(content)
    with _file_cache_lock:
        if key in _file_cache:
            _file_cache_evict_locked(key)
        _file_cache[key] = (content, mtime_ns, time.monotonic(), size)
        _file_cache_bytes += size
        _file_cache.move_to_end(key)
        while (
            len(_file_cache) > _FILE_CACHE_MAX_ENTRIES or _file_cache_bytes > _FILE_CACHE_MAX_BYTES
        ):
            oldest_key = next(iter(_file_cache))
            _file_cache_evict_locked(oldest_key)


def _file_cache_flush_project(project_id: str) -> None:
    """Evict every entry belonging to ``project_id``. Called by Tier 4
    hard reset (Layer 3) when cache pressure breaches the threshold."""
    prefix = f"{project_id}::"
    with _file_cache_lock:
        keys = [k for k in _file_cache if k.startswith(prefix)]
        for k in keys:
            _file_cache_evict_locked(k)


def _file_cache_clear_all() -> None:
    """Debug / ops escape hatch — flush the whole cache."""
    global _file_cache_bytes
    with _file_cache_lock:
        _file_cache.clear()
        _file_cache_bytes = 0


@dataclass
class ToolCall:
    """Parsed tool invocation extracted from LLM output."""

    tool_name: str
    arguments: dict[str, Any]
    call_id: str = field(default_factory=lambda: uuid4().hex[:12])


@dataclass
class ToolResult:
    """Outcome of a single tool execution."""

    call_id: str
    success: bool
    output: str
    error: str | None = None
    tool_name: str = ""

    def format_for_prompt(self) -> str:
        """Serialize as a concise block for LLM context injection."""
        status = "OK" if self.success else "ERROR"
        body = self.error if self.error else self.output
        if len(body) > 8000:
            body = body[:8000] + "\n\n[truncated — 8000 char limit]"
        label = self.tool_name or "tool"
        return f"[{self.call_id}] {label} → {status}\n{body}"


AVAILABLE_TOOLS: dict[str, dict[str, Any]] = {
    "file_read": {
        "description": "Read a file from the project directory",
        "parameters": {
            "path": "Relative or absolute path to the file",
        },
        "requires_approval": False,
    },
    "file_write": {
        "description": "Write content to a file (requires user approval)",
        "parameters": {
            "path": "Relative or absolute path to the file",
            "content": "Complete file content to write",
        },
        "requires_approval": True,
    },
    "shell_exec": {
        "description": "Execute a shell command (allowlist-gated, requires approval)",
        "parameters": {
            "command": "Command to execute",
        },
        "requires_approval": True,
    },
}


_DENIED_SECRET_SUFFIXES: frozenset[str] = frozenset(m.value for m in DeniedSecretSuffix)
_DENIED_SECRET_NAMES: frozenset[str] = frozenset(m.value for m in DeniedSecretName)
_DENIED_SECRET_SUBSTRINGS: tuple[str, ...] = tuple(m.value for m in DeniedSecretSubstring)

DENIED_WRITE_EXTENSIONS: frozenset[str] = _DENIED_SECRET_SUFFIXES
DENIED_WRITE_NAMES: frozenset[str] = _DENIED_SECRET_NAMES


def _is_denied_secret_path(resolved: Path) -> str | None:
    """Return a human-readable refusal reason, or None when path is allowed.

    Used by both file_read and file_write to short-circuit on anything
    that looks like a credential before the OS touches the file. The
    check is deliberately overinclusive — a developer who legitimately
    needs to read ``credentials.json.example`` can rename it.
    """
    name = resolved.name.lower()
    if name in _DENIED_SECRET_NAMES:
        return f"name '{resolved.name}' is in the secret blocklist"
    if resolved.suffix.lower() in _DENIED_SECRET_SUFFIXES:
        return f"extension '{resolved.suffix}' is in the secret blocklist"
    for needle in _DENIED_SECRET_SUBSTRINGS:
        if needle in name:
            return f"name contains '{needle}' — looks like a secret"
    return None


MAX_WRITE_BYTES: int = 1_048_576

MAX_READ_BYTES: int = 512_000


def _validate_path(path_str: str, working_directory: Path) -> Path:
    """Resolve and validate a path within the working directory.

    The initial containment check resolves the target before opening it:
    the canonical (symlink-followed) target must be the workspace root or
    below it, proven with ``Path.is_relative_to`` — the previous string
    prefix test accepted sibling directories sharing a name prefix
    (``/wd`` vs ``/wd-evil``). Because ``resolve()`` follows symlinks, a
    link inside the workspace pointing outside fails closed: the canonical
    target, not the link location, decides containment. Backup reads also
    verify the opened file before consuming its contents.

    Raises ValueError if the path escapes the working directory.
    """
    wd_resolved = working_directory.resolve()
    raw = Path(path_str)
    resolved = (raw if raw.is_absolute() else wd_resolved / raw).resolve()

    if not resolved.is_relative_to(wd_resolved):
        raise ValueError(f"Path '{path_str}' resolves outside working directory '{wd_resolved}'")
    return resolved


def _apply_backup_metadata(fd: int, src_st: os.stat_result) -> None:
    """Copy mode + times through held descriptors ONLY — the temp PATH is
    never used for metadata.

    This replaces ``shutil.copystat``, whose pathname-based copy is a
    symlink AND hardlink race surface: an attacker with write access to
    the parent directory can swap our temp name for a link to their file
    at any point, so any path-based chmod/utime could modify THEIR inode
    (``follow_symlinks=False`` does not help against hardlinks).
    Descriptor-only policy instead:

      * mode: ``fchmod`` on our fd (all POSIX; Windows has no fd-based
        chmod — mode stays the exclusive-create 0o600, documented);
      * times: ``utime`` through the platform's fd-alias path —
        ``/proc/self/fd/<fd>`` (Linux) or ``/dev/fd/<fd>`` (macOS/BSD
        fdesc) — which resolves through OUR descriptor, so a swapped name
        cannot redirect it. Aliases are strictly platform-gated: on a
        foreign platform such a string resolves as an ordinary path and
        could touch an unrelated inode. Windows (no fd alias) SKIPS times
        rather than applying them via a racy path; backup content and
        security are unaffected, metadata fidelity is platform-narrowed.
    """
    if sys.platform != "win32":
        os.fchmod(fd, stat.S_IMODE(src_st.st_mode))
    ns = (src_st.st_atime_ns, src_st.st_mtime_ns)
    if sys.platform == "linux":
        alias = f"/proc/self/fd/{fd}"
    elif sys.platform == "darwin" or sys.platform.startswith(("freebsd", "openbsd", "netbsd")):
        alias = f"/dev/fd/{fd}"
    else:
        alias = ""
    if not alias:
        logger.debug("agent_tools: fd-based timestamps unavailable on this platform; skipped")
        return
    try:
        os.utime(alias, ns=ns)
    except (OSError, ValueError):
        logger.debug("agent_tools: fd-based timestamp alias failed; times skipped")


def _copy_user_xattrs(src_fd: int, dst_fd: int) -> None:
    """Best-effort copy of ``user.*`` extended attributes between two OPEN
    file descriptors.

    ``shutil.copy2`` used to carry these via pathnames — the same race
    surface this module deliberately removes. Python's ``os.listxattr`` /
    ``os.getxattr`` / ``os.setxattr`` accept file descriptors directly
    (kernel-side ``f*`` syscalls; all sizing handled inside the
    interpreter, so there is no userspace buffer to race), and silently
    degrade where xattrs are unsupported. ``security.*`` namespaces need
    privileges and are intentionally not touched.
    """
    if sys.platform == "win32":
        return
    try:
        names = os.listxattr(src_fd)
    except (OSError, AttributeError):
        return
    for name in names:
        if not name.startswith("user."):
            continue
        try:
            value = os.getxattr(src_fd, name)
            os.setxattr(dst_fd, name, value)
        except OSError:
            continue


def _strip_windows_path_namespace(path: str) -> str:
    """Compare ordinary and extended Windows paths without folding case."""
    unc_prefix = "\\\\?\\UNC\\"
    if path.startswith(unc_prefix):
        return "\\\\" + path[len(unc_prefix) :]

    return path.removeprefix("\\\\?\\")


def _backup_source_path(fd: int) -> str:
    """Get the opened file's name from the OS, independently of the input path."""
    if sys.platform == "linux":
        return os.readlink(f"/proc/self/fd/{fd}")

    if sys.platform == "darwin":
        import fcntl

        get_path = getattr(fcntl, "F_GETPATH", None)
        if get_path is None:
            raise OSError("the OS cannot verify the backup source handle")

        # Darwin's F_GETPATH requires a MAXPATHLEN-byte buffer.
        path = fcntl.fcntl(fd, get_path, bytes(1024))
        return os.fsdecode(path.split(b"\0", 1)[0])

    if sys.platform == "win32":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        get_final_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
        get_final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        get_final_path.restype = wintypes.DWORD

        # Include room for the terminator at the Windows extended path limit.
        buffer = ctypes.create_unicode_buffer(32768)
        length = get_final_path(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
        if length == 0:
            raise ctypes.WinError(ctypes.get_last_error())
        if length >= len(buffer):
            raise OSError("the backup source handle returned a path exceeding the Windows limit")

        return _strip_windows_path_namespace(buffer.value)

    raise OSError("the OS cannot verify the backup source handle")


def _create_backup_safely(resolved: Path) -> str | None:
    """Copy ``resolved`` to ``<name>.bak`` without ever writing through a
    pre-existing backup entry.

    The caller must pass the canonical path accepted by the workspace check.

    Threat model: ``file.txt.bak`` may already exist as a symlink (or a
    dangling symlink, or a directory) planted by another process.
    ``shutil.copy2`` would open that symlink for writing and destroy the
    external target. Instead:

      1. lstat the backup entry BEFORE reading the original — symlinks and
         directories are refused outright; an existing regular ``.bak`` is
         never opened, only atomically replaced at the end;
      2. verify that the opened source is a regular file and its actual OS
         path matches the canonical path accepted by the workspace check;
         read only from that verified handle;
      3. write the copy into a uniquely named ``O_EXCL`` temp file and
         apply metadata through its held descriptor;
      4. before publishing, verify by lstat that the temp name is still
         the exact file behind our fd — a substituted entry is refused,
         not published;
      5. publish with ``os.replace`` — if a symlink raced into the backup
         slot meanwhile, replace swaps out the symlink ENTRY, never the
         file it points at.

    Metadata fidelity is descriptor-limited per platform: Linux copies
    mode + times + user.* xattrs; macOS copies mode + best-effort times
    via /dev/fd (xattrs where the OS supports them); Windows keeps
    the exclusive-create 0o600 + fresh times. This is a deliberate
    narrowing vs ``copy2`` — never paid for with a racy pathname
    operation.

    The source check binds the read to the verified opened file; it does not
    lock directory entries. A concurrent rename can still affect backup
    publication, and the later write to the requested path is separate.

    Returns None on success, a human-readable refusal reason otherwise.
    """
    backup = resolved.with_suffix(resolved.suffix + ".bak")

    try:
        backup_st = backup.lstat()
    except FileNotFoundError:
        backup_st = None
    except OSError as exc:
        return f"cannot inspect backup target '{backup.name}': {exc}"
    if backup_st is not None:
        if stat.S_ISLNK(backup_st.st_mode):
            return f"refusing to write through existing backup symlink '{backup.name}'"
        if stat.S_ISDIR(backup_st.st_mode):
            return f"backup target '{backup.name}' is a directory"

    tmp = backup.with_name(f"{backup.name}.{uuid4().hex[:12]}.tmp")
    tmp_created = False
    expected_source = str(resolved)
    if sys.platform == "win32":
        expected_source = _strip_windows_path_namespace(expected_source)

    # Where supported, reject final symlinks and avoid blocking on a FIFO
    # before the handle can be checked.
    source_flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with open(
            resolved, "rb", opener=lambda path, flags: os.open(path, flags | source_flags)
        ) as src:
            source_fd = src.fileno()
            src_st = os.fstat(source_fd)
            if not stat.S_ISREG(src_st.st_mode):
                raise OSError("backup source must be a regular file")
            if _backup_source_path(source_fd) != expected_source:
                raise OSError("opened backup source does not match the validated path")

            data = src.read()
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            tmp_created = True
            with os.fdopen(fd, "wb") as dst:
                dst.write(data)
                dst.flush()
                os.fsync(dst.fileno())
                _copy_user_xattrs(source_fd, dst.fileno())
                _apply_backup_metadata(dst.fileno(), src_st)
                fd_st = os.fstat(dst.fileno())
        pub_st = tmp.lstat()
        if (pub_st.st_ino, pub_st.st_dev) != (fd_st.st_ino, fd_st.st_dev):
            raise OSError("backup temporary file was replaced before publication")
        os.replace(str(tmp), str(backup))
        tmp_created = False
        logger.info("agent_tools: backed up %s → %s", resolved, backup)
        return None
    except OSError as exc:
        if tmp_created:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return f"backup of '{resolved.name}' failed: {exc}"


async def _exec_file_read(tc: ToolCall, working_directory: Path) -> ToolResult:
    """Read a file and return its content."""
    path_str = tc.arguments.get("path", "")
    if not path_str:
        return ToolResult(tc.call_id, False, "", "Missing 'path' argument")

    try:
        resolved = _validate_path(path_str, working_directory)
        wd_resolved = working_directory.resolve()
        rel_path = resolved.relative_to(wd_resolved)
    except ValueError as exc:
        return ToolResult(tc.call_id, False, "", str(exc))

    denied_reason = _is_denied_secret_path(resolved)
    if denied_reason is not None:
        return ToolResult(
            tc.call_id,
            False,
            "",
            f"Read denied: {denied_reason}",
        )

    if not resolved.exists():
        return ToolResult(tc.call_id, False, "", f"File not found: {path_str}")
    if not resolved.is_file():
        return ToolResult(tc.call_id, False, "", f"Not a file: {path_str}")
    try:
        stat = resolved.stat()
    except OSError as exc:
        return ToolResult(tc.call_id, False, "", f"Stat failed: {exc}")
    if stat.st_size > MAX_READ_BYTES:
        return ToolResult(
            tc.call_id,
            False,
            "",
            f"File too large ({stat.st_size} bytes, max {MAX_READ_BYTES})",
        )

    cache_key = _file_cache_key(str(wd_resolved), str(resolved))
    cached = _file_cache_get(cache_key, stat.st_mtime_ns)
    if cached is not None:
        logger.info("file_read cache_hit key=%s", cache_key)
        content = cached.decode("utf-8", errors="replace")
        return ToolResult(tc.call_id, True, f"# {rel_path}\n```\n{content}\n```")

    logger.info("file_read cache_miss key=%s mtime=%d", cache_key, stat.st_mtime_ns)
    try:
        content_bytes = resolved.read_bytes()
    except OSError as exc:
        return ToolResult(tc.call_id, False, "", f"Read failed: {exc}")
    _file_cache_put(cache_key, content_bytes, stat.st_mtime_ns)
    content = content_bytes.decode("utf-8", errors="replace")
    return ToolResult(tc.call_id, True, f"# {rel_path}\n```\n{content}\n```")


async def _exec_file_write(tc: ToolCall, working_directory: Path) -> ToolResult:
    """Write content to a file with security guards."""
    path_str = tc.arguments.get("path", "")
    content = tc.arguments.get("content", "")

    if not path_str:
        return ToolResult(tc.call_id, False, "", "Missing 'path' argument")
    if not content:
        return ToolResult(tc.call_id, False, "", "Missing 'content' argument")

    try:
        resolved = _validate_path(path_str, working_directory)
        wd_resolved = working_directory.resolve()
        rel_path = resolved.relative_to(wd_resolved)
    except ValueError as exc:
        return ToolResult(tc.call_id, False, "", str(exc))

    denied_reason = _is_denied_secret_path(resolved)
    if denied_reason is not None:
        return ToolResult(
            tc.call_id,
            False,
            "",
            f"Write denied: {denied_reason}",
        )

    content_bytes = content.encode("utf-8")
    if len(content_bytes) > MAX_WRITE_BYTES:
        return ToolResult(
            tc.call_id,
            False,
            "",
            f"Content too large ({len(content_bytes)} bytes, max {MAX_WRITE_BYTES})",
        )

    try:
        if resolved.exists():
            backup_error = _create_backup_safely(resolved)
            if backup_error is not None:
                return ToolResult(tc.call_id, False, "", f"Backup failed: {backup_error}")

        resolved.parent.mkdir(parents=True, exist_ok=True)

        resolved.write_text(content, encoding="utf-8")
        cache_key = _file_cache_key(str(wd_resolved), str(resolved))
        with _file_cache_lock:
            _file_cache_evict_locked(cache_key)
        return ToolResult(
            tc.call_id,
            True,
            f"Written {len(content_bytes)} bytes to {rel_path}",
        )
    except OSError as exc:
        return ToolResult(tc.call_id, False, "", f"Write failed: {exc}")


async def _exec_shell(tc: ToolCall, working_directory: Path) -> ToolResult:
    """Execute a shell command via ShellTools (allowlist-gated)."""
    command = tc.arguments.get("command", "")
    if not command:
        return ToolResult(tc.call_id, False, "", "Missing 'command' argument")

    try:
        shell = ShellTools(working_directory)
        result = await shell.run(command)
        return ToolResult(
            tc.call_id,
            result.success,
            result.format_for_prompt(),
            None if result.success else f"Exit code: {result.exit_code}",
        )
    except ValueError as exc:
        return ToolResult(tc.call_id, False, "", str(exc))


_EXECUTORS = {
    "file_read": _exec_file_read,
    "file_write": _exec_file_write,
    "shell_exec": _exec_shell,
}


async def execute_tool(
    tool_call: ToolCall,
    working_directory: Path,
) -> ToolResult:
    """Execute a tool call and return the result.

    Caller is responsible for checking approval before calling this
    for tools where ``requires_approval=True``.
    """
    executor = _EXECUTORS.get(tool_call.tool_name)
    if not executor:
        return ToolResult(
            tool_call.call_id,
            False,
            "",
            f"Unknown tool: {tool_call.tool_name}",
        )

    logger.info(
        "agent_tools: executing %s (call_id=%s, args_keys=%s)",
        tool_call.tool_name,
        tool_call.call_id,
        list(tool_call.arguments.keys()),
    )

    result = await executor(tool_call, working_directory)

    result.tool_name = tool_call.tool_name

    logger.info(
        "agent_tools: %s → %s (call_id=%s)",
        tool_call.tool_name,
        "OK" if result.success else "FAIL",
        tool_call.call_id,
    )
    return result


_TOOL_CALL_PATTERN = re.compile(
    r"```tool_call\s*\n(.*?)\n```",
    re.DOTALL,
)


def extract_tool_calls(text: str) -> list[ToolCall]:
    """Parse ``tool_call`` fenced blocks from LLM output.

    Expected format in LLM response::

        ```tool_call
        {"tool": "file_read", "path": "src/main.py"}
        ```

    Returns an empty list if no valid tool calls are found.
    """
    calls: list[ToolCall] = []
    for match in _TOOL_CALL_PATTERN.finditer(text):
        raw = match.group(1).strip()
        try:
            data = json.loads(raw)
            tool_name = data.pop("tool", "")
            if not tool_name:
                continue
            calls.append(
                ToolCall(
                    tool_name=tool_name,
                    arguments=data,
                )
            )
        except (json.JSONDecodeError, KeyError, TypeError):
            logger.debug("agent_tools: failed to parse tool_call: %s", raw[:200])
            continue
    return calls


def strip_tool_calls(text: str) -> str:
    """Remove all tool_call blocks from text, returning the surrounding prose."""
    return _TOOL_CALL_PATTERN.sub("", text).strip()
