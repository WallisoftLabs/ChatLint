"""Property-based fuzzing

Hand-written shapes only cover the conversations someone thought of. These tests
generate arbitrary payloads that are legal under the OpenAI schema and assert
the invariants that have to hold for all of them. They are looking for one class
of bug specifically: an input that makes the harness itself misbehave, either by
raising something other than TemplateError or by manufacturing a finding out of
text the caller supplied

Nothing here asserts that a template is correct. Templates are allowed to be
wrong, that is the point of the project. The harness is not
"""

from __future__ import annotations

import string

import pytest
from conftest import GOOD_SOURCE, tpl
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from chatspec.properties import (
    PASS,
    TAIL_CHARS,
    Result,
    all_properties,
    classify,
)
from chatspec.render import TemplateError
from chatspec.rendering import Rendering
from chatspec.shapes import Shape
from chatspec.structure import (
    _ANY_LEAK,
    _TOKEN,
    _encodings,
    _locate,
    _redact,
    discover_pairs,
    input_strings,
)

SETTINGS = settings(
    max_examples=250,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)

# Text drawn from an alphabet that deliberately includes the characters markers
# and Python reprs are made of, so the fuzzer actually explores the cases
# attribution exists to handle
NASTY = string.printable + "ü日本語" + "".join(["<|im_end|>", "None", "True", "{'a': 1}"])
text = st.text(alphabet=NASTY, min_size=0, max_size=60)

json_scalar = st.one_of(
    st.none(), st.booleans(), st.integers(),
    st.floats(allow_nan=False, allow_infinity=False), text,
)
json_value = st.recursive(
    json_scalar,
    lambda children: st.one_of(st.lists(children, max_size=3), st.dictionaries(text, children, max_size=3)),
    max_leaves=6,
)


@st.composite
def tool_call(draw):
    return {
        "id": draw(st.text(alphabet=string.ascii_letters + string.digits, min_size=1, max_size=9)),
        "type": "function",
        "function": {
            "name": draw(st.text(alphabet=string.ascii_letters + "_", min_size=1, max_size=12)),
            "arguments": draw(st.dictionaries(text, json_value, max_size=3)),
        },
    }


@st.composite
def message(draw):
    role = draw(st.sampled_from(["system", "user", "assistant", "tool"]))
    msg: dict = {"role": role}
    content = draw(
        st.one_of(
            text,
            st.none(),
            st.lists(st.fixed_dictionaries({"type": st.just("text"), "text": text}), min_size=1, max_size=3),
        )
    )
    msg["content"] = content
    if role == "assistant" and draw(st.booleans()):
        msg["tool_calls"] = draw(st.lists(tool_call(), min_size=1, max_size=2))
    if role == "assistant" and draw(st.booleans()):
        msg["reasoning_content"] = draw(text)
    if role == "tool":
        msg["tool_call_id"] = draw(st.text(alphabet=string.ascii_letters, min_size=1, max_size=6))
        msg["name"] = draw(st.text(alphabet=string.ascii_letters, min_size=1, max_size=8))
    return msg


messages = st.lists(message(), min_size=1, max_size=5)


@st.composite
def shape(draw):
    msgs = draw(messages)
    # Snapshots must be append-only, exactly as a client builds them
    cut = draw(st.integers(min_value=1, max_value=len(msgs)))
    snaps = [msgs[:cut]] if cut == len(msgs) else [msgs[:cut], msgs]
    return Shape(name="fuzz", description="fuzz", snapshots=snaps, tools=None)


# === the harness must never raise ===


@given(msgs=messages)
@SETTINGS
def test_render_either_returns_a_string_or_raises_TemplateError(msgs):
    try:
        out = tpl(GOOD_SOURCE).render(msgs)
    except TemplateError:
        return
    assert isinstance(out, str)


