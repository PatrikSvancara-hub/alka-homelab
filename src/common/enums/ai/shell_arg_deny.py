"""
Per-executable argument deny list for the CLI agent's ``shell_exec`` tool.

The shell-tool allowlist (``src.services.shell_tools._ALLOWED_EXECUTABLES``)
blocks the obvious shells and destructive utilities (``sh``, ``bash``,
``rm``, ``sudo``, …), but several entries are arbitrary-code-execution
gateways once invoked with the right flag::

    python -c "import os; os.system('rm -rf /')"
    node -e "require('fs').writeFileSync('/etc/passwd', ...)"
    find . -delete
    git config --global user.email evil@x

Because ``shell_tools.run`` uses ``shlex.split`` + ``create_subprocess_exec``
(``shell=False``), shell metacharacters (``;``, ``&&``, ``|``) never reach
a shell — the realistic attack surface is **flags**, not chains.

This module enumerates the per-executable deny set as ``StrEnum`` members
grouped by executable. A future executable addition (e.g. ``deno``) lands
here and the shell-tool check picks it up via the public ``DENY_MAP``
mapping. Each enum value is exactly the token the user must NOT pass.
"""

from __future__ import annotations

from enum import StrEnum


class PythonDeniedArg(StrEnum):
    """Flags that turn ``python`` / ``python3`` into a code-eval host.

    ``-c`` evaluates an inline program. ``-m`` runs an arbitrary module as
    a script; pytest invocation goes through the standalone ``pytest``
    allowlist entry instead, so ``python -m`` is never needed by the
    agent.
    """

    DASH_C = "-c"
    COMMAND = "--command"
    DASH_M = "-m"


class NodeDeniedArg(StrEnum):
    """Flags that turn ``node`` into a code-eval host (``-e``, ``-p``)."""

    DASH_E = "-e"
    EVAL = "--eval"
    DASH_P = "-p"
    PRINT = "--print"


class FindDeniedArg(StrEnum):
    """``find`` flags that mutate the filesystem instead of listing it.

    Read-only ``find`` (``-name``, ``-type``, ``-print``) stays allowed;
    anything that deletes or executes during traversal is blocked.
    """

    DELETE = "-delete"
    EXEC = "-exec"
    EXECDIR = "-execdir"
    OK = "-ok"
    OKDIR = "-okdir"


class GitDeniedArg(StrEnum):
    """``git`` subcommands / flags that change global state or destroy work.

    Read-only commands (``status``, ``diff``, ``log``, ``show``, ``blame``)
    are untouched. ``-c`` short-form (``git -c http.proxy=evil ...``) is
    blocked because it lets the model smuggle arbitrary config overrides
    into a single call.
    """

    GLOBAL = "--global"
    SYSTEM = "--system"
    CONFIG = "config"
    REMOTE = "remote"
    PUSH = "push"
    RESET = "reset"
    CLEAN = "clean"
    DASH_C = "-c"


class NpmDeniedArg(StrEnum):
    """npm subcommands that mutate dependencies or execute scripts.

    ``npm test`` / ``npm run test`` still work — the deny list targets
    ``install`` / ``add`` (supply-chain) and ``exec`` (arbitrary script).
    """

    INSTALL = "install"
    I = "i"
    ADD = "add"
    EXEC = "exec"


class YarnDeniedArg(StrEnum):
    """yarn subcommands that mutate dependencies or execute scripts."""

    ADD = "add"
    EXEC = "exec"


class PnpmDeniedArg(StrEnum):
    """pnpm subcommands that mutate dependencies or execute scripts."""

    ADD = "add"
    INSTALL = "install"
    EXEC = "exec"
    DLX = "dlx"


class UvDeniedArg(StrEnum):
    """``uv`` subcommands that mutate the Python environment.

    ``uv run`` / ``uv sync`` are fine; ``uv pip ...`` is blocked because
    it installs packages.
    """

    PIP = "pip"


class CargoDeniedArg(StrEnum):
    """``cargo`` subcommands that compile and execute arbitrary code."""

    RUN = "run"
    INSTALL = "install"


class GoDeniedArg(StrEnum):
    """``go`` subcommands that compile and execute arbitrary code."""

    RUN = "run"
    INSTALL = "install"


def _values(enum_cls: type[StrEnum]) -> frozenset[str]:
    return frozenset(member.value for member in enum_cls)


DENY_MAP: dict[str, frozenset[str]] = {
    "python": _values(PythonDeniedArg),
    "python3": _values(PythonDeniedArg),
    "node": _values(NodeDeniedArg),
    "find": _values(FindDeniedArg),
    "git": _values(GitDeniedArg),
    "npm": _values(NpmDeniedArg),
    "yarn": _values(YarnDeniedArg),
    "pnpm": _values(PnpmDeniedArg),
    "uv": _values(UvDeniedArg),
    "cargo": _values(CargoDeniedArg),
    "go": _values(GoDeniedArg),
}
