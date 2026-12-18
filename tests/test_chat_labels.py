"""Chat speaks in shop names and plant time, and resolves the shell's shop by name."""
from datetime import datetime

from rca import chat as C


def test_shop_name_wins_over_shell_id():
    assert C._ctx_shop({"shop_id": 30, "shop_name": "MC-GP5"}, {}) == 7       # dev shell id 30, real shop MC-GP5
    assert C._ctx_shop({"shop_id": 30, "shop_name": "mc gp5"}, {}) == 7
    assert C._ctx_shop({"shop_id": 17}, {}) == 17                              # no name: keep the id


def test_shop_label_is_a_name():
    assert C._shop_label({"shop_id": 7}, {}) == "MC-GP5"
    assert C._shop_label({"shop_id": 99999, "shop_name": "Test shop"}, {}) == "Test shop"


def test_plant_time_words():
    assert C._ist(datetime(2026, 12, 17, 16, 24)) == "17 Dec, 9:54 pm"
    assert C._span_words(1) == "the last 24 hours" and C._span_words(7) == "the last 7 days"
