"""Phone heat test summary."""

import pytest

from spt.heat import HeatRow, load, save, summarize


def rows(seconds=300, rise_until=120):
    """Headroom rises 0.001/s for `rise_until` s and then stays level; battery rises
    0.02 °C/s throughout; paused for 5 s near the end."""
    out = []
    for t in range(1, seconds + 1):
        head = 0.50 + 0.001 * min(t, rise_until)
        cam = "paused_warm" if 280 <= t < 285 else "running"
        out.append(HeatRow(float(t), "light" if t > 200 else "none", head, 30.0 + 0.02 * t, True, cam,
                           0.0 if cam != "running" else 10.0, None if cam != "running" else 20.0,
                           None if cam != "running" else 12.0))
    return out


def test_summary_of_a_warm_up():
    s = summarize(rows())
    assert s["seconds"] == 300
    assert s["headroom_start"] == pytest.approx(0.501)
    assert s["headroom_60s"] == pytest.approx(0.560)
    assert s["headroom_end"] == pytest.approx(0.620)
    assert s["headroom_per_min_late"] == pytest.approx(0.0, abs=1e-9)  # level after 120 s
    assert s["battery_c_per_min_late"] == pytest.approx(1.2)  # 0.02 °C/s
    assert s["fps"] == 10.0 and s["detect_ms"] == 20.0 and s["markers"] == 12.0  # running seconds only
    assert s["paused_s"] == 5 and s["worst_status"] == "light" and s["charging"]


def test_missing_values_and_round_trip(tmp_path):
    r = rows(30)
    r[0].headroom = None  # the app can't always read the headroom
    s = summarize(r)
    assert s["headroom_start"] == pytest.approx(0.502)  # first second that has one
    assert s["headroom_per_min_late"] is not None
    assert summarize([]) == {}
    path = tmp_path / "heat.csv"
    save(r, path)
    back = load(path)
    assert back == r


def test_app_012_fields_are_summarised():
    r = rows(30)
    for i, row in enumerate(r):
        row.roi_share, row.exposure_ms, row.camera_fps = (0.9, 12.0, 15.0) if i % 2 else (0.7, 14.0, 15.0)
    s = summarize(r)
    running = [x for x in r if x.camera == "running"]
    assert s["roi_share"] == pytest.approx(sum(x.roi_share for x in running) / len(running))
    assert s["exposure_ms"] == pytest.approx(13.0, abs=0.1) and s["camera_fps"] == 15.0
    old = summarize(rows(30))  # app 0.10 / 0.11 send none of these
    assert old["roi_share"] is None and old["camera_fps"] is None


def test_battery_power_from_current_and_voltage():
    r = rows(30)
    for i, row in enumerate(r):
        row.level_pct, row.current_ma, row.voltage_mv = 50 - i // 20, -500.0, 4000.0  # 0.5 A out at 4 V
    s = summarize(r)
    assert s["battery_w"] == pytest.approx(2.0)  # 2 W more than the cable gives
    assert s["current_ma"] == -500.0 and s["level_start"] == 50 and s["level_end"] == 49
    assert summarize(rows(30))["battery_w"] is None  # older apps don't report it
