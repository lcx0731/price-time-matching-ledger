from itertools import product
import json
from random import Random

from matching_ledger import OrderBook, replay
from matching_ledger.demo import limit, market
from reference import SlowBook


def compare_trace(events):
    book, reference = OrderBook(), SlowBook()
    for event in events:
        book.apply(event)
        reference.apply(event)
        assert book.snapshot() == reference.snapshot()
        book.audit()
    return book


def test_all_short_limit_order_traces_against_sorting_reference():
    choices = list(product(["buy", "sell"], [99, 100], [1, 2]))
    for trace in product(choices, repeat=3):
        compare_trace([limit(f"Order{i}", side, price, qty) for i, (side, price, qty) in enumerate(trace)])


def test_seeded_mixed_trace_matches_reference_after_every_event():
    rng = Random(1729)
    book, reference = OrderBook(), SlowBook()
    for step in range(1000):
        active = [o for o in reference.orders if o["remaining"]]
        action = rng.random()
        if action < 0.2 and active:
            selected = rng.choice(active)
            if action < 0.1 or selected["remaining"] == 1:
                event = {"kind": "cancel", "id": selected["id"]}
            else:
                event = {"kind": "reduce", "id": selected["id"],
                         "quantity": rng.randrange(1, selected["remaining"])}
        elif action < 0.4:
            event = market(f"Order{step}", rng.choice(["buy", "sell"]), rng.randrange(1, 9))
        else:
            event = limit(f"Order{step}", rng.choice(["buy", "sell"]), rng.randrange(97, 105),
                          rng.randrange(1, 9), rng.choice(["GTC", "IOC"]))
        book.apply(event)
        reference.apply(event)
        assert book.snapshot() == reference.snapshot()
        book.audit()
    assert replay(json.loads(json.dumps(book.events))).snapshot() == reference.snapshot()


def test_integer_unit_rescaling_preserves_allocation():
    events = [limit("S1", "sell", 101, 5), limit("S2", "sell", 101, 3),
              {"kind": "reduce", "id": "S1", "quantity": 2}, market("Buy", "buy", 4)]
    original = compare_trace(events)
    scaled_events = [{key: value * (10 if key == "price" else 3) if key in ("price", "quantity") else value
                      for key, value in event.items()} for event in events]
    scaled = compare_trace(scaled_events)
    for left, right in zip(original.snapshot()["trades"], scaled.snapshot()["trades"]):
        assert (left["maker"], left["taker"]) == (right["maker"], right["taker"])
        assert right["quantity"] == left["quantity"] * 3
        assert right["price"] == left["price"] * 10
    assert scaled.audit()["buy_notional"] == original.audit()["buy_notional"] * 30
