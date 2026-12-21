"""Shared fixtures

Synthetic templates are the backbone of these tests. A property is only worth
shipping if it fires on a template that is definitely broken and stays quiet on
one that is definitely fine, and the only way to know which is which is to write
both by hand. Real templates are used for regression locking, not for deciding
whether a detector works
"""

from __future__ import annotations

import pathlib

import pytest

from chatlint.render import PACKAGE_ROOT, Template, load_all
from chatlint.shapes import all_shapes

CACHE = PACKAGE_ROOT / "_cache"


def tpl(source: str, name: str = "synthetic") -> Template:
    return Template(name=name, source=source)


# A minimal template that is correct on every property: balanced markers, JSON
# encoding for arguments, content emitted in order, no clock
GOOD_SOURCE = """\
{%- for m in messages -%}
<|start|>{{ m.role }}
{%- if m.content is string %}
{{ m.content }}
{%- elif m.content is iterable and m.content is not string %}
{%- for part in m.content %}{% if part.text is defined %}
{{ part.text }}{% endif %}{% endfor %}
{%- endif %}
{%- if m.tool_calls %}
{%- for tc in m.tool_calls %}
{{ tc.function.name }}({{ tc.function.arguments | default({}, true) | tojson }})
{%- endfor %}
{%- endif %}
<|end|>
{%- endfor -%}
{%- if add_generation_prompt -%}
<|start|>assistant
{%- endif -%}
"""


@pytest.fixture(scope="session")
def good():
    return tpl(GOOD_SOURCE, "good")


@pytest.fixture(scope="session")
def shapes():
    return all_shapes()


@pytest.fixture(scope="session")
def corpus():
    return load_all()


def cached(sha_prefix: str, repo: str = "google__gemma-4-31B-it") -> Template:
    """A real historical template revision, from the audit cache"""
    matches = sorted(CACHE.glob(f"tpl__{repo}__{sha_prefix}*.jinja"))
    if not matches:
        pytest.skip(f"revision {repo}@{sha_prefix} not in the local cache")
    return Template.from_path(matches[0])


def shape_named(name: str):
    for s in all_shapes():
        if s.name == name:
            return s
    raise AssertionError(f"no shape named {name!r}")


def pytest_addoption(parser):
    parser.addoption(
        "--corpus-slow",
        action="store_true",
        help="run the whole-corpus invariant sweep, which is the slow one",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: whole-corpus sweeps")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--corpus-slow"):
        return
    skip = pytest.mark.skip(reason="needs --corpus-slow")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)


__all__ = ["CACHE", "GOOD_SOURCE", "cached", "pathlib", "shape_named", "tpl"]
