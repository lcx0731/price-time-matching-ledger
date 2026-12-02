from copy import deepcopy
import json

import pytest

from matching_ledger import OrderBook, replay
from matching_ledger.demo import limit, market


def test_price_priority_then_fifo_and_resting_price_execution():
    book = replay([limit("Expensive", "sell", 103, 2), limit("First", "sell", 101, 3),
                   limit("Second", "sell", 101, 4)])
    result = book.apply(limit("Buyer", "buy", 105, 8, "IOC"))
    assert [(t["maker"], t["price"], t["quantity"]) for t in result["trades"]] == [
        ("First", 101, 3), ("Second", 101, 4), ("Expensive", 103, 1)]
    assert result["order"]["notional"] == 810
    assert book.snapshot()["asks"] == [{"price": 103, "quantity": 1, "orders": ["Expensive"]}]
    book.audit()


def test_sell_sweeps_highest_bid_first():
    book = replay([limit("Low", "buy", 98, 5), limit("High", "buy", 100, 2)])
    result = book.apply(limit("Seller", "sell", 99, 3, "IOC"))
    assert [(t["maker"], t["price"], t["quantity"]) for t in result["trades"]] == [("High", 100, 2)]
    assert result["order"]["canceled"] == 1
    book.audit()


@pytest.mark.parametrize("tif,remaining,canceled", [("GTC", 3, 0), ("IOC", 0, 3)])
def test_limit_protection_and_remainder_policy(tif, remaining, canceled):
    book = replay([limit("Best", "sell", 101, 7), limit("Higher", "sell", 103, 5)])
    result = book.apply(limit("Incoming", "buy", 101, 10, tif))
    assert result["order"]["filled"] == 7
    assert result["order"]["remaining"] == remaining
    assert result["order"]["canceled"] == canceled
    book.audit()


def test_market_order_never_rests_even_on_empty_or_insufficient_book():
    book = OrderBook()
    assert book.apply(market("Empty", "buy", 7))["order"]["canceled"] == 7
    book.apply(limit("Offer", "sell", 100, 2))
    order = book.apply(market("Partial", "buy", 5))["order"]
    assert (order["filled"], order["canceled"], order["remaining"]) == (2, 3, 0)
    assert book.snapshot()["bids"] == book.snapshot()["asks"] == []
    book.audit()


def test_reduce_retains_priority_but_cancel_replace_loses_it():
    start = [limit("First", "sell", 101, 5), limit("Second", "sell", 101, 5)]
    reduced = replay(start + [{"kind": "reduce", "id": "First", "quantity": 3}])
    trades = reduced.apply(market("Buy", "buy", 4))["trades"]
    assert [(t["maker"], t["quantity"]) for t in trades] == [("First", 3), ("Second", 1)]
    replaced = replay(start + [{"kind": "cancel", "id": "First"}, limit("NewFirst", "sell", 101, 3)])
    assert replaced.apply(market("Buy", "buy", 4))["trades"][0]["maker"] == "Second"
    reduced.audit()
    replaced.audit()


def test_stale_price_levels_and_canceled_queue_entries_do_not_trade():
    book = replay([limit("Gone", "buy", 100, 2), {"kind": "cancel", "id": "Gone"},
                   limit("Live", "buy", 100, 3), limit("Lower", "buy", 99, 1)])
    trades = book.apply(market("Sell", "sell", 5))["trades"]
    assert [t["maker"] for t in trades] == ["Live", "Lower"]
    book.apply(limit("New", "buy", 100, 1))
    assert book.apply(market("Again", "sell", 1))["trades"][0]["maker"] == "New"
    book.audit()


def test_partially_filled_taker_can_later_become_maker():
    book = replay([limit("Ask", "sell", 100, 2), limit("Buy", "buy", 101, 5)])
    assert book.snapshot()["bids"][0]["quantity"] == 3
    book.apply(market("Sell", "sell", 1))
    order = next(o for o in book.snapshot()["orders"] if o["id"] == "Buy")
    assert (order["filled"], order["remaining"], order["notional"]) == (3, 2, 301)
    assert book.audit()["executed_trade_quantity"] == 3


@pytest.mark.parametrize("event", [
    {"kind": "cancel", "id": "Missing"}, {"kind": "reduce", "id": "Live", "quantity": 5},
    {"kind": "reduce", "id": "Live", "quantity": 0},
    limit("Live", "sell", 101, 1), limit("Bad", "buy", 0, 1),
    limit("Bad", "buy", 101, True), limit("Bad", "buy", 101.0, 1),
    limit("Bad", "other", 101, 1), limit("Bad", "buy", 101, 1, "FOK"),
    market("spaces are invalid", "buy", 1), {**market("Bad", "buy", 1), "price": 100},
    {"kind": "unknown", "id": "Bad"}, market("Bad", "buy", 10**9 + 1),
])
def test_rejected_events_leave_state_and_log_unchanged(event):
    book = replay([limit("Live", "sell", 101, 5)])
    before = deepcopy(book.snapshot()), book.events
    with pytest.raises(ValueError):
        book.apply(event)
    assert (book.snapshot(), book.events) == before


def test_ids_are_not_reusable_after_completion_or_cancellation():
    book = replay([market("Done", "buy", 1), limit("Gone", "sell", 101, 1),
                   {"kind": "cancel", "id": "Gone"}])
    for order_id in ["Done", "Gone"]:
        with pytest.raises(ValueError):
            book.apply(market(order_id, "buy", 1))
        with pytest.raises(ValueError):
            book.apply({"kind": "cancel", "id": order_id})


def test_capacity_rejection_is_nonmutating():
    for kwargs in [{"max_orders": 1}, {"max_events": 1}]:
        book = OrderBook(**kwargs)
        book.apply(market("First", "buy", 1))
        state = book.snapshot()
        with pytest.raises(ValueError):
            book.apply(market("Second", "buy", 1))
        assert book.snapshot() == state


def test_snapshot_and_event_copies_cannot_mutate_internal_state():
    book = replay([limit("First", "buy", 99, 3)])
    state = book.snapshot()
    state["orders"][0]["remaining"] = 999
    state["bids"][0]["orders"].clear()
    book.events[0]["price"] = 1
    assert book.snapshot()["orders"][0]["remaining"] == 3
    assert book.events[0]["price"] == 99
    assert replay(json.loads(json.dumps(book.events))).snapshot() == book.snapshot()
    book.audit()
