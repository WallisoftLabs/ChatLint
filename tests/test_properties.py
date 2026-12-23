"""Every detector must fire on a template that is definitely broken, and stay
quiet on one that is definitely fine

A conformance suite whose detectors are never themselves tested is just an
opinion with a table attached. Each test here pairs a hand-written defect with
a hand-written control, so a regression in either direction, a detector that
stops detecting, or one that starts crying wolf, fails the build
"""

from __future__ import annotations

import pytest
from conftest import shape_named, tpl

from chatlint.properties import (
    ERROR,
    FAIL,
    PASS,
    SKIP,
    TAIL_CHARS,
    check_prefix_stability,
    check_renders,
    check_time_invariance,
    classify,
    classify_divergence,
)
from chatlint.shapes import Shape, all_shapes

PLAIN = shape_named("plain_multiturn")
TOOLS = shape_named("tool_simple")


# === renders ===


def test_renders_passes_on_a_sound_template(good):
    assert check_renders(good, PLAIN).verdict == PASS


def test_renders_errors_when_the_template_rejects_a_legal_payload():
    """A template that demands a field OpenAI does not send is a finding"""
    t = tpl("{% for m in messages %}{{ m.nonstandard_field.upper() }}{% endfor %}")
    r = check_renders(t, PLAIN)
    assert r.verdict == ERROR
    assert r.detail


def test_renders_forwards_shape_kwargs_and_catches_null_reasoning_effort():
    """Serving stacks often pass `reasoning_effort=None`; default without `, true` lets None through"""
    broken = tpl(
        "{% set eff = reasoning_effort | default('high') %}"
        "effort={{ 'level:' + eff }}\n"
        "{% for m in messages %}{{ m.role }}: {{ m.content }}\n{% endfor %}"
    )
    fixed = tpl(
        "{% set eff = reasoning_effort | default('high', true) %}"
        "effort={{ 'level:' + eff }}\n"
        "{% for m in messages %}{{ m.role }}: {{ m.content }}\n{% endfor %}"
    )
    shape = shape_named("reasoning_effort_none")
    assert check_renders(broken, shape).verdict == ERROR
    assert check_renders(fixed, shape).verdict == PASS


def test_renders_reports_the_templates_own_refusal_message():
    t = tpl("{% for m in messages %}{% if m.role == 'system' %}"
            "{{ raise_exception('System role not supported') }}{% endif %}{% endfor %}")
    r = check_renders(t, PLAIN)
    assert r.verdict == ERROR
    assert "System role not supported" in r.detail


# === prefix stability ===


def test_prefix_stability_passes_on_an_append_only_template(good):
    assert check_prefix_stability(good, PLAIN).verdict == PASS


def test_prefix_stability_catches_a_history_rewrite():
    """Numbering turns from the end rewrites every earlier turn as history grows"""
    t = tpl(
        "{% for m in messages %}[turn -{{ messages|length - loop.index0 }}] "
        "{{ m.content }}\n{% endfor %}"
    )
    r = check_prefix_stability(t, PLAIN)
    assert r.verdict == FAIL
    assert r.metrics["kind"] == "history_rewrite"
    assert r.metrics["lost_frac"] > 0.25


def test_prefix_stability_catches_a_dropped_earlier_turn():
    """Keeping only the last two messages invalidates everything before them"""
    t = tpl("{% for m in messages[-2:] %}{{ m.role }}: {{ m.content }}\n{% endfor %}")
    assert check_prefix_stability(t, PLAIN).verdict == FAIL


def test_prefix_stability_catches_reused_tool_call_id_back_rewrite():
    """Looking up a tool call ID across all future messages rewrites earlier turns when IDs repeat"""
    broken = tpl(
        "{% for m in messages %}"
        "{% if m.role == 'tool' %}"
        "{% set ns = namespace(name='unknown') %}"
        "{% for prev in messages %}"
        "{% if prev.role == 'assistant' and prev.tool_calls %}"
        "{% for tc in prev.tool_calls %}"
        "{% if tc.id == m.tool_call_id %}{% set ns.name = tc.function.name %}{% endif %}"
        "{% endfor %}{% endif %}{% endfor %}"
        "tool({{ ns.name }}): {{ m.content }}\n"
        "{% else %}{{ m.role }}: {{ m.content or '' }}\n{% endif %}{% endfor %}"
    )
    fixed = tpl(
        "{% for m in messages %}"
        "{% if m.role == 'tool' %}"
        "{% set ns = namespace(name='unknown') %}"
        "{% for prev in messages[:loop.index0] %}"
        "{% if prev.role == 'assistant' and prev.tool_calls %}"
        "{% for tc in prev.tool_calls %}"
        "{% if tc.id == m.tool_call_id %}{% set ns.name = tc.function.name %}{% endif %}"
        "{% endfor %}{% endif %}{% endfor %}"
        "tool({{ ns.name }}): {{ m.content }}\n"
        "{% else %}{{ m.role }}: {{ m.content or '' }}\n{% endif %}{% endfor %}"
    )
    shape = shape_named("tool_reused_call_ids")
    r_broken = check_prefix_stability(broken, shape)
    assert r_broken.verdict == FAIL
    assert r_broken.metrics["kind"] == "history_rewrite"
    assert check_prefix_stability(fixed, shape).verdict == PASS


