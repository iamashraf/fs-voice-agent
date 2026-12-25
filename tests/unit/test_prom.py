"""Prometheus text exposition 0.0.4: hand-written, labels bounded by construction."""

from __future__ import annotations

import pytest

from fsva.metrics.prom import Counter, Gauge, Histogram, Registry


def test_counter_renders_help_type_and_zero_series_for_every_allowed_label() -> None:
    c = Counter("x_total", "Things.", {"outcome": ("a", "b")})
    c.inc(outcome="a")
    c.inc(2, outcome="a")
    assert c.render() == (
        '# HELP x_total Things.\n# TYPE x_total counter\nx_total{outcome="a"} 3\nx_total{outcome="b"} 0\n'
    )


def test_counter_cannot_go_down() -> None:
    with pytest.raises(ValueError):
        Counter("x_total", "h").inc(-1)


def test_label_value_outside_the_allowed_list_is_refused() -> None:
    c = Counter("x_total", "h", {"outcome": ("a",)})
    with pytest.raises(ValueError):
        c.inc(outcome="call-1234-uuid")


def test_wrong_or_missing_label_names_are_refused() -> None:
    c = Counter("x_total", "h", {"outcome": ("a",)})
    with pytest.raises(ValueError):
        c.inc()
    with pytest.raises(ValueError):
        c.inc(outcome="a", extra="b")


def test_help_text_and_label_values_are_escaped() -> None:
    c = Counter("x_total", "line\\one\ntwo", {"k": ('q"\\\n',)})
    out = c.render()
    assert "# HELP x_total line\\\\one\\ntwo\n" in out
    assert 'x_total{k="q\\"\\\\\\n"} 0\n' in out


def test_bad_metric_and_label_names_are_refused() -> None:
    with pytest.raises(ValueError):
        Counter("1bad", "h")
    with pytest.raises(ValueError):
        Counter("ok_total", "h", {"__reserved": ("a",)})


def test_gauge_set_inc_dec() -> None:
    g = Gauge("g", "h")
    g.set(5)
    g.inc()
    g.dec(2)
    assert g.render().endswith("g 4\n") and "# TYPE g gauge" in g.render()


def test_histogram_buckets_are_cumulative_with_inf_sum_and_count() -> None:
    h = Histogram("t_seconds", "h", {"stage": ("s",)}, buckets=(0.5, 1.0))
    for v in (0.25, 0.5, 0.75, 2.0):
        h.observe(v, stage="s")
    lines = h.render().splitlines()
    assert 't_seconds_bucket{stage="s",le="0.5"} 2' in lines
    assert 't_seconds_bucket{stage="s",le="1.0"} 3' in lines
    assert 't_seconds_bucket{stage="s",le="+Inf"} 4' in lines
    assert 't_seconds_count{stage="s"} 4' in lines
    assert 't_seconds_sum{stage="s"} 3.5' in lines
    assert "# TYPE t_seconds histogram" in lines


def test_registry_renders_all_metrics_and_rejects_duplicate_names() -> None:
    r = Registry()
    Counter("a_total", "h", registry=r)
    Gauge("b", "h", registry=r)
    assert r.render().count("# TYPE") == 2
    with pytest.raises(ValueError):
        Gauge("b", "again", registry=r)
