"""Uptime must read as down when the internet is down, even if the router answers."""

import importlib.util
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


def test_phone_compare_sends_its_interval():
    """Without it the Uptime panel assumes 60 s and halves a 120 s session."""
    script = GRAFANA_DIR.parent / "scripts" / "phone_compare.py"
    spec = importlib.util.spec_from_file_location("phone_compare", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ping = {"rtt_avg": 1, "rtt_min": 1, "rtt_max": 1, "jitter": 0, "pkt_loss": 0, "connected": True}

    lines = module.build_lines(
        host_tag="phone",
        carrier="c",
        conn_type="5g",
        ts=1700000000,
        dl_mbps=1.0,
        dl_bytes=1,
        ul_mbps=1.0,
        ul_bytes=1,
        ping=ping,
        interval_s=120,
    )

    assert lines[1].endswith(",connected=1,metric_interval_s=120 1700000000")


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