def test_prefix_stability_tolerates_a_prefill_marker(good):
    """A generation prompt that appends a short marker costs a few tokens, not the suffix

    This is the distinction the severity tier rests on, so it is locked down here
    """
    t = tpl(
        "{% for m in messages %}<|start|>{{ m.role }}\n{{ m.content }}<|end|>{% endfor %}"
        "{% if add_generation_prompt %}<|start|>assistant\n<think>{% endif %}"
    )
    r = check_prefix_stability(t, PLAIN)
    if r.verdict == FAIL:
        assert r.metrics["kind"] == "tail_marker"
        assert r.metrics["lost"] <= TAIL_CHARS


def test_prefix_stability_skips_rather_than_fails_when_the_template_crashes():
    """A crash is one finding under `renders`, not six across every property"""
    t = tpl("{{ messages[99].content }}")
    r = check_prefix_stability(t, PLAIN)
    assert r.verdict == SKIP
    assert r.detail.startswith("did not render")


@pytest.mark.parametrize(
    "common,prev_len,expected",
    [
        (100, 100, "tail_marker"),
        (1000, 1000 + TAIL_CHARS, "tail_marker"),
        (1000, 1000 + TAIL_CHARS + 1, "history_rewrite"),
        (0, 10_000, "history_rewrite"),
    ],
)
def test_classify_fallback_boundary(common, prev_len, expected):
    """Only reached when the generation prompt cannot be isolated"""
    assert classify(common, prev_len) == expected


def test_losing_only_the_generation_prompt_is_a_tail_marker():
    gen = "<|channel>thought\n<channel|>"
    assert classify_divergence(gen, gen, 42, 70) == "tail_marker"
    assert classify_divergence("<channel|>", gen, 60, 70) == "tail_marker"


def test_losing_conversation_alongside_the_marker_is_a_rewrite():
    """A short prompt where most of the body is gone must not be excused

    The char budget alone would call 28 chars out of 70 benign. Comparing against
    the actual generation prompt does not
    """
    gen = "<|channel>thought\n<channel|>"
    assert classify_divergence("Hi." + gen, gen, 8, 70) == "history_rewrite"
    assert classify_divergence("totally different", gen, 8, 70) == "history_rewrite"


def test_classification_falls_back_when_the_generation_prompt_is_unknowable():
    assert classify_divergence("x" * 10, None, 90, 100) == "tail_marker"
    assert classify_divergence("x" * 500, None, 500, 1000) == "history_rewrite"


def test_a_prefill_marker_on_a_short_prompt_is_not_called_a_rewrite():
    """Gemma 4's shipped template appends `<|channel>thought` and drops it next turn

    On a no-system conversation the whole prompt is only ~70 chars, so any
    fraction-based rule misreads that marker as a history rewrite and fails the
    template that Google shipped as the fix
    """
    t = tpl(
        "{% for m in messages %}<|turn>{{ m.role }}\n{{ m.content }}<turn|>\n{% endfor %}"
        "{% if add_generation_prompt %}<|turn>model\n<|channel>thought\n<channel|>{% endif %}"
    )
    r = check_prefix_stability(t, shape_named("no_system"))
    if r.verdict == FAIL:
        assert r.metrics["kind"] == "tail_marker"


# === time invariance ===


def test_time_invariance_passes_on_a_clockless_template(good):
    assert check_time_invariance(good, PLAIN).verdict == PASS


def test_time_invariance_catches_a_date_stamped_prompt():
    t = tpl(
        "Today is {{ strftime_now('%Y-%m-%d') }}.\n"
        "{% for m in messages %}{{ m.content }}\n{% endfor %}"
    )
    r = check_time_invariance(t, PLAIN)
    assert r.verdict == FAIL
    assert "differs across dates" in r.detail


def test_time_invariance_ignores_a_clock_that_does_not_reach_the_prompt():
    """Calling the clock is fine; baking its output into the prompt is not"""
    t = tpl(
        "{% set _ = strftime_now('%Y') %}"
        "{% for m in messages %}{{ m.content }}\n{% endfor %}"
    )
    assert check_time_invariance(t, PLAIN).verdict == PASS


def test_time_invariance_does_not_leave_the_clock_pinned():
    t = tpl("{{ strftime_now('%Y') }}")
    check_time_invariance(t, PLAIN)
    import datetime

    assert tpl("{{ strftime_now('%Y') }}").render([]) == str(datetime.datetime.now().year)


# === the shared rendering layer must not change any verdict ===


@pytest.mark.parametrize("shape", all_shapes(), ids=lambda s: s.name)
def test_shared_rendering_matches_independent_rendering(good, shape: Shape):
    """Caching renders across properties is an optimisation, never a semantic change"""
    from chatlint.rendering import Rendering

    shared = Rendering(good, shape)
    for prop in (check_renders, check_prefix_stability, check_time_invariance):
        assert prop(good, shape, shared).verdict == prop(good, shape).verdict
