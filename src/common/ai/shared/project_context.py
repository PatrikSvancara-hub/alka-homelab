from dataclasses import dataclass
from pathlib import Path


@dataclass
class ProjectContext:
    """Assembled project context for agent-mode reasoning.

    Fields:

    - ``root``         — project root path.
    - ``file_tree``    — formatted directory tree string.
    - ``manifests``    — mapping of manifest filename → file content
      (``pyproject.toml``, ``package.json``, …).
    - ``git_status``   — output of ``git status --short``.
    - ``git_log``      — output of ``git log --oneline -10``.
    - ``total_files``  — number of files discovered when walking the tree.
    """

    root: Path

    file_tree: str

    manifests: dict[str, str]

    git_status: str

    git_log: str

    total_files: int

    @property
    def is_empty(self) -> bool:
        """True when no meaningful content was gathered."""
        return not self.file_tree and not self.manifests
