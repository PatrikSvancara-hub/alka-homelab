"""Client interface values retained by the shared context model."""

from __future__ import annotations

from enum import StrEnum


class InterfaceType(StrEnum):
    """Distinguish command-line clients from Open WebUI."""

    CLI = "cli"
    OWU = "owu"
