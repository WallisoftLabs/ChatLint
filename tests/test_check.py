"""Severity tiering and scoring.

The gate is only useful if it fails on things nobody would defend and stays
quiet on things that might be deliberate. Get that wrong in either direction and
it gets switched off, which is the same as not existing
"""

from __future__ import annotations

import pytest
from conftest import tpl

from chatlint.check import ERROR_TIER, WARN_TIER, check, render_report, tier
from chatlint.properties import ERROR, FAIL, PASS, SKIP, Result
from chatlint.shapes import all_shapes


def r(prop: str, verdict: str = FAIL, shape: str = "plain_multiturn", **metrics) -> Result:
    return Result("t", shape, prop, verdict, "detail", metrics)


# === tiers ===


def test_a_passing_check_is_not_a_finding():
    assert tier(r("renders", PASS)) is None
    assert tier(r("renders", SKIP)) is None


@pytest.mark.parametrize("prop", ["renders", "marker_balance", "no_repr_leak"])
def test_structural_defects_are_errors(prop):
    assert tier(r(prop, ERROR if prop == "renders" else FAIL)) == ERROR_TIER


def test_a_rewritten_history_is_an_error_but_a_dropped_prefill_marker_is_not():
    assert tier(r("prefix_stability", kind="history_rewrite")) == ERROR_TIER
    assert tier(r("prefix_stability", kind="tail_marker")) == WARN_TIER


def test_dropped_text_is_an_error_but_reordered_text_is_a_warning():
    assert tier(r("content_order", kind="dropped")) == ERROR_TIER
    assert tier(r("content_order", kind="reordered")) == WARN_TIER


def test_a_date_stamped_prompt_is_only_a_warning():
    """A real cache hazard and a real product decision. Not a build breaker."""
    assert tier(r("time_invariance")) == WARN_TIER


def test_convention_shapes_never_produce_errors():
    """Content-as-parts is legal OpenAI but most stacks flatten it first.

    Counting it as an error moves the headline from 48/63 to 58/63 and invites
    the whole board to be discounted.
    """
    convention = [s.name for s in all_shapes() if "convention" in s.tags]
    assert convention, "the convention tag has gone missing"
    for required in ("tool_null_arguments", "tool_null_result", "reasoning_effort_none"):
        assert required in convention
    for shape in convention:
        for prop in ("renders", "marker_balance", "no_repr_leak", "prefix_stability"):
            assert tier(r(prop, ERROR, shape=shape, kind="history_rewrite")) == WARN_TIER


# === scoring ===


def test_a_clean_template_scores_one(good):
    report = check(good)
    assert report.ok
    assert report.errors == []
    assert report.score == pytest.approx(1.0)


def test_score_is_always_a_fraction(corpus):
    for t in corpus:
        report = check(t)
        assert 0.0 <= report.score <= 1.0
        assert report.passed <= report.applicable


def test_a_template_that_never_renders_scores_zero():
    report = check(tpl("{{ raise_exception('nope') }}"))
    assert report.score == 0.0
    assert not report.ok


def test_a_crash_cascades_into_the_denominator():
    """A template that will not render is not thereby exempt from the properties
    it made unevaluable.

    Every property but marker_balance stays in the denominator: that one skips
    for a separate reason, because a template this broken has no markers to
    discover a pair from.
    """
    report = check(tpl("{{ raise_exception('nope') }}"))
    assert report.applicable == len(all_shapes()) * 5
    assert report.passed == 0
    assert report.score == 0.0


def test_a_skip_the_suite_cannot_judge_is_excluded_from_the_denominator():
    """marker_balance skips when no pairs are discoverable. That is a limit of
    the heuristic, not a defect, so it must not cost the template a point."""
    no_markers = tpl("{% for m in messages %}{{ m.role }}: {{ m.content }}\n{% endfor %}")
    report = check(no_markers)
    assert report.applicable < len(all_shapes()) * 6


def test_strict_promotes_warnings_to_a_failing_verdict():
    """An otherwise sound template that stamps the date passes the gate and fails --strict."""
    from conftest import GOOD_SOURCE

    warn_only = tpl("Today is {{ strftime_now('%Y-%m-%d') }}.\n" + GOOD_SOURCE)
    report = check(warn_only)
    assert report.errors == [], [e.prop for e in report.errors]
    assert report.warnings
    assert {w.prop for w in report.warnings} == {"time_invariance"}
    assert "PASS" in render_report(report, strict=False).splitlines()[0]
    assert "FAIL" in render_report(report, strict=True).splitlines()[0]


def test_report_truncates_long_finding_lists():
    report = check(tpl("{{ raise_exception('nope') }}"))
    text = render_report(report, show=2)
    assert "... and" in text
