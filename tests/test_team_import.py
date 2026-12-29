from datetime import UTC, datetime

import pytest

from fplcore.models import ChipUsed, ChipWindow, EntryHistoryRow
from fplcore.team_import import (
    chips_available_this_half,
    derive_free_transfers,
    estimate_selling_price,
)

FREE_HITS = [
    ChipWindow(name="freehit", number=1, start_event=2, stop_event=19),
    ChipWindow(name="freehit", number=2, start_event=20, stop_event=38),
]


def _free_hits_left(current_event: int, *used_in: int) -> list[int]:
    """The first gameweek of each Free Hit still offered."""
    used = [ChipUsed(name="freehit", event=event, time=datetime.now(UTC)) for event in used_in]
    return [chip["start_event"] for chip in chips_available_this_half(FREE_HITS, used, current_event)]


def test_free_transfers_sample_entry_gw7() -> None:
    history = [
        EntryHistoryRow(event=1, event_transfers=0, event_transfers_cost=0),
        EntryHistoryRow(event=2, event_transfers=1, event_transfers_cost=0),
        EntryHistoryRow(event=3, event_transfers=1, event_transfers_cost=0),
        EntryHistoryRow(event=4, event_transfers=1, event_transfers_cost=0),
        EntryHistoryRow(event=5, event_transfers=1, event_transfers_cost=0),
        EntryHistoryRow(event=6, event_transfers=2, event_transfers_cost=4),
    ]
    ft = derive_free_transfers(history, [], next_event=7)
    assert ft == 1


def test_wildcard_does_not_consume_ft() -> None:
    history = [
        EntryHistoryRow(event=1, event_transfers=0, event_transfers_cost=0),
        EntryHistoryRow(event=2, event_transfers=8, event_transfers_cost=0),
    ]
    chips = [ChipUsed(name="wildcard", event=2, time=datetime.now(UTC))]
    ft = derive_free_transfers(history, chips, next_event=3)
    assert ft == 1


def test_selling_price_half_of_rise() -> None:
    assert estimate_selling_price(player_id=1, now_cost=110, cost_change_start=10, transfers=[]) == 105
    assert estimate_selling_price(player_id=1, now_cost=90, cost_change_start=-10, transfers=[]) == 90


@pytest.mark.parametrize("current_event", [20, 25])
def test_a_chip_used_in_the_first_half_is_available_in_the_second(current_event: int) -> None:
    assert _free_hits_left(current_event, 10) == [20]


def test_a_chip_used_in_this_half_is_not_available() -> None:
    assert _free_hits_left(12, 10) == []
    assert _free_hits_left(25, 10, 22) == []
    # The gameweek that has just started counts too.
    assert _free_hits_left(10, 10) == []
    assert _free_hits_left(20, 20) == []


def test_chips_are_the_ones_for_the_next_deadline() -> None:
    assert _free_hits_left(18) == [2]
    assert _free_hits_left(19) == [20]
    assert _free_hits_left(19, 19) == [20]
    # GW 1 has no Free Hit, but the next deadline does.
    assert _free_hits_left(1) == [2]
    assert _free_hits_left(38) == []
