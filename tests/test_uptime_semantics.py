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


# Connected readings * seconds per reading / seconds expected. The expected time
# is the whole range if the site reported in the 14 days before it (so an outage
# at the start counts), else the time since its first reading.
UPTIME_QUERY = (
    'clamp_max(sum(sum_over_time(towerwatch_connected{host="HOST"}[$__range] offset 2m))'
    ' * scalar(max(last_over_time(towerwatch_metric_interval_s{host="HOST"}[$__range] offset 2m))'
    " or vector(60))"
    " / scalar((vector($__range_s) and on()"
    ' count(count_over_time(towerwatch_connected{host="HOST"}[14d] offset $__range)))'
    " or clamp_min(time() - 120 - min(min_over_time("
    'timestamp(towerwatch_connected{host="HOST"})[$__range:5m] offset 2m)), 60)'
    " or vector($__range_s))SCALE, CAP) or vector(0)"
)


@pytest.mark.parametrize(
    ("name", "hosts", "scale", "cap", "unit"),
    [
        ("dashboard.json", ["$location"], " * 100", "100", "percent"),
        ("dashboard-compare.json", ["$location_a", "$location_b"], "", "1", "percentunit"),
    ],
)
def test_uptime_panels_count_missing_readings_as_downtime(name, hosts, scale, cap, unit):
    """Pin the exact query: a wrong host, scale or fallback still renders a number."""
    dashboard = json.loads((GRAFANA_DIR / name).read_text(encoding="utf-8"))
    panels = [p for p in dashboard["panels"] if p.get("title", "").startswith("Uptime")]
    expected = [
        UPTIME_QUERY.replace("HOST", h).replace("SCALE", scale).replace("CAP", cap) for h in hosts
    ]

    assert [t["expr"] for p in panels for t in p["targets"]] == expected
    assert {p["fieldConfig"]["defaults"]["unit"] for p in panels} == {unit}
