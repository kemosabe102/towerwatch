"""Uptime must read as down when the internet is down, even if the router answers."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests.fakes import FakeClock
from towerwatch import tick as tick_mod
from towerwatch.tick import TickContext, collect_probes

GRAFANA_DIR = Path(__file__).resolve().parent.parent / "grafana"


@pytest.mark.parametrize(
    ("answering", "expected"),
    [
        ({"gateway"}, False),
        ({"google", "gateway"}, True),
        ({"cloudflare"}, True),
        (set(), False),
    ],
)
def test_connected_counts_only_internet_targets(monkeypatch, answering, expected):
    monkeypatch.setattr(
        tick_mod._config,
        "PROBE_TARGETS",
        [("google", "google"), ("cloudflare", "cloudflare"), ("stale", "gateway")],
    )
    monkeypatch.setattr(tick_mod, "run_ping", lambda ip: {"connected": ip in answering})
    monkeypatch.setattr(tick_mod, "measure_tcp_connect", lambda: 0)
    monkeypatch.setattr(tick_mod, "measure_dns", lambda ns: 0)
    monkeypatch.setattr(tick_mod, "poll_gateway", lambda ip: {})
    resolver = MagicMock()
    resolver.current.return_value = "gateway"
    ctx = TickContext(gateway_resolver=resolver, clock=FakeClock(wall=[0.0]))

    fields, any_connected = collect_probes(ctx)

    assert any_connected is expected
    assert fields["connected"] == int(expected)
    assert fields["connected_gateway"] == int("gateway" in answering)


@pytest.mark.parametrize(("name", "count"), [("dashboard.json", 1), ("dashboard-compare.json", 2)])
def test_uptime_panels_count_missing_readings_as_downtime(name, count):
    """avg_over_time ignores missing readings, so it shows 100% during an outage."""
    dashboard = json.loads((GRAFANA_DIR / name).read_text(encoding="utf-8"))
    exprs = [
        target["expr"]
        for panel in dashboard["panels"]
        if panel.get("title", "").startswith("Uptime")
        for target in panel["targets"]
    ]
    assert len(exprs) == count
    for expr in exprs:
        assert "avg_over_time" not in expr
        assert "sum_over_time(towerwatch_connected" in expr
        assert "/ $__range_s" in expr
