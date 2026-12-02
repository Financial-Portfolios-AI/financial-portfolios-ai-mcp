"""Cash is shown explicitly by every tool and widget, and stock weights are never rescaled.

A book can hold cash (AQA_AGGRESSIVE 2026-12-01: 45 stocks summing to 0.829, 0.171 cash).
The portal sends it as `cash_allocation`, never as a position row, and it must never become
a ticker: CASH is a real one. When the portal leaves `cash_allocation` null (older portal, the
delayed book) it is derived as max(0, 1 - sum of weights) and labelled `derived`.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from financial_portfolios_ai.models import (
    PortfolioSnapshot,
    Position,
    RebalanceOrder,
    RebalanceResult,
)

from financial_portfolios_ai_mcp import cash as cash_lines
from financial_portfolios_ai_mcp.server import mcp_server

ASSETS = Path(__file__).resolve().parent.parent / "src/financial_portfolios_ai_mcp/assets"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _text(result) -> str:
    if hasattr(result, "content") and result.content:
        return result.content[0].text
    return str(result)


def _aggressive(cash_allocation=0.171, delayed=False):
    """45 stocks summing to 0.829, the shape of AQA_AGGRESSIVE on 2026-12-01."""
    sectors = ["Technology", "Industrials", "Health Care"]
    weights = [0.829 / 45] * 45
    return PortfolioSnapshot(
        portfolio_code="AQA_AGGRESSIVE", date="2026-12-01T00:00:00", total_positions=45,
        positions=[Position(ticker=f"T{i:02d}", weight=w, sector=sectors[i % 3]) for i, w in enumerate(weights)],
        cash_allocation=cash_allocation, effective_n=None if delayed else 45.0,
        access="public_delayed" if delayed else "subscribed", delayed=delayed, as_of="2026-12-01",
    )


def _fully_invested():
    return PortfolioSnapshot(
        portfolio_code="AQA_BALANCED", date="2026-12-01T00:00:00", total_positions=4,
        positions=[Position(ticker=t, weight=0.25, sector="Technology") for t in "ABCD"],
        cash_allocation=None, as_of="2026-12-01",
    )


def _client(**returns):
    client = AsyncMock()
    for name, value in returns.items():
        getattr(client, name).return_value = value
    client.__aenter__.return_value = client
    return client


async def _call(module, tool, args, client) -> dict:
    with patch(f"financial_portfolios_ai_mcp.{module}.get_async_client", return_value=client):
        return json.loads(_text(await mcp_server.call_tool(tool, args)))


# --------------------------------------------------------------------------- #
# The helper
# --------------------------------------------------------------------------- #


def test_portal_cash_is_used_and_labelled_portal():
    book = _aggressive().model_dump()
    c = cash_lines.book_cash(book["positions"], book["cash_allocation"])
    assert c["cash_source"] == "portal"
    assert c["cash_allocation"] == pytest.approx(0.171)
    assert c["invested"] == pytest.approx(0.829)
    assert c["has_cash"] is True


def test_missing_cash_is_derived_and_labelled():
    book = _aggressive(cash_allocation=None, delayed=True).model_dump()
    c = cash_lines.book_cash(book["positions"], None)
    assert c["cash_source"] == "derived"
    assert c["cash_allocation"] == pytest.approx(0.171)
    assert "derived" in cash_lines.cash_sentence(c)


def test_a_fully_invested_book_has_no_cash_line():
    book = _fully_invested().model_dump()
    c = cash_lines.book_cash(book["positions"], None)
    assert c["has_cash"] is False
    assert cash_lines.cash_sentence(c) == "Stocks 100.0%, no cash."
    # Rounding a few basis points over 1.0 never produces negative cash.
    over = [{"ticker": "A", "weight": 0.5003}, {"ticker": "B", "weight": 0.5}]
    assert cash_lines.book_cash(over)["cash_allocation"] == 0.0


def test_percentage_weights_keep_their_scale():
    positions = [{"ticker": "A", "weight": 40.0}, {"ticker": "B", "weight": 40.0}]
    c = cash_lines.book_cash(positions)
    assert c["cash_allocation"] == pytest.approx(20.0)
    assert cash_lines.cash_sentence(c, cash_lines.weight_unit(positions)) == "Stocks 80.0%, cash 20.0% (derived as 100% minus the stock weights)."


# --------------------------------------------------------------------------- #
# get_portfolio_allocation
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_allocation_states_cash_when_the_portal_sends_it():
    data = await _call("tools", "get_portfolio_allocation", {"portfolio_code": "AQA_AGGRESSIVE"},
                       _client(get_portfolio=_aggressive()))
    assert data["cash"]["cash_source"] == "portal"
    assert data["cash_summary"] == "Stocks 82.9%, cash 17.1%."
    # Weights pass through untouched: not rescaled to 100%, and no CASH position appears.
    assert sum(p["weight"] for p in data["positions"]) == pytest.approx(0.829)
    assert all(p["ticker"] != "CASH" for p in data["positions"])


@pytest.mark.asyncio
async def test_allocation_derives_cash_on_an_older_or_delayed_book():
    data = await _call("tools", "get_portfolio_allocation", {"portfolio_code": "AQA_AGGRESSIVE"},
                       _client(get_portfolio=_aggressive(cash_allocation=None, delayed=True)))
    assert data["cash_allocation"] is None  # the portal's field is passed through as sent
    assert data["cash"]["cash_source"] == "derived"
    assert data["cash"]["cash_allocation"] == pytest.approx(0.171)
    assert "cash 17.1% (derived" in data["cash_summary"]


@pytest.mark.asyncio
async def test_allocation_of_a_fully_invested_book_has_no_cash_line():
    data = await _call("tools", "get_portfolio_allocation", {"portfolio_code": "AQA_BALANCED"},
                       _client(get_portfolio=_fully_invested()))
    assert data["cash"]["has_cash"] is False
    assert data["cash_summary"] == "Stocks 100.0%, no cash."


# --------------------------------------------------------------------------- #
# get_portfolio_concentration
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("portal_cash", [0.171, None])
async def test_concentration_includes_cash_and_sector_shares_sum_to_one(portal_cash):
    data = await _call("analysis", "get_portfolio_concentration", {"portfolio_code": "AQA_AGGRESSIVE"},
                       _client(get_portfolio=_aggressive(cash_allocation=portal_cash, delayed=portal_cash is None)))
    assert data["cash_allocation"] == pytest.approx(0.171)
    assert data["invested"] == pytest.approx(0.829)
    assert data["cash_source"] == ("portal" if portal_cash is not None else "derived")
    rows = data["sectors"]["sectors"]
    assert rows[-1] == {"sector": "Cash", "weight": pytest.approx(0.171), "is_cash": True}
    assert sum(r["weight"] for r in rows) == pytest.approx(1.0)
    assert data["sectors"]["total"] == pytest.approx(1.0)
    # Cash is not a sector: the dominant sector and effective N stay stock-only.
    assert data["sectors"]["dominant"]["sector"] != "Cash"
    assert data["concentration"]["effective_n"] == pytest.approx(45.0)
    # Top-N stays on the published scale, not rescaled.
    assert data["concentration"]["top_5"] == pytest.approx(5 * 0.829 / 45)


@pytest.mark.asyncio
async def test_concentration_of_a_fully_invested_book_adds_no_cash_sector():
    data = await _call("analysis", "get_portfolio_concentration", {"portfolio_code": "AQA_BALANCED"},
                       _client(get_portfolio=_fully_invested()))
    assert all(r["sector"] != "Cash" for r in data["sectors"]["sectors"])
    assert data["sectors"]["total"] == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# rebalance_portfolio
# --------------------------------------------------------------------------- #


def _rebalance(**extra):
    return RebalanceResult(
        portfolio_code="AQA_AGGRESSIVE", snapshot_date="2026-12-01", total_orders=1,
        portfolio_value=10000.0, csv_raw="ticker,action\nT00,BUY\n",
        orders=[RebalanceOrder(ticker="T00", action="BUY", quantity=1.0, estimated_value=184.22,
                               current_weight_pct=0.0, target_weight_pct=1.8422, change_pct=1.8422)],
        **extra,
    )


@pytest.mark.asyncio
async def test_rebalance_derives_a_cash_target_line_from_the_target_book():
    client = _client(rebalance_portfolio=_rebalance(), get_portfolio=_aggressive(cash_allocation=None))
    data = await _call("tools", "rebalance_portfolio",
                       {"portfolio_code": "AQA_AGGRESSIVE", "holdings": [{"ticker": "AAPL", "quantity": 10}]}, client)
    assert data["cash"]["label"] == "Cash"
    assert data["cash"]["cash_source"] == "derived"
    assert data["cash"]["target_weight_pct"] == pytest.approx(17.1)
    # Total value minus the invested target.
    assert data["cash"]["target_value"] == pytest.approx(1710.0)
    assert data["cash"]["target_as_of"] == "2026-12-01"
    assert all(o["ticker"] != "CASH" for o in data["orders"])


@pytest.mark.asyncio
async def test_rebalance_prefers_the_portals_own_cash_line():
    result = _rebalance().model_dump()
    result["cash"] = {"target_weight_pct": 17.1, "target_value": 1710.0}
    line = cash_lines.rebalance_cash(result)
    assert line == {"label": "Cash", "target_weight_pct": 17.1, "target_value": 1710.0, "cash_source": "portal"}


@pytest.mark.asyncio
async def test_rebalance_without_a_target_book_still_returns_the_orders():
    client = _client(rebalance_portfolio=_rebalance())
    client.get_portfolio.side_effect = RuntimeError("portal down")
    data = await _call("tools", "rebalance_portfolio",
                       {"portfolio_code": "AQA_AGGRESSIVE", "holdings": [{"ticker": "AAPL", "quantity": 10}]}, client)
    assert data["total_orders"] == 1
    assert data["cash"] is None


@pytest.mark.asyncio
async def test_template_keeps_cash_as_the_users_own_holding():
    data = await _call("tools", "get_rebalance_template", {}, _client(get_rebalance_template="ticker,quantity\n"))
    assert "CASH" in data["notes"]
    assert "`cash` line" in data["notes"]


# --------------------------------------------------------------------------- #
# Widgets: run the pages' own helpers under node
# --------------------------------------------------------------------------- #


def _js_function(html: str, name: str) -> str:
    return re.search(rf"(function {name}\([^)]*\) \{{.*?\n  \}})", html, re.DOTALL).group(1)


@needs_node
def test_explorer_cash_and_curve_are_raw_with_a_derived_fallback(tmp_path):
    html = (ASSETS / "portfolio_explorer.html").read_text(encoding="utf-8")
    books = [
        _aggressive().model_dump(mode="json"),
        _aggressive(cash_allocation=None, delayed=True).model_dump(mode="json"),
        _fully_invested().model_dump(mode="json"),
    ]
    script = tmp_path / "cash.js"
    script.write_text(
        'const isNum = (v) => typeof v === "number" && Number.isFinite(v);\n'
        f"{_js_function(html, 'cashOf')}\n{_js_function(html, 'cumulativeCurve')}\n"
        f"const books = {json.dumps(books)};\n"
        "const out = books.map((b) => { const c = cashOf(b); const k = cumulativeCurve(b.positions, c);\n"
        "  return { cash: c.cash, derived: c.derived, has: c.has, end: k.points[k.points.length - 1], gap: k.cash }; });\n"
        "process.stdout.write(JSON.stringify(out));\n",
        encoding="utf-8",
    )
    live, delayed, full = json.loads(subprocess.run(["node", str(script)], capture_output=True, text=True, check=True).stdout)

    assert live["cash"] == pytest.approx(0.171) and live["derived"] is False
    # The curve ends at the stock share, not at 100%, and the cash fills the rest.
    assert live["end"] == pytest.approx(0.829)
    assert live["end"] + live["gap"] == pytest.approx(1.0)
    assert delayed["cash"] == pytest.approx(0.171) and delayed["derived"] is True and delayed["has"] is True
    assert full["has"] is False and full["gap"] == 0 and full["end"] == pytest.approx(1.0)


def test_explorer_page_shows_cash_in_cards_table_sectors_and_compare():
    html = (ASSETS / "portfolio_explorer.html").read_text(encoding="utf-8")
    assert '"Cash (derived)" : "Cash"' in html
    assert "cash-row" in html
    assert 'row("Stocks / cash"' in html
    # The old renormalising curve (each cumulative weight divided by the total) is gone.
    assert "(run += w) / total" not in html


@needs_node
def test_studio_cash_line_reads_the_tool_result(tmp_path):
    html = (ASSETS / "rebalance_studio.html").read_text(encoding="utf-8")
    script = tmp_path / "studio.js"
    script.write_text(
        'const isNum = (v) => typeof v === "number" && Number.isFinite(v);\n'
        f"{_js_function(html, 'cashLine')}\n"
        "const out = [\n"
        "  cashLine({ cash: { target_weight_pct: 17.1, target_value: 1710, cash_source: 'derived' } }),\n"
        "  cashLine({ cash: null }),\n"
        "];\n"
        "process.stdout.write(JSON.stringify(out));\n",
        encoding="utf-8",
    )
    derived, missing = json.loads(subprocess.run(["node", str(script)], capture_output=True, text=True, check=True).stdout)
    assert derived == {"weight": 17.1, "value": 1710, "derived": True}
    assert missing is None
    assert "${cashRow}" in html
