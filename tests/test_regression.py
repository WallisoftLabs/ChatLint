"""Lock down the claims the README makes

These are the numbers a sceptical vendor will check first. If a refactor moves
any of them, that has to be a deliberate decision made in a diff, not something
discovered after the fact by someone arguing in an issue thread
"""

from __future__ import annotations

import pytest
from conftest import cached, shape_named

from chatlint.check import check
from chatlint.render import PACKAGE_ROOT, TEMPLATE_DIR
from chatlint.structure import check_marker_balance

# Google's own revision history for the Gemma 4 chat template, oldest first,
# with the error count the gate reports at each one. The gate has to flip to
# PASS at exactly the commit Google shipped as the fix, and not one revision
# earlier. It was not tuned to do that, so it is worth guarding
GEMMA_HISTORY = [
    ("419b2efe4219", 2, "Preparing for release!"),
    ("e51e7dcdb6fe", 8, "fix: prefix-preserving tool calls + dialog compliance"),
    ("145dc2508c48", 8, "fix(chat_template): update SI and tool call handling"),
    ("fcf2302760ae", 8, "fix(chat_template): Emit multimodal placeholders"),
    ("68abe48010cb", 0, "fix: null handling, reasoning preservation, turn-tag balance"),
]


@pytest.mark.parametrize("sha,errors,title", GEMMA_HISTORY, ids=[h[0][:8] for h in GEMMA_HISTORY])
def test_gate_reproduces_the_gemma_4_walk(sha, errors, title):
    report = check(cached(sha))
    assert len(report.errors) == errors, f"{sha} ({title}): {[e.prop for e in report.errors]}"


def test_the_gate_flips_to_pass_exactly_at_googles_fix():
    verdicts = [check(cached(sha)).ok for sha, _, _ in GEMMA_HISTORY]
    assert verdicts == [False, False, False, False, True]


def test_the_april_regression_is_an_unclosed_turn_after_a_tool_round_trip():
    """The defect itself: a user turn following a tool result fuses with the model's

    This is the one shape that triggers it. Every other tools shape goes
    tool -> assistant -> user and sees nothing
    """
    shape = shape_named("tool_then_user")
    broken = check_marker_balance(cached("e51e7dcdb6fe"), shape)
    fixed = check_marker_balance(cached("68abe48010cb"), shape)
    assert broken.verdict == "fail"
    assert "unclosed" in broken.detail
    assert fixed.verdict == "pass"


def test_llama_cpp_still_ships_the_revision_that_introduced_the_bug():
    """The README says llama.cpp's bundled Gemma 4 template is byte-identical to e51e7dcd"""
    bundled = (TEMPLATE_DIR / "google-gemma-4-31B-it.jinja").read_text(encoding="utf-8")
    upstream = (PACKAGE_ROOT / "_cache" / "tpl__google__gemma-4-31B-it__e51e7dcdb6fe.jinja")
    if not upstream.exists():
        pytest.skip("revision not in the local cache")
    assert bundled == upstream.read_text(encoding="utf-8")


def test_prefix_stability_alone_cannot_separate_the_gemma_pair():
    """The stated reason the structural properties exist

    Only decisive verdicts count. On one shape the fixed template stops rendering
    entirely, so prefix stability skips it, that is `renders` separating the
    pair and prefix stability going quiet, not prefix stability finding anything
    """
    from chatlint.properties import check_prefix_stability
    from chatlint.shapes import all_shapes

    before, after = cached("e51e7dcdb6fe"), cached("68abe48010cb")
    decisive = {"pass", "fail"}
    changed = []
    for s in all_shapes():
        a = check_prefix_stability(before, s).verdict
        b = check_prefix_stability(after, s).verdict
        if a in decisive and b in decisive and a != b:
            changed.append(s.name)
    assert changed == []


def _gpt_oss():
    from chatlint.render import Template

    path = TEMPLATE_DIR / "openai-gpt-oss-120b.jinja"
    if not path.exists():
        pytest.skip("gpt-oss not in the corpus")
    return Template.from_path(path)


def test_gpt_oss_crashes_on_a_tool_call_with_null_content():
    """The headline finding, reduced to the one field that causes it

    OpenAI's own API returns `content: null` on an assistant message that only
    calls tools. The harmony template guards with `"content" in message`, which
    tests for the key, then runs a substring match against the value. Present
    and null passes the guard and fails the match. Dropping the key or sending
    an empty string renders fine, so nothing else about the conversation is
    responsible
    """
    from chatlint.render import TemplateError

    tpl = _gpt_oss()
    tools = [
        {
            "type": "function",
            "function": {
                "name": "f",
                "description": "A tool.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    call = [{"id": "c1", "type": "function", "function": {"name": "f", "arguments": {}}}]
    base = [{"role": "user", "content": "hi"}]

    with pytest.raises(TemplateError, match="NoneType"):
        tpl.render([*base, {"role": "assistant", "content": None, "tool_calls": call}], tools=tools)

    tpl.render([*base, {"role": "assistant", "tool_calls": call}], tools=tools)
    tpl.render([*base, {"role": "assistant", "content": "", "tool_calls": call}], tools=tools)


def test_gpt_oss_relabels_a_tool_preamble_as_private_reasoning_then_drops_it():
    """The second finding: text the user saw does not survive the next turn

    Visible `content` on a tool-calling assistant message is emitted into the
    `analysis` channel, which is where chain of thought goes, and analysis is
    dropped once a later final message exists. So the preamble is in the prompt
    for one turn and gone from the next, taking the cached prefix with it
    """
    tpl = _gpt_oss()
    shape = shape_named("tool_preamble")
    preamble = "Let me look that up for you."

    during = tpl.render(shape.snapshots[1], tools=shape.tools)
    after = tpl.render(shape.snapshots[2], tools=shape.tools)

    assert f"analysis<|message|>{preamble}" in during
    assert preamble not in after


def test_the_structural_properties_are_what_separate_the_gemma_pair():
    """Marker balance and repr leakage carry the separation, on many shapes"""
    from chatlint.shapes import all_shapes
    from chatlint.structure import check_marker_balance, check_no_repr_leak

    before, after = cached("e51e7dcdb6fe"), cached("68abe48010cb")
    separated = {
        prop.__name__: sum(
            1
            for s in all_shapes()
            if {prop(before, s).verdict, prop(after, s).verdict} == {"fail", "pass"}
        )
        for prop in (check_marker_balance, check_no_repr_leak)
    }
    assert separated["check_marker_balance"] >= 5
    assert separated["check_no_repr_leak"] >= 3
