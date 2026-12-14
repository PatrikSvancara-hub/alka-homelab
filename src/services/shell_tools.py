"""
Secure shell execution service for CLI agent mode.

Provides allowlist-gated command execution with timeout enforcement and
full stdout/stderr capture. Used for pre-flight validation (git status,
test discovery) and post-edit validation (pytest, mypy, ruff).

Security model:
  - Only commands whose basename is in _ALLOWED_EXECUTABLES may run.
  - Never uses shell=True — no shell injection possible.
  - Each call enforces a hard timeout and kills the process on breach.
  - Working directory is always explicit — no accidental cwd drift.
"""

from __future__ import annotations

import asyncio
import logging
import shlex
from dataclasses import dataclass
from pathlib import Path

from src.common.enums.ai.shell_arg_deny import DENY_MAP as _ARG_DENY_BY_EXECUTABLE

logger = logging.getLogger(__name__)


def _check_arg_deny(executable: str, tokens: list[str]) -> str | None:
    """Return refusal reason when any arg is in the per-executable deny list.

    Walks ``tokens[1:]`` (skipping the executable itself) and matches
    against ``_ARG_DENY_BY_EXECUTABLE`` for the resolved basename. None
    means the command is allowed.
    """
    deny = _ARG_DENY_BY_EXECUTABLE.get(executable)
    if not deny:
        return None
    for tok in tokens[1:]:
        if tok in deny:
            return f"'{executable} {tok}' is blocked — argument is in the deny list"
    return None


_ALLOWED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "python",
        "python3",
        "uv",
        "uvx",
        "pytest",
        "mypy",
        "ruff",
        "black",
        "isort",
        "git",
        "cat",
        "ls",
        "find",
        "grep",
        "head",
        "tail",
        "wc",
        "node",
        "npm",
        "npx",
        "yarn",
        "pnpm",
        "cargo",
        "go",
    }
)

DEFAULT_TIMEOUT_SECONDS: int = 30


@dataclass
class ShellResult:
    """
    Outcome of a single shell command execution.

    Attributes:
        cmd:        The command that was run (reconstructed as a string).
        stdout:     Captured standard output, stripped.
        stderr:     Captured standard error, stripped.
        exit_code:  Process exit code, or -1 on timeout / launch failure.
        timed_out:  True when the process was killed due to timeout.
    """

    cmd: str
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool = False

    @property
    def success(self) -> bool:
        """True when the command exited 0 and did not time out."""
        return self.exit_code == 0 and not self.timed_out

    @property
    def output(self) -> str:
        """Combined stdout + stderr — convenient for prompt injection."""
        parts = [p for p in (self.stdout, self.stderr) if p]
        return "\n".join(parts)

    def format_for_prompt(self) -> str:
        """
        Serialize the result as a markdown block suitable for prompt injection.

        Example output:
            **$ pytest tests/ -q**  (exit 1)
            ```
            FAILED tests/test_foo.py::test_bar — assert False
            ```
        """
        status = "✓" if self.success else f"✗ exit {self.exit_code}"
        if self.timed_out:
            status = f"✗ timed out after {DEFAULT_TIMEOUT_SECONDS}s"
        lines = [f"**$ {self.cmd}**  ({status})"]
        if self.output:
            lines.append(f"```\n{self.output}\n```")
        return "\n".join(lines)


class ShellTools:
    """
    Secure, allowlist-gated shell command runner.

    Instantiate with the project's working directory.  Each call to run()
    executes a single command asynchronously and returns a ShellResult.

    Raises ValueError for disallowed commands before any subprocess is
    spawned — the caller should treat this as a configuration error.
    """

    def __init__(
        self,
        working_directory: Path,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """
        Args:
            working_directory: Absolute path used as cwd for all commands.
            timeout_seconds:   Per-command timeout; process is killed on breach.
        """
        self._cwd = working_directory
        self._timeout = timeout_seconds

    async def run(self, cmd: str | list[str]) -> ShellResult:
        """
        Execute a single command and return its result.

        Args:
            cmd: Command as a string (split via shlex) or pre-split token list.

        Returns:
            ShellResult — never raises on execution failure or timeout.

        Raises:
            ValueError: When the command executable is not in the allowlist.
        """
        tokens = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
        if not tokens:
            return ShellResult(cmd="", stdout="", stderr="empty command", exit_code=1)

        executable = Path(tokens[0]).name
        if executable not in _ALLOWED_EXECUTABLES:
            raise ValueError(
                f"ShellTools: '{executable}' is not in the allowed command list. "
                f"Allowed executables: {sorted(_ALLOWED_EXECUTABLES)}"
            )

        arg_refusal = _check_arg_deny(executable, tokens)
        if arg_refusal is not None:
            raise ValueError(f"ShellTools: {arg_refusal}")

        cmd_str = shlex.join(tokens)
        logger.debug("ShellTools.run: %s (cwd=%s)", cmd_str, self._cwd)

        try:
            proc = await asyncio.create_subprocess_exec(
                *tokens,
                cwd=self._cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(), timeout=float(self._timeout)
                )
                result = ShellResult(
                    cmd=cmd_str,
                    stdout=stdout_b.decode(errors="replace").strip(),
                    stderr=stderr_b.decode(errors="replace").strip(),
                    exit_code=proc.returncode if proc.returncode is not None else 0,
                )
                logger.debug("ShellTools: %s → exit %d", cmd_str, result.exit_code)
                return result

            except TimeoutError:
                proc.kill()
                await proc.wait()
                logger.warning(
                    "ShellTools: command timed out after %ds: %s",
                    self._timeout,
                    cmd_str,
                )
                return ShellResult(
                    cmd=cmd_str,
                    stdout="",
                    stderr=f"[timed out after {self._timeout}s]",
                    exit_code=-1,
                    timed_out=True,
                )

        except Exception as exc:
            logger.warning(
                "ShellTools.run: failed to launch '%s': %s: %s",
                cmd_str,
                type(exc).__name__,
                exc,
            )
            return ShellResult(
                cmd=cmd_str,
                stdout="",
                stderr=str(exc),
                exit_code=-1,
            )
