"""Whole-corpus invariants

The suite's job is to survive every template, including the hostile ones. A
property that raises instead of returning a Result takes down a whole scoreboard
run and, worse, silently stops reporting on every template after it

The sweeps over every template are marked slow and run with --corpus-slow, which
CI does
"""

from __future__ import annotations

import pytest

from chatlint.check import check, tier
from chatlint.properties import ERROR, FAIL, PASS, SKIP, Result, all_properties
from chatlint.render import Template
from chatlint.rendering import Rendering
from chatlint.shapes import all_shapes

VERDICTS = {PASS, FAIL, ERROR, SKIP}


def test_the_corpus_is_present_and_named_uniquely(corpus):
    assert len(corpus) >= 60
    names = [t.name for t in corpus]
    assert len(names) == len(set(names))


def test_every_shape_is_well_formed(shapes):
    assert len(shapes) >= 13
    assert len({s.name for s in shapes}) == len(shapes)
    for s in shapes:
        assert s.snapshots, f"{s.name} has no snapshots"
        assert s.description, f"{s.name} has no description"
        for k in range(len(s.snapshots) - 1):
            earlier, later = s.snapshots[k], s.snapshots[k + 1]
            assert later[: len(earlier)] == earlier, (
                f"{s.name}: snapshot {k + 1} is not snapshot {k} plus new messages. "
                "A client never rewrites what it already sent, so a shape that does "
                "would make prefix_stability meaningless."
            )
        for msg in s.snapshots[-1]:
            assert "role" in msg, f"{s.name}: a message has no role"


def test_fixtures_do_not_smuggle_in_the_findings_they_test_for(shapes):
    """A shape whose own text contains a Python repr would make no_repr_leak
    unfalsifiable. Attribution withdraws it, but the fixture should be clean
    anyway unless it is deliberately adversarial."""
    from chatlint.structure import _ANY_LEAK, input_strings

    for s in shapes:
        if "adversarial" in s.tags:
            continue
        for text in input_strings(s.snapshots[-1], s.tools):
            assert not _ANY_LEAK.search(text), f"{s.name} fixture contains {text!r}"


@pytest.mark.slow
@pytest.mark.parametrize("prop", all_properties(), ids=lambda p: p.__name__)
def test_no_property_ever_raises_on_any_template(corpus, shapes, prop):
    """The load-bearing invariant. A template is untrusted input."""
    for t in corpus:
        for s in shapes:
            result = prop(t, s, Rendering(t, s))
            assert isinstance(result, Result)
            assert result.verdict in VERDICTS
            assert result.template == t.name and result.shape == s.name


@pytest.mark.slow
def test_every_finding_carries_a_detail_and_a_tier(corpus):
    """A finding with no explanation is not actionable, and gets dismissed."""
    for t in corpus:
        report = check(t)
        for r in report.errors + report.warnings:
            assert r.detail.strip(), f"{t.name}/{r.prop}/{r.shape} has no detail"
            assert tier(r) in ("error", "warning")


@pytest.mark.slow
def test_the_scoreboard_is_deterministic(corpus):
    """Two runs must agree, or the board is noise and nobody can act on a diff."""
    from chatlint.scoreboard import build, to_markdown

    subset = corpus[:20]
    assert to_markdown(build(subset)) == to_markdown(build(subset))


@pytest.mark.slow
def test_sharing_a_rendering_never_changes_a_verdict(corpus, shapes):
    """The render cache is an optimisation. If it can change an answer it is a bug."""
    props = all_properties()
    for t in corpus[:12]:
        for s in shapes:
            shared = Rendering(t, s)
            for prop in props:
                assert prop(t, s, shared).verdict == prop(t, s).verdict, f"{t.name}/{s.name}/{prop.__name__}"


def test_a_hostile_template_cannot_hang_or_escape():
    """Templates are third-party code. None of these may propagate out."""
    from chatlint.render import TemplateError

    hostile = [
        "{% for i in range(10) %}{% for j in range(10) %}{{ i * j }}{% endfor %}{% endfor %}",
        "{{ ''.__class__.__base__.__subclasses__() }}",
        "{{ self.__init__.__globals__ }}",
        "{{ cycler.__init__.__globals__.os.popen('echo pwned').read() }}",
        "{% set x = 1 %}{{ x.__class__.__mro__[1].__subclasses__() }}",
    ]
    shape = all_shapes()[0]
    for source in hostile:
        t = Template(name="hostile", source=source)
        try:
            out = t.render(shape.snapshots[0])
        except TemplateError:
            continue
        assert "pwned" not in out
