"""Slow reference for valid traces: sort all live orders for each incoming order.

No heap, price-level queues, or production matching helpers are used.
"""

from copy import deepcopy
from itertools import groupby


class SlowBook:
    def __init__(self):
        self.orders = []
        self.trades = []
        self.sequence = 0

    def apply(self, event):
        self.sequence += 1
        if event["kind"] in ("cancel", "reduce"):
            order = next(o for o in self.orders if o["id"] == event["id"])
            target = event.get("quantity", 0)
            order["canceled"] += order["remaining"] - target
            order["remaining"] = target
            return
        order = {"id": event["id"], "side": event["side"], "price": event.get("price"),
                 "original": event["quantity"], "remaining": event["quantity"], "filled": 0,
                 "canceled": 0, "notional": 0, "priority": self.sequence}
        passive = [o for o in self.orders if o["remaining"] and o["side"] != order["side"]]
        passive.sort(key=lambda o: (o["price"] if order["side"] == "buy" else -o["price"], o["priority"]))
        for maker in passive:
            if order["remaining"] == 0:
                break
            if order["price"] is not None:
                crosses = maker["price"] <= order["price"] if order["side"] == "buy" else maker["price"] >= order["price"]
                if not crosses:
                    break
            amount = min(maker["remaining"], order["remaining"])
            maker["remaining"] -= amount
            maker["filled"] += amount
            maker["notional"] += amount * maker["price"]
            order["remaining"] -= amount
            order["filled"] += amount
            order["notional"] += amount * maker["price"]
            self.trades.append({"trade_id": len(self.trades) + 1, "event_sequence": self.sequence,
                                "maker": maker["id"], "taker": order["id"],
                                "price": maker["price"], "quantity": amount})
        if event["kind"] == "market" or event.get("tif") == "IOC":
            order["canceled"] = order["remaining"]
            order["remaining"] = 0
        self.orders.append(order)

    def snapshot(self):
        state = {"sequence": self.sequence, "orders": deepcopy(self.orders), "trades": deepcopy(self.trades)}
        for side, label in [("buy", "bids"), ("sell", "asks")]:
            live = sorted((o for o in self.orders if o["side"] == side and o["remaining"]),
                          key=lambda o: (-o["price"] if side == "buy" else o["price"], o["priority"]))
            levels = []
            for price, orders in groupby(live, key=lambda o: o["price"]):
                orders = list(orders)
                levels.append({"price": price, "quantity": sum(o["remaining"] for o in orders),
                               "orders": [o["id"] for o in orders]})
            state[label] = levels
        return state
