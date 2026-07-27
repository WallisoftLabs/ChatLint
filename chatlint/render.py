"""Render chat templates the way a serving stack does.

Mirrors transformers' `_compile_jinja_template`: the same sandbox, the same
block-trimming flags, the same three shims. Divergence here would show up as
findings that only exist in this harness, which is worse than no findings.
"""

from __future__ import annotations

import contextvars
import datetime
import json
import pathlib
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

import jinja2
import jinja2.ext
from jinja2 import nodes
from jinja2.sandbox import ImmutableSandboxedEnvironment

PACKAGE_ROOT = pathlib.Path(__file__).resolve().parent
TEMPLATE_DIR = PACKAGE_ROOT / "templates"


class TemplateError(Exception):
    """A template refused to render. Carries the template's own message."""


class _GenerationTag(jinja2.ext.Extension):
    """Support `{% generation %}...{% endgeneration %}`.

    transformers uses this to mark assistant spans for loss masking. It has no
    effect on the rendered string, but templates that use it fail to compile
    without it.
    """

    tags = {"generation"}

    def parse(self, parser):
        lineno = next(parser.stream).lineno
        body = parser.parse_statements(("name:endgeneration",), drop_needle=True)
        return nodes.CallBlock(self.call_method("_noop"), [], [], body).set_lineno(lineno)

    def _noop(self, caller):
        return caller()


def _tojson(
    x: Any,
    ensure_ascii: bool = False,
    indent: int | None = None,
    separators: tuple[str, str] | None = None,
    sort_keys: bool = False,
) -> str:
    """The full signature transformers exposes, not a subset.

    Templates in the wild call `tojson(separators=(',', ':'))` to render compact
    tool arguments. Accepting fewer keywords than transformers does turns a
    working template into a fabricated crash, which is the one failure mode this
    harness cannot afford.
    """
    return json.dumps(
        x, ensure_ascii=ensure_ascii, indent=indent, separators=separators, sort_keys=sort_keys
    )


def _raise_exception(message: str) -> None:
    raise TemplateError(message)


# A context variable rather than a module global so time invariance can render
# the same conversation "on" two different days from parallel workers without
# one worker's clock leaking into another's render.
_CLOCK: contextvars.ContextVar[datetime.datetime | None] = contextvars.ContextVar(
    "chatlint_clock", default=None
)


def _strftime_now(fmt: str) -> str:
    now = _CLOCK.get() or datetime.datetime.now()
    return now.strftime(fmt)


def set_clock(when: datetime.datetime | None):
    """Pin the clock templates see. Returns the token needed to restore it."""
    return _CLOCK.set(when)


def reset_clock(token) -> None:
    _CLOCK.reset(token)


def _build_env() -> jinja2.Environment:
    env = ImmutableSandboxedEnvironment(
        trim_blocks=True,
        lstrip_blocks=True,
        extensions=[jinja2.ext.loopcontrols, _GenerationTag],
    )
    env.filters["tojson"] = _tojson
    env.globals["raise_exception"] = _raise_exception
    env.globals["strftime_now"] = _strftime_now
    return env


_ENV = _build_env()

# Compiling is the expensive part and the suite renders each template hundreds
# of times, so results are cached. Bounded because `chatlint --audit` walks
# every revision of every tracked repo, and an unbounded cache would pin all of
# them, plus their source text as keys, for the life of the process.
_COMPILE_CACHE_MAX = 256
_COMPILED: OrderedDict[str, Any] = OrderedDict()
_COMPILE_LOCK = threading.Lock()


def _compile(source: str):
    with _COMPILE_LOCK:
        hit = _COMPILED.get(source)
        if hit is not None:
            _COMPILED.move_to_end(source)
            return hit
    compiled = _ENV.from_string(source)
    with _COMPILE_LOCK:
        _COMPILED[source] = compiled
        _COMPILED.move_to_end(source)
        while len(_COMPILED) > _COMPILE_CACHE_MAX:
            _COMPILED.popitem(last=False)
    return compiled


@dataclass(frozen=True)
class Template:
    name: str
    source: str

    @classmethod
    def from_path(cls, path) -> Template:
        p = pathlib.Path(path)
        return cls(name=p.stem, source=p.read_text(encoding="utf-8"))

    def render(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        add_generation_prompt: bool = True,
        **extra: Any,
    ) -> str:
        """Render one prompt. Only passes what an OpenAI-compatible server passes.

        Templates that need more than this are a finding, not a harness bug: a
        generic client has no way to know about them.
        """
        try:
            compiled = _compile(self.source)
        except jinja2.TemplateError as exc:
            raise TemplateError(f"compile: {type(exc).__name__}: {exc}") from exc
        ctx: dict[str, Any] = {
            "messages": messages,
            "add_generation_prompt": add_generation_prompt,
            "bos_token": "<s>",
            "eos_token": "</s>",
        }
        if tools is not None:
            ctx["tools"] = tools
        ctx.update(extra)
        try:
            return compiled.render(**ctx)
        except TemplateError:
            raise
        except jinja2.TemplateError as exc:
            raise TemplateError(f"{type(exc).__name__}: {exc}") from exc
        except RecursionError as exc:
            raise TemplateError(f"RecursionError: {exc}") from exc
        except Exception as exc:  # templates reach into Python freely
            raise TemplateError(f"{type(exc).__name__}: {exc}") from exc


def load_all(directory: str | pathlib.Path | None = None) -> list[Template]:
    """Load the bundled corpus, or a directory of templates if one is given.

    Defaults to the templates packaged alongside this module rather than a
    CWD-relative path, so an installed `chatlint` finds its corpus from any
    working directory.
    """
    root = pathlib.Path(directory) if directory is not None else TEMPLATE_DIR
    return [Template.from_path(p) for p in sorted(root.glob("*.jinja"), key=lambda p: p.stem)]
