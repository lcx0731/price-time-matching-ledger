# Price-time matching ledger

A small, deterministic limit order book with FIFO queues, exact integer
accounting, and replayable commands. It demonstrates how execution policies
and queue changes affect fills, then checks the implementation against an
independent sorting-based reference.

**Educational use only; not investment advice.** All orders are synthetic.
There is no exchange connection, live market data, account, or trading strategy.

![Synthetic execution and queue-priority examples](results/matching_audit.png)

## Reproduce

From a fresh clone, using Python 3.11 or 3.13:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip install --no-deps .
python -m pip check
python -m pytest -q
matching-audit --output results
```

On Windows activate with `.venv\Scripts\activate`. The book and replay API use
only the standard library. Matplotlib is needed for the demo, and pytest for
the tests. Direct dependencies are pinned in `requirements.txt`; pip resolves
transitive dependencies. Optional `demo` and `test` groups are declared in
`pyproject.toml`.

The installed CLI works outside the repository. It writes `metrics.json` and
`matching_audit.png`, replacing those two files on reruns. No network access is
needed after installation. Metrics are deterministic; image rendering can vary
with fonts and plotting-library versions.

## Defined matching rules

The model has one instrument, displayed orders only, integer price ticks, and
integer quantity lots. Each accepted command runs to completion before the
next command starts. Arrival priority is its position in the accepted command
sequence; wall-clock timestamps are not used.

1. A buy takes the lowest available ask; a sell takes the highest available bid.
2. At the same price, the earliest resting order fills first. Partial fills
   retain the resting order's priority.
3. Each trade executes at the resting maker's price. A limit order never trades
   beyond its limit.
4. GTC limit remainders rest. IOC limit remainders are canceled immediately.
   Market orders are always IOC and never rest, including on an empty book.
5. A reduction sets a smaller **live remaining quantity** and retains priority.
   Removed lots enter the canceled ledger. Changing price or increasing size
   requires canceling and submitting a new ID; the replacement receives a new
   priority. These are two separate commands, not an atomic replacement.

The basic price/FIFO ordering is described in primary-source explanations from
[CME Group](https://www.cmegroup.com/education/articles-and-reports/overview-what-makes-ags-markets-work)
and [Coinbase Derivatives](https://help.coinbase.com/en/derivatives/features/order-matching).
The rules above define this project's simplified model. They are not a complete
implementation of either venue's order types, amendment rules, or market controls.
The source code and reference matcher were written for this project.

## Observed synthetic results

The execution-policy example starts with asks of 3 and 4 lots at 101 ticks,
then 5 lots at 103, plus a bid of 2 lots at 99. Each policy submits a new
10-lot buy into a fresh copy of that book.

| Incoming policy | Executed | Canceled remainder | Resting remainder | VWAP of executed lots |
| --- | ---: | ---: | ---: | ---: |
| Market IOC | 10 | 0 | 0 | 101.6 |
| Limit IOC at 101 | 7 | 3 | 0 | 101 |
| Limit GTC at 101 | 7 | 0 | 3 | 101 |

The market order consumes the two 101-price orders in arrival order and then
3 lots at 103. Its notional is 1,016 tick-lots, giving exact VWAP `508/5`.
The limit orders stop at their price constraint. Their lower fill price comes
with a smaller executed quantity; this table is a mechanics comparison on one
fixed book, not an execution-quality or profitability claim.

The queue-edit example starts with two 5-lot sell orders at 101. The first
order's remaining size is changed to three, either by reducing in place or by
canceling and submitting a three-lot replacement. A four-lot buy then arrives:

| Edit method | Edited order fills | Other resting order fills |
| --- | ---: | ---: |
| Reduce in place | 3 | 1 |
| Cancel and replace | 0 | 4 |

Immediately before that buy, both scenarios have the same aggregate depth at
101 and the same individual remaining sizes. The queue order differs. This
illustrates why price-level depth alone does not reveal order-level priority.

All five scenarios pass the audit after **every accepted event**, then reproduce
the same final state after JSON serialization and replay of the command trace.
The full events, trades, per-order states, and accounting totals are available
in [metrics.json](results/metrics.json).

## Accounting contract

Each order retains its original submitted quantity. Filled lots, cancellations
(including reductions and IOC drops), and live remainder partition that quantity:

```text
original = filled + canceled + remaining
```

Across the entire book:

```text
sum(original) = 2 * sum(trade.quantity) + sum(canceled) + sum(remaining)
sum(buy_order.notional) = sum(sell_order.notional)
```

The factor of two counts both order sides of every trade. Notional is the exact
integer sum of `price_ticks * quantity_lots`, not a cash balance or settlement
amount. For the market-order example, total submitted quantity is 24,
trade quantity is 10, canceled quantity is zero, and four lots remain:
`24 = 2*10 + 0 + 4`. Buyer and seller notionals are both 1,016.

`audit()` reconstructs each order's fills and notional from the trade ledger,
checks maker/taker sides and arrival ordering, verifies price limits, and checks
nonnegative quantities. It also checks live queue membership, queue ordering,
and a strictly uncrossed resting book. These checks remain active when Python
assert statements are disabled. The sorting reference separately verifies
which maker and price each incoming order selects throughout a trace.

## API and command schema

```python
import json
from matching_ledger import OrderBook, replay

