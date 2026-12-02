"""A single-instrument, integer-tick/lot, displayed-liquidity FIFO state machine."""

from collections import deque
from dataclasses import asdict, dataclass
import heapq
import re


@dataclass
class _Order:
    id: str
    side: str
    price: int | None
    original: int
    remaining: int
    filled: int
    canceled: int
    notional: int
    priority: int


@dataclass(frozen=True)
class _Trade:
    trade_id: int
    event_sequence: int
    maker: str
    taker: str
    price: int
    quantity: int


def _positive_integer(value, name, maximum=10**9):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer in 1..{maximum}")


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


class OrderBook:
    """Serialized commands define arrival order; state is in memory only.

    limit: id, side, price, quantity, tif ('GTC' or 'IOC')
    market: id, side, quantity (always IOC)
    cancel: id (all live remainder)
    reduce: id, quantity (new live remainder; retains priority)

    Every command also has a 'kind' field. IDs are single-use for this book.
    Normal validation failures leave state and accepted-event sequence unchanged.
    """

    def __init__(self, *, max_orders=10000, max_events=50000):
        _positive_integer(max_orders, "max_orders", 10000)
        _positive_integer(max_events, "max_events", 50000)
        self._max_orders = max_orders
        self._max_events = max_events
        self._orders: dict[str, _Order] = {}
        self._levels = {"buy": {}, "sell": {}}
        self._heaps = {"buy": [], "sell": []}
        self._trades: list[_Trade] = []
        self._events: list[dict] = []

    @property
    def events(self):
        return tuple(dict(event) for event in self._events)

    def _validate(self, event):
        schemas = {"limit": {"kind", "id", "side", "price", "quantity", "tif"},
                   "market": {"kind", "id", "side", "quantity"},
                   "cancel": {"kind", "id"}, "reduce": {"kind", "id", "quantity"}}
        if type(event) is not dict or type(event.get("kind")) is not str or event["kind"] not in schemas:
            raise ValueError("unknown command kind")
        kind = event["kind"]
        if set(event) != schemas[kind]:
            raise ValueError("command fields do not match the schema")
        if type(event["id"]) is not str or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", event["id"]) is None:
            raise ValueError("id must be 1..32 ASCII identifier characters, starting with a letter")
        if len(self._events) >= self._max_events:
            raise ValueError("accepted-event capacity reached")
        if kind in ("limit", "market"):
            if type(event["side"]) is not str or event["side"] not in ("buy", "sell"):
                raise ValueError("side must be buy or sell")
            _positive_integer(event["quantity"], "quantity")
            if event["id"] in self._orders:
                raise ValueError("order id has already been used")
            if len(self._orders) >= self._max_orders:
                raise ValueError("order capacity reached")
            if kind == "limit":
                _positive_integer(event["price"], "price")
                if type(event["tif"]) is not str or event["tif"] not in ("GTC", "IOC"):
                    raise ValueError("tif must be GTC or IOC")
        else:
            if event["id"] not in self._orders or not self._orders[event["id"]].remaining:
                raise ValueError("order is not live")
            if kind == "reduce":
                _positive_integer(event["quantity"], "quantity")
                if event["quantity"] >= self._orders[event["id"]].remaining:
                    raise ValueError("reduction must strictly decrease the live remainder")

    def _best(self, side):
        heap = self._heaps[side]
        levels = self._levels[side]
        while heap:
            price = -heap[0] if side == "buy" else heap[0]
            queue = levels[price]
            while queue and self._orders[queue[0]].remaining == 0:
                queue.popleft()
            if queue:
                return self._orders[queue[0]]
            heapq.heappop(heap)
            del levels[price]
        return None

    def _rest(self, order):
        levels = self._levels[order.side]
        if order.price not in levels:
            levels[order.price] = deque()
            heapq.heappush(self._heaps[order.side], -order.price if order.side == "buy" else order.price)
        levels[order.price].append(order.id)

    def apply(self, event):
        """Accept one command and return copied execution and order records."""
        self._validate(event)  # all expected input/state rejections precede mutation
        event = dict(event)
        sequence = len(self._events) + 1
        start = len(self._trades)
        kind = event["kind"]
        if kind in ("cancel", "reduce"):
            order = self._orders[event["id"]]
            remaining = event["quantity"] if kind == "reduce" else 0
            order.canceled += order.remaining - remaining
            order.remaining = remaining
        else:
            order = _Order(event["id"], event["side"], event.get("price"),
                           event["quantity"], event["quantity"], 0, 0, 0, sequence)
            self._orders[order.id] = order
            opposite = "sell" if order.side == "buy" else "buy"
            while order.remaining:
                maker = self._best(opposite)
                if maker is None:
                    break
                if order.price is not None:
                    if order.side == "buy" and maker.price > order.price:
                        break
                    if order.side == "sell" and maker.price < order.price:
                        break
                quantity = min(order.remaining, maker.remaining)
                for participant in (maker, order):
                    participant.remaining -= quantity
                    participant.filled += quantity
                    participant.notional += quantity * maker.price
                self._trades.append(_Trade(len(self._trades) + 1, sequence, maker.id,
                                           order.id, maker.price, quantity))
            if order.remaining:
                if kind == "limit" and event["tif"] == "GTC":
                    self._rest(order)
                else:
                    order.canceled += order.remaining
                    order.remaining = 0
        self._events.append(event)
        return {"sequence": sequence, "trades": [asdict(t) for t in self._trades[start:]],
                "order": asdict(order)}

    def snapshot(self):
        """Copied semantic state, excluding inactive queue entries and heap internals."""
        result = {"sequence": len(self._events), "orders": [asdict(o) for o in self._orders.values()],
                  "trades": [asdict(t) for t in self._trades]}
        for side, label in (("buy", "bids"), ("sell", "asks")):
            depth = []
            for price in sorted(self._levels[side], reverse=(side == "buy")):
                ids = [i for i in self._levels[side][price] if self._orders[i].remaining]
                if ids:
                    depth.append({"price": price, "quantity": sum(self._orders[i].remaining for i in ids),
                                  "orders": ids})
            result[label] = depth
        return result

    def audit(self):
        """Check ledger conservation, fill attribution, queue membership, and book spread."""
        executions = {i: 0 for i in self._orders}
        notionals = {i: 0 for i in self._orders}
        for trade in self._trades:
            maker, taker = self._orders[trade.maker], self._orders[trade.taker]
            _require(maker.side != taker.side and maker.priority < taker.priority, "invalid counterparties")
            _require(trade.price == maker.price and trade.quantity > 0, "invalid execution terms")
            for order in (maker, taker):
                if order.price is not None:
                    _require(trade.price <= order.price if order.side == "buy" else trade.price >= order.price,
                             "execution violates a limit")
                executions[order.id] += trade.quantity
                notionals[order.id] += trade.price * trade.quantity
        for order in self._orders.values():
            _require(order.original == order.filled + order.canceled + order.remaining, "order quantity not conserved")
            _require(min(order.filled, order.canceled, order.remaining) >= 0, "negative quantity")
            _require(executions[order.id] == order.filled and notionals[order.id] == order.notional,
                     "trade attribution differs from order ledger")
        active = []
        for side, levels in self._levels.items():
            for price, queue in levels.items():
                orders = [self._orders[i] for i in queue if self._orders[i].remaining]
                _require(all(o.side == side and o.price == price for o in orders), "wrong queue")
                priorities = [o.priority for o in orders]
                _require(priorities == sorted(priorities), "FIFO queue is out of order")
                active.extend(o.id for o in orders)
        expected = {o.id for o in self._orders.values() if o.remaining}
        _require(len(active) == len(set(active)) and set(active) == expected, "active queue membership mismatch")
        state = self.snapshot()
        if state["bids"] and state["asks"]:
            _require(state["bids"][0]["price"] < state["asks"][0]["price"], "crossed resting book")
        submitted = sum(o.original for o in self._orders.values())
        filled = sum(t.quantity for t in self._trades)
        canceled = sum(o.canceled for o in self._orders.values())
        remaining = sum(o.remaining for o in self._orders.values())
        buy_notional = sum(o.notional for o in self._orders.values() if o.side == "buy")
        sell_notional = sum(o.notional for o in self._orders.values() if o.side == "sell")
        _require(submitted == 2 * filled + canceled + remaining, "global quantity not conserved")
        _require(buy_notional == sell_notional, "buyer/seller notional mismatch")
        return {"submitted_quantity": submitted, "executed_trade_quantity": filled,
                "canceled_quantity": canceled, "resting_quantity": remaining,
                "buy_notional": buy_notional, "sell_notional": sell_notional,
                "accepted_events": len(self._events), "trade_count": len(self._trades)}


def replay(events):
    """Rebuild a default-capacity book from accepted commands in arrival order."""
    book = OrderBook()
    for event in events:
        book.apply(event)
    return book
