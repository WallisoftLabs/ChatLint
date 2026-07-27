"""The render layer must match what a serving stack does, and never leak state

If this file is wrong every finding in the suite is suspect, because a finding
is only interesting when the harness rendered the template the same way
transformers would
"""

from __future__ import annotations

import concurrent.futures
import datetime
import pathlib

import pytest
from conftest import tpl

from chatlint import render as R
from chatlint.render import TEMPLATE_DIR, Template, TemplateError, load_all, reset_clock, set_clock


def test_bundled_corpus_is_found_regardless_of_cwd(tmp_path, monkeypatch):
    """The advertised `pip install chatlint && chatlint` has to work anywhere"""
    monkeypatch.chdir(tmp_path)
    assert len(load_all()) > 0
    assert TEMPLATE_DIR.is_absolute()


def test_cache_dir_is_anchored_to_the_package(tmp_path, monkeypatch):
    from chatlint import history

    monkeypatch.chdir(tmp_path)
    assert history.CACHE.is_absolute()
    assert not str(history.CACHE).startswith(str(tmp_path))


def test_generation_tag_compiles_and_is_transparent():
    a = tpl("{% generation %}hi{% endgeneration %}").render([])
    assert a == "hi"


@pytest.mark.parametrize(
    "call,expected",
    [
        ("{{ x | tojson }}", '{"a": 1, "b": "\u00e9"}'),
        ('{{ x | tojson(separators=(",", ":")) }}', '{"a":1,"b":"\u00e9"}'),
        ("{{ x | tojson(ensure_ascii=True) }}", '{"a": 1, "b": "\\u00e9"}'),
        ("{{ x | tojson(sort_keys=True) }}", '{"a": 1, "b": "\u00e9"}'),
        ("{{ x | tojson(indent=2) }}", '{\n  "a": 1,\n  "b": "\u00e9"\n}'),
    ],
)
def test_tojson_accepts_every_keyword_transformers_accepts(call, expected):
    """A keyword we reject is a crash we invented

    Templates in the corpus call `tojson(separators=...)` for compact tool
    arguments. If the shim's signature is narrower than the one transformers
    installs, those templates fail here and nowhere else, which would make the
    finding an artefact of the harness
    """
    assert tpl(call).render([], x={"a": 1, "b": "é"}) == expected


def test_tojson_does_not_escape_unicode_by_default():
    out = tpl("{{ x | tojson }}").render([], x={"k": "Zürich"})
    assert "Zürich" in out


def test_raise_exception_surfaces_the_templates_own_message():
    with pytest.raises(TemplateError, match="no system role"):
        tpl("{{ raise_exception('no system role') }}").render([])


@pytest.mark.parametrize(
    "source",
    [
        "{{ messages[5].content }}",  # IndexError
        "{{ messages | badfilter }}",  # TemplateAssertionError at compile
        "{{ 1 / 0 }}",  # ZeroDivisionError
        "{{ none_value.attr }}",  # UndefinedError
        "{% for x in 5 %}{% endfor %}",  # TypeError
    ],
)
def test_every_template_failure_becomes_a_TemplateError(source):
    """Nothing may escape as a bare Python exception, or a batch run dies"""
    with pytest.raises(TemplateError):
        tpl(source).render([])


def test_sandbox_blocks_attribute_escapes():
    with pytest.raises(TemplateError):
        tpl("{{ ''.__class__.__mro__ }}").render([])


def test_only_openai_fields_are_in_scope_by_default():
    """`tools` is absent unless passed, so templates that assume it are findings"""
    assert tpl("{{ tools is defined }}").render([]) == "False"
    assert tpl("{{ tools is defined }}").render([], tools=[]) == "True"


def test_clock_is_pinned_and_restored():
    src = "{{ strftime_now('%Y-%m-%d') }}"
    token = set_clock(datetime.datetime(2020, 1, 2))
    try:
        assert tpl(src).render([]) == "2020-01-02"
    finally:
        reset_clock(token)
    assert tpl(src).render([]) != "2020-01-02"


def test_clock_does_not_leak_between_threads():
    """Time invariance pins a clock; a global would corrupt parallel workers"""
    src = "{{ strftime_now('%Y') }}"

    def render_with(year: int) -> str:
        token = set_clock(datetime.datetime(year, 6, 1))
        try:
            return tpl(src).render([])
        finally:
            reset_clock(token)

    years = [2001, 2002, 2003, 2004, 2005, 2006, 2007, 2008]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        got = list(pool.map(render_with, years))
    assert got == [str(y) for y in years]


def test_compile_cache_is_bounded():
    """`--audit` walks every revision of every repo; an unbounded cache pins them all"""
    for i in range(R._COMPILE_CACHE_MAX + 50):
        tpl(f"{{{{ {i} }}}}").render([])
    assert len(R._COMPILED) <= R._COMPILE_CACHE_MAX


def test_compile_cache_still_returns_correct_output_after_eviction():
    first = "{{ 'first' }}"
    assert tpl(first).render([]) == "first"
    for i in range(R._COMPILE_CACHE_MAX + 10):
        tpl(f"{{{{ {i} }}}}").render([])
    assert tpl(first).render([]) == "first"


def test_template_from_path_uses_the_stem_as_name(tmp_path: pathlib.Path):
    p = tmp_path / "my-model.jinja"
    p.write_text("hi", encoding="utf-8")
    assert Template.from_path(p).name == "my-model"


def test_load_all_is_sorted_and_deterministic():
    a = [t.name for t in load_all()]
    b = [t.name for t in load_all()]
    assert a == b == sorted(a)
