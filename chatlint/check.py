"""The CI gate: run one template against every shape and exit nonzero on defects.

Designed to sit in a model repo's CI on any change to chat_template.jinja. It has
to be usable as a hard gate, which means it cannot fail on everything arguable.
So findings are tiered.

An error is something no vendor would defend: the template crashes on a payload
the OpenAI schema permits, emits structurally malformed output, leaks a Python
repr into the token stream, or rewrites conversation history the model was already
conditioned on.

A warning is something that might be deliberate. Dropping a prefill marker costs
a few tokens of cache and some templates do it knowingly. Stamping the date into
the system prompt is a real cache hazard and also a real product decision. These
are reported and do not fail the build unless --strict is passed.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass

from .properties import ERROR, FAIL, SKIP, Result, all_properties
from .render import Template
from .rendering import Rendering
from .shapes import Shape, all_shapes

ERROR_TIER = "error"
WARN_TIER = "warning"


# Shapes whose failures are advisory. Two reasons qualify, and only these two.
#
# `convention`: the ecosystem, not the template, carries the convention.
# Content-as-list-of-parts is legal under the OpenAI schema, but most serving
# stacks flatten text parts to a string before rendering, precisely because so
# many templates assume `str`. A template that cannot handle the list is missing
# a capability rather than shipping a production defect.
#
# `constraint`: the model itself documents the restriction. Mistral requires
# strict user/assistant alternation and Gemma 2 has no system role. Reporting
# those as defects would mean reporting a model for being what it says it is.
#
# Both must stay out of the error tier. A gate that fails on everything arguable
# gets switched off, and counting these as errors would inflate every headline
# number here and invite the whole board to be discounted.
ADVISORY_TAGS = frozenset({"convention", "constraint"})


@functools.lru_cache(maxsize=1)
def _advisory_shapes() -> frozenset[str]:
    """Cached: `tier` consults it once per check, and a board runs millions."""
    return frozenset(s.name for s in all_shapes() if s.tags & ADVISORY_TAGS)


def tier(result: Result) -> str | None:
    """Severity of one finding, or None if it is not a finding."""
    if result.verdict not in (FAIL, ERROR):
        return None
    if result.shape in _advisory_shapes():
        return WARN_TIER
    if result.prop == "renders":
        return ERROR_TIER
    if result.prop in ("marker_balance", "no_repr_leak"):
        return ERROR_TIER
    if result.prop == "prefix_stability":
        return ERROR_TIER if result.metrics.get("kind") == "history_rewrite" else WARN_TIER
    if result.prop == "content_order":
        return ERROR_TIER if result.metrics.get("kind") == "dropped" else WARN_TIER
    return WARN_TIER


# Only counts against a template when it is the template's fault. marker_balance
# skips when no open/close pairs can be discovered in the source, which is a limit
# of the discovery heuristic, not a defect.
def _is_own_fault_skip(result: Result) -> bool:
    return result.verdict == SKIP and result.detail.startswith("did not render")


@dataclass
class Report:
    template: str
    errors: list[Result]
    warnings: list[Result]
    passed: int
    applicable: int

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def score(self) -> float:
        return self.passed / self.applicable if self.applicable else 0.0


def check(template: Template, shapes: list[Shape] | None = None) -> Report:
    shapes = shapes if shapes is not None else all_shapes()
    props = all_properties()
    errors: list[Result] = []
    warnings: list[Result] = []
    passed = 0
    applicable = 0

    for shape in shapes:
        rendering = Rendering(template, shape)
        for prop in props:
            r = prop(template, shape, rendering)
            t = tier(r)
            if t == ERROR_TIER:
                errors.append(r)
            elif t == WARN_TIER:
                warnings.append(r)
            if r.verdict == SKIP and not _is_own_fault_skip(r):
                continue
            applicable += 1
            if r.verdict not in (FAIL, ERROR, SKIP):
                passed += 1

    return Report(
        template=template.name,
        errors=errors,
        warnings=warnings,
        passed=passed,
        applicable=applicable,
    )


def render_report(report: Report, show: int = 12, strict: bool = False) -> str:
    lines: list[str] = []
    verdict = "FAIL" if report.errors or (strict and report.warnings) else "PASS"
    lines.append(
        f"{verdict}  {report.template}   score {report.passed}/{report.applicable} "
        f"({100 * report.score:.0f}%)   {len(report.errors)} errors, {len(report.warnings)} warnings"
    )

    for label, items in (("error", report.errors), ("warning", report.warnings)):
        if not items:
            continue
        lines.append("")
        lines.append(f"--- {len(items)} {label}{'s' if len(items) != 1 else ''} ---")
        for r in items[:show]:
            head = f"  [{label}] {r.prop} / {r.shape}"
            lines.append(head)
            for detail_line in r.detail.splitlines():
                lines.append(f"        {detail_line}")
        if len(items) > show:
            lines.append(f"  ... and {len(items) - show} more")
    return "\n".join(lines)
