"""Synthetic execution-policy and queue-priority examples; educational only."""

import argparse
from fractions import Fraction
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from .book import OrderBook, replay


def limit(order_id, side, price, quantity, tif="GTC"):
    return {"kind": "limit", "id": order_id, "side": side, "price": price,
            "quantity": quantity, "tif": tif}


def market(order_id, side, quantity):
    return {"kind": "market", "id": order_id, "side": side, "quantity": quantity}


def _run(events):
    book = OrderBook()
    for event in events:
        book.apply(event)
        book.audit()
    encoded = json.dumps(book.events, sort_keys=True)
    restored = replay(json.loads(encoded))
    assert restored.snapshot() == book.snapshot()
    assert restored.audit() == book.audit()
    return book


def run(output: Path):
    output.mkdir(parents=True, exist_ok=True)
    initial = [limit("S1", "sell", 101, 3), limit("S2", "sell", 101, 4),
               limit("S3", "sell", 103, 5), limit("B1", "buy", 99, 2)]
    initial_state = _run(initial).snapshot()
    policies = {"Market IOC": market("Q", "buy", 10),
                "Limit IOC 101": limit("Q", "buy", 101, 10, "IOC"),
                "Limit GTC 101": limit("Q", "buy", 101, 10, "GTC")}
    policy_results = {}
    for name, command in policies.items():
        book = _run(initial + [command])
        state = book.snapshot()
        incoming = next(o for o in state["orders"] if o["id"] == "Q")
        policy_results[name] = {"incoming_order": incoming,
            "filled_vwap_ticks": str(Fraction(incoming["notional"], incoming["filled"])),
            "ledger": book.audit(), "events": book.events, "final_state": state}
    before_edit = [limit("First", "sell", 101, 5), limit("Second", "sell", 101, 5)]
    edits = {"Reduce in place": ([{"kind": "reduce", "id": "First", "quantity": 3}], "First"),
             "Cancel and replace": ([{"kind": "cancel", "id": "First"},
                                     limit("Replacement", "sell", 101, 3)], "Replacement")}
    edit_results = {}
    for name, (commands, edited_id) in edits.items():
        book = _run(before_edit + commands + [market("Buy", "buy", 4)])
        state = book.snapshot()
        orders = {o["id"]: o for o in state["orders"]}
        edit_results[name] = {"edited_order_filled": orders[edited_id]["filled"],
            "second_order_filled": orders["Second"]["filled"], "ledger": book.audit(),
            "events": book.events, "final_state": state}
    report = {"data": "deterministic synthetic orders; integer price ticks and quantity lots",
              "purpose": "education only; not investment advice",
              "initial_state": initial_state, "execution_policies": policy_results,
              "queue_edits": edit_results,
              "all_scenarios_passed_per_event_audit_and_json_replay": True}
    (output / "metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    _plot(output, report)
    return report


def _plot(output, report):
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    fig, axes = plt.subplots(1, 3, figsize=(14, 4.8), layout="constrained")
    ax = axes[0]
    asks = report["initial_state"]["asks"]
    bars = ax.bar([str(level["price"]) for level in asks], [level["quantity"] for level in asks],
                  width=0.55, color="#9b7182")
    ax.bar_label(bars, padding=4)
    ax.set(title="A  |  Initial ask-side liquidity", xlabel="Price (ticks)", ylabel="Resting quantity (lots)", ylim=(0, 10.5))
    ax.text(0.5, 0.89, "Buy request: 10 lots", transform=ax.transAxes, ha="center", color="#485967")
    ax = axes[1]
    names = list(report["execution_policies"])
    short = ["Market\nIOC", "Limit 101\nIOC", "Limit 101\nGTC"]
    bottom = [0] * len(names)
    for field, label, color in [("filled", "Executed", "#237f77"),
                                 ("canceled", "Canceled remainder", "#bc8a43"),
                                 ("remaining", "Resting remainder", "#91a6b5")]:
        values = [report["execution_policies"][name]["incoming_order"][field] for name in names]
        bars = ax.bar(short, values, bottom=bottom, label=label, color=color, width=0.62)
        ax.bar_label(bars, labels=[str(v) if v else "" for v in values], label_type="center", color="white")
        bottom = [a + b for a, b in zip(bottom, values)]
    ax.set(title="B  |  Fill quantity and remainder", ylabel="Incoming quantity (lots)", ylim=(0, 13.5))
    ax.legend(frameon=False, fontsize=8.5, loc="upper center")
    ax = axes[2]
    names = list(report["queue_edits"])
    own = [report["queue_edits"][name]["edited_order_filled"] for name in names]
    other = [report["queue_edits"][name]["second_order_filled"] for name in names]
    x = ["Reduce\nin place", "Cancel and\nreplace"]
    bars = ax.bar(x, own, color="#237f77", label="Edited order", width=0.58)
    ax.bar_label(bars, labels=[str(v) if v else "" for v in own], label_type="center", color="white")
    bars = ax.bar(x, other, bottom=own, color="#91a6b5", label="Other resting order", width=0.58)
    ax.bar_label(bars, label_type="center", color="white")
    ax.set(title="C  |  Same price and size, different queue", ylabel="Filled by a 4-lot buy (lots)", ylim=(0, 5.8))
    ax.legend(frameon=False, fontsize=9, loc="upper center")
    for ax in axes:
        ax.grid(axis="y", alpha=0.16)
        ax.set_axisbelow(True)
    fig.suptitle("Price-time matching is an accounting state machine\nSynthetic orders • serialized arrival • educational use, not investment advice", fontsize=14)
    fig.savefig(output / "matching_audit.png", dpi=170)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    report = run(parser.parse_args().output)
    print(json.dumps({"policies": {name: {"filled": data["incoming_order"]["filled"],
                      "canceled": data["incoming_order"]["canceled"],
                      "resting": data["incoming_order"]["remaining"], "vwap": data["filled_vwap_ticks"]}
                     for name, data in report["execution_policies"].items()},
                      "queue_edits": {name: {k: data[k] for k in ("edited_order_filled", "second_order_filled")}
                                      for name, data in report["queue_edits"].items()}}, indent=2))


if __name__ == "__main__":
    main()
