"""Cash in a model book, stated explicitly.

A book can hold cash. The portal's v1 API returns the stock `positions` plus a separate
`cash_allocation` field: cash is never a position row. It must not be invented as a ticker
either, because `CASH` is a real listed ticker. So every tool shows cash as its own line
next to the stocks, and stock weights are never rescaled to 100%: a book that is 82.9% in
stocks says 82.9%, and the other 17.1% is cash.

An older portal, and the public delayed book until the portal populates it, sends
`cash_allocation` as null. Then the cash is derived as `max(0, 1 - sum(weights))` and
labelled `derived`, so a reader can tell a published figure from our arithmetic.
"""

from typing import Any

# Below this a remainder is rounding in the published weights, not a cash holding: a book
# of 45 weights each rounded to 4 decimals can miss 1.0 by a few basis points either way.
CASH_EPSILON = 5e-4

SOURCE_PORTAL = "portal"
SOURCE_DERIVED = "derived"


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def weight_unit(positions: list[dict[str, Any]]) -> float:
    """1.0 when weights are fractions (the portal's convention), 100.0 if they are percentages."""
    weights = [p["weight"] for p in positions if _num(p.get("weight"))]
    return 100.0 if weights and (max(weights) > 1.5 or sum(weights) > 1.5) else 1.0


def book_cash(positions: list[dict[str, Any]], cash_allocation: Any = None) -> dict[str, Any]:
    """The cash and invested share of a book, on the same scale as its weights.

    Returns `cash_allocation`, `invested` (the stock weights summed, as published),
    `cash_source` (`portal` when the portal sent the figure, `derived` when it was computed
    here) and `has_cash` (false when the remainder is only rounding).
    """
    unit = weight_unit(positions)
    invested = sum(p["weight"] for p in positions if _num(p.get("weight")))
    if _num(cash_allocation):
        cash = float(cash_allocation)
        # The portal sends cash as a fraction; follow the weights if they are percentages.
        if unit == 100.0 and cash <= 1.0:
            cash *= 100.0
        source = SOURCE_PORTAL
    else:
        cash = max(0.0, unit - invested)
        source = SOURCE_DERIVED
    cash = max(0.0, cash)
    return {
        "cash_allocation": round(cash, 6),
        "invested": round(invested, 6),
        "cash_source": source,
        "has_cash": cash >= CASH_EPSILON * unit,
    }


def cash_sentence(cash: dict[str, Any], unit: float = 1.0) -> str:
    """One line a model can repeat, e.g. "Stocks 82.9%, cash 17.1%."; `unit` is `weight_unit`."""
    scale = 100.0 / unit
    stocks = f"Stocks {cash['invested'] * scale:.1f}%"
    if not cash["has_cash"]:
        return f"{stocks}, no cash."
    label = " (derived as 100% minus the stock weights)" if cash["cash_source"] == SOURCE_DERIVED else ""
    return f"{stocks}, cash {cash['cash_allocation'] * scale:.1f}%{label}."


def with_cash_sector(sectors: dict[str, Any], cash: dict[str, Any]) -> dict[str, Any]:
    """Add a `Cash` line to a `metrics.sector_mix` result, so the shares sum to the whole book.

    The dominant sector and the effective number of sectors stay stock-only: cash is not a
    sector, and counting it would make a cash-heavy book look more diversified.
    """
    rows = list(sectors.get("sectors") or [])
    if cash["has_cash"]:
        rows.append({"sector": "Cash", "weight": cash["cash_allocation"], "is_cash": True})
    return {**sectors, "sectors": rows, "total": round(sum(r["weight"] for r in rows), 6)}


def rebalance_cash(
    result: dict[str, Any],
    target_positions: list[dict[str, Any]] | None = None,
    target_cash_allocation: Any = None,
) -> dict[str, Any] | None:
    """The cash line of a rebalance target: the model's cash weight and the amount it implies.

    The portal's `/rebalance` result lists stock orders only, so after aligning, the residual
    cash is implicit. The portal may add the line itself (additive fields); when it does, its
    figures are used. Otherwise the target weight comes from the target book (portal
    `cash_allocation`, else derived) and the amount is the holdings value times that weight -
    the total value minus the invested target. Weights here are percentages, matching the
    order rows' `target_weight_pct`. Returns None when there is no target book to derive from.
    """
    raw_value = result.get("portfolio_value")
    value: float | None = float(raw_value) if isinstance(raw_value, (int, float)) else None
    raw_line = result.get("cash")
    portal_line: dict[str, Any] = raw_line if isinstance(raw_line, dict) else {}

    def first_number(*candidates: Any) -> float | None:
        return next((float(v) for v in candidates if _num(v)), None)

    weight_pct = first_number(portal_line.get("target_weight_pct"), result.get("cash_target_weight_pct"))
    amount = first_number(portal_line.get("target_value"), result.get("cash_target_value"))
    if weight_pct is None and amount is not None and value:
        weight_pct = amount / value * 100.0
    if weight_pct is not None:
        if amount is None and value is not None:
            amount = value * weight_pct / 100.0
        return {
            "label": "Cash",
            "target_weight_pct": round(weight_pct, 4),
            "target_value": round(amount, 2) if amount is not None else None,
            "cash_source": SOURCE_PORTAL,
        }

    if target_positions is None:
        return None
    cash = book_cash(target_positions, target_cash_allocation)
    unit = weight_unit(target_positions)
    weight_pct = cash["cash_allocation"] * (100.0 / unit)
    return {
        "label": "Cash",
        "target_weight_pct": round(weight_pct, 4),
        "target_value": round(value * weight_pct / 100.0, 2) if value is not None else None,
        "cash_source": cash["cash_source"],
    }
