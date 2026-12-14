"""A catalog of IANA timezone identifiers represented as strings."""

from __future__ import annotations

from enum import StrEnum


class Timezone(StrEnum):
    """IANA timezone identifiers in the platform catalog."""

    EUROPE_PRAGUE = "Europe/Prague"
    EUROPE_BRATISLAVA = "Europe/Bratislava"
    EUROPE_WARSAW = "Europe/Warsaw"
    EUROPE_KIEV = "Europe/Kiev"
    EUROPE_KYIV = "Europe/Kyiv"
    EUROPE_MOSCOW = "Europe/Moscow"

    EUROPE_VIENNA = "Europe/Vienna"
    EUROPE_BERLIN = "Europe/Berlin"
    EUROPE_ZURICH = "Europe/Zurich"
    EUROPE_LUXEMBOURG = "Europe/Luxembourg"

    EUROPE_PARIS = "Europe/Paris"
    EUROPE_MADRID = "Europe/Madrid"
    EUROPE_ROME = "Europe/Rome"
    EUROPE_LISBON = "Europe/Lisbon"

    EUROPE_BUDAPEST = "Europe/Budapest"
    EUROPE_LONDON = "Europe/London"
    EUROPE_DUBLIN = "Europe/Dublin"

    AMERICA_NEW_YORK = "America/New_York"
    AMERICA_LOS_ANGELES = "America/Los_Angeles"
    AMERICA_CHICAGO = "America/Chicago"
    UTC = "UTC"

    @classmethod
    def try_from(cls, value: str | None) -> Timezone | None:
        """Return the matching member, or ``None`` for unknown or empty input."""
        if not value:
            return None
        try:
            return cls(value)
        except ValueError:
            return None
