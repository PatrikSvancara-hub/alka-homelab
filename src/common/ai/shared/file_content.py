from dataclasses import dataclass


@dataclass
class FileContent:
    """A single source file read from the project.

    ``path`` is relative to the project root. ``content`` is the full file
    text. ``size_bytes`` is the actual on-disk byte length (not character
    count — multi-byte UTF-8 differs).
    """

    path: str

    content: str

    size_bytes: int

    @property
    def token_estimate(self) -> int:
        """Rough token estimate: 4 chars ≈ 1 token."""
        return len(self.content) // 4