book = OrderBook()
book.apply({"kind": "limit", "id": "Offer", "side": "sell",
            "price": 101, "quantity": 3, "tif": "GTC"})
result = book.apply({"kind": "market", "id": "Buyer", "side": "buy", "quantity": 5})
assert result["order"]["filled"] == 3
assert result["order"]["canceled"] == 2
assert result["trades"][0]["price"] == 101
book.audit()
restored = replay(json.loads(json.dumps(book.events)))
assert restored.snapshot() == book.snapshot()
```

All commands are dictionaries with exactly the following fields:

| `kind` | Required fields in addition to `kind` | Meaning |
| --- | --- | --- |
| `limit` | `id`, `side`, `price`, `quantity`, `tif` | Limit order; `tif` is `GTC` or `IOC` |
| `market` | `id`, `side`, `quantity` | Market IOC order |
| `cancel` | `id` | Cancel the full live remainder |
| `reduce` | `id`, `quantity` | Set a strictly smaller positive live remainder |

For example, reducing an order with five live lots to `quantity=3` cancels two
lots. Use `cancel` to remove all remaining lots. `side` is `buy` or `sell`.
Prices and quantities must be Python integers in `1..1_000_000_000`; booleans,
floats, and unknown fields are rejected. IDs start with an ASCII letter and
contain at most 32 letters, digits, underscores, or hyphens. Every submitted ID
is single-use, including after fill or cancellation.

Validation and expected state errors raise `ValueError` before mutation; rejected
commands do not enter the log or advance the accepted-event sequence. The book
defaults to 10,000 lifetime submitted orders and 50,000 accepted events. Lower
limits may be configured at construction; capacities do not reset when orders
finish. `apply` returns copies of the new trades and the affected order record.
`events` and `snapshot()` return copies rather than mutable internal records.

Replay assumes a complete, correctly ordered accepted-command trace and uses
default capacities. It does not detect a missing command, authenticate a trace,
or persist acknowledgments. A semantic snapshot is for inspection, not a
durable recovery file. This implementation has no crash-safe log, concurrent
writer protocol, or atomic transaction guarantee for unexpected runtime failures.

## Implementation and validation

The matcher uses one price heap per side, a deque at each price, and an ID-indexed
order ledger. Canceled and fully filled queue entries are removed lazily when
visited. Snapshots omit these inactive entries. Price insertion/removal costs
`O(log P)` for P price levels; matching and queue cleanup also visit the fills
and inactive entries encountered. ID lookup, cancellation, and reduction use
dictionary access. Full snapshots and audits scan accumulated history and sort
price levels. Auditing is explicit rather than automatically performed by `apply`.
History is retained in memory within the configured capacities.

The **28 tests** include:

- All 512 three-order traces over two sides, two prices, and two quantities,
  compared after every step against an independent matcher that sorts all live
  orders, with no heap or shared production matching helpers.
- A seeded 1,000-event trace mixing limits, markets, cancellations, and reductions,
  compared against that reference after every event, then replayed from JSON.
- Price priority, FIFO ties, resting-price execution, price protection, insufficient
  liquidity, partial fills, later maker participation, queue edits, stale entries,
  unit rescaling, invalid-input rejection, capacity limits, copy isolation, and
  the installed CLI.

GitHub Actions runs the tests and full demo on Python 3.11 and 3.13. These are
correctness checks and illustrative scenarios; no throughput or latency benchmark
is claimed. There is no hidden liquidity, pro-rata allocation, self-trade prevention,
account ownership, margin, fee model, auction, session expiry, external timestamp
ordering, market-data reconstruction, or real order routing. Missing market
features must be added before considering any more realistic simulation.

All scenario orders are explicit synthetic fixtures in `demo.py`; the randomized
test uses seed 1729. No private files, credentials, personal information, or
application materials are used. Code and generated artifacts are MIT licensed.
