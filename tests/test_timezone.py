from src.common.enums.shared.timezone import Timezone


def test_timezone_try_from_catalogued() -> None:
    assert Timezone.try_from("Europe/Prague") is Timezone.EUROPE_PRAGUE
    assert Timezone.try_from("America/New_York") is Timezone.AMERICA_NEW_YORK


def test_timezone_try_from_unknown_returns_none() -> None:
    assert Timezone.try_from("Mars/Olympus_Mons") is None
    assert Timezone.try_from("") is None
    assert Timezone.try_from(None) is None
