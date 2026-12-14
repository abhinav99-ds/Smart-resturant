"""Tests for the optional daily PIN."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.services.pin_service import current_pin, pin_expires_at, verify_pin

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)      # 5:45 PM in Nepal


def make_settings(**overrides):
    values = dict(pin_secret="a-test-secret", pin_valid_hours=24)
    values.update(overrides)
    return SimpleNamespace(**values)


def test_pin_is_six_digits():
    pin = current_pin(make_settings(), 1, NOW)
    assert len(pin) == 6 and pin.isdigit()


def test_pin_is_stable_within_a_day():
    s = make_settings()
    morning = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)   # 6:45 AM Nepal
    evening = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)  # 11:45 PM Nepal
    assert current_pin(s, 1, morning) == current_pin(s, 1, evening)


def test_pin_changes_at_midnight_nepal_time():
    s = make_settings()
    before = datetime(2026, 12, 3, 18, 14, tzinfo=timezone.utc)  # 11:59 PM Nepal
    after = datetime(2026, 12, 3, 18, 16, tzinfo=timezone.utc)   # 12:01 AM Nepal
    assert current_pin(s, 1, before) != current_pin(s, 1, after)


def test_pin_differs_between_restaurants():
    s = make_settings()
    assert current_pin(s, 1, NOW) != current_pin(s, 2, NOW)


def test_pin_differs_between_secrets():
    assert current_pin(make_settings(pin_secret="one"), 1, NOW) != \
           current_pin(make_settings(pin_secret="two"), 1, NOW)


def test_correct_pin_verifies():
    s = make_settings()
    assert verify_pin(s, 1, current_pin(s, 1, NOW), NOW) is True


def test_pin_with_spaces_verifies():
    s = make_settings()
    assert verify_pin(s, 1, f"  {current_pin(s, 1, NOW)} ", NOW) is True


def test_wrong_pin_is_refused():
    s = make_settings()
    wrong = f"{(int(current_pin(s, 1, NOW)) + 1) % 1_000_000:06d}"
    assert verify_pin(s, 1, wrong, NOW) is False


@pytest.mark.parametrize("submitted", ["", " ", "12345", "1234567", "abcdef", "١٢٣٤٥٦", None])
def test_badly_formatted_pin_is_refused(submitted):
    assert verify_pin(make_settings(), 1, submitted, NOW) is False


def test_yesterdays_pin_is_refused():
    s = make_settings()
    yesterday = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    assert verify_pin(s, 1, current_pin(s, 1, yesterday), NOW) is False


def test_expiry_is_midnight_nepal_time():
    expires = pin_expires_at(make_settings(), NOW)
    assert expires == datetime(2026, 12, 3, 18, 15, tzinfo=timezone.utc)


def test_expiry_with_twelve_hour_pin():
    early = datetime(2026, 12, 3, 3, 0, tzinfo=timezone.utc)     # 8:45 AM Nepal
    expires = pin_expires_at(make_settings(pin_valid_hours=12), early)
    assert expires == datetime(2026, 12, 3, 6, 15, tzinfo=timezone.utc)   # noon Nepal