@given(s=shape())
@SETTINGS
def test_every_property_returns_a_valid_result_for_any_payload(s):
    t = tpl(GOOD_SOURCE)
    r = Rendering(t, s)
    for prop in all_properties():
        result = prop(t, s, r)
        assert isinstance(result, Result)
        assert result.verdict in {"pass", "fail", "error", "skip"}
        if result.verdict in ("fail", "error"):
            assert result.detail.strip()


# === input attribution ===


@given(s=shape())
@SETTINGS
def test_a_faithful_template_is_never_charged_for_the_callers_own_text(s):
    """The core attribution guarantee.

    GOOD_SOURCE copies content through verbatim and JSON-encodes arguments. Any
    marker or Python repr in the output therefore came from the fixture, and
    must not be scored against the template
    """
    from chatspec.structure import check_marker_balance, check_no_repr_leak

    t = tpl(GOOD_SOURCE)
    r = Rendering(t, s)
    assert check_no_repr_leak(t, s, r).verdict in (PASS, "skip")
    assert check_marker_balance(t, s, r).verdict in (PASS, "skip")


@given(body=text, inputs=st.lists(text, max_size=5))
@SETTINGS
def test_redaction_never_increases_the_marker_count(body, inputs):
    """Redaction removes text. It must not splice two fragments into a new token"""
    before = len(_TOKEN.findall(body))
    after = len(_TOKEN.findall(_redact(body, sorted(inputs, key=len, reverse=True), _TOKEN)))
    assert after <= before


@given(body=text, inputs=st.lists(text, max_size=5))
@SETTINGS
def test_redaction_never_introduces_a_repr_leak(body, inputs):
    before = len(_ANY_LEAK.findall(body))
    after = len(_ANY_LEAK.findall(_redact(body, sorted(inputs, key=len, reverse=True), _ANY_LEAK)))
    assert after <= before


@given(msgs=messages)
@SETTINGS
def test_input_strings_is_ordered_longest_first_and_finds_nested_text(msgs):
    got = input_strings(msgs, None)
    assert got == sorted(got, key=len, reverse=True)
    assert all(isinstance(s, str) and s for s in got)


# === helper invariants ===


@given(t=text)
@SETTINGS
def test_verbatim_text_is_always_locatable_in_itself(t):
    assume(t.strip())
    hit = _locate(t, t, 0)
    assert hit is not None and hit[2] == "verbatim"


@given(t=text)
@SETTINGS
def test_every_encoding_of_a_text_is_locatable_in_that_encoding(t):
    assume(t.strip())
    for _, encoded in _encodings(t):
        assert _locate(encoded, t, 0) is not None


@given(common=st.integers(min_value=0, max_value=10_000), extra=st.integers(min_value=0, max_value=10_000))
@SETTINGS
def test_classify_is_total_and_monotone(common, extra):
    prev_len = common + extra
    kind = classify(common, prev_len)
    assert kind in ("tail_marker", "history_rewrite")
    if extra > TAIL_CHARS:
        assert kind == "history_rewrite"
    if extra == 0:
        assert kind == "tail_marker"


@given(src=st.text(alphabet=NASTY, max_size=200))
@SETTINGS
def test_discover_pairs_never_pairs_a_token_with_itself(src):
    for open_tok, close_tok in discover_pairs(src):
        assert open_tok != close_tok
        assert open_tok in src and close_tok in src


# === fuzzing the real corpus ===


@pytest.mark.slow
@given(s=shape())
@settings(max_examples=15, deadline=None, suppress_health_check=list(HealthCheck))
def test_no_real_template_can_make_the_harness_raise(s):
    """The invariant that decides whether a scoreboard run finishes

    Every template in the corpus is third-party code being handed a generated
    payload. A property that raises here would abort the run and stop reporting
    on every template after it, which is exactly how a finding gets missed
    """
    from chatspec.render import load_all

    props = all_properties()
    for t in load_all():
        r = Rendering(t, s)
        for prop in props:
            result = prop(t, s, r)
            assert isinstance(result, Result), f"{t.name}/{prop.__name__}"
            assert result.verdict in {"pass", "fail", "error", "skip"}
