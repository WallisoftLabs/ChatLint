"""Properties a chat template has to satisfy for a local agent to work.

The load-bearing one is prefix stability. At step k the model was shown prompt
P_k and committed to some continuation. At step k+1 the stack renders P_k+1.
If P_k is not a literal prefix of P_k+1, the template rewrote text the model had
already been conditioned on, which invalidates every cached KV entry AND leaves
the model reading a history it never produced. One violation, both bugs.

The check is deliberately conservative. Templates that drop prior reasoning from
history still pass, because that edit lands after the generation prompt and so
cannot corrupt an earlier prefix. Only rewrites of already-committed text fire.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from .render import Template, TemplateError
from .rendering import Rendering, rendering_for
from .shapes import Shape

Verdict = str
PASS: Verdict = "pass"
FAIL: Verdict = "fail"
ERROR: Verdict = "error"
SKIP: Verdict = "skip"


@dataclass
class Result:
    template: str
    shape: str
    prop: str
    verdict: Verdict
    detail: str = ""
    metrics: dict = field(default_factory=dict)


# Two very different defects wear the same symptom, and the severity tier turns
# on telling them apart.
#
# A prefill marker is the generation prompt appending something the history path
# never emits again -- `<think>`, an assistant-start token, Gemma 4's
# `<|channel>thought`. Real, but it costs a few tokens of cache and some
# templates do it knowingly, so it is a warning.
#
# A history rewrite is the template altering conversation the model was already
# conditioned on. That costs the whole suffix and feeds the model a past it never
# produced, so it is an error.
#
# The precise test renders the same snapshot with and without a generation
# prompt. The difference between the two is, by construction, exactly the
# generation prompt. If everything the next turn failed to carry forward lies
# inside it, nothing but a marker was lost.
TAIL_CHARS = 64


def classify(common: int, prev_len: int) -> str:
    """Fallback for when the generation prompt cannot be isolated.

    Used only if the template refuses to render without a generation prompt, in
    which case there is nothing exact to compare against.
    """
    return "tail_marker" if prev_len - common <= TAIL_CHARS else "history_rewrite"


def classify_divergence(lost: str, generation_prompt: str | None, common: int, prev_len: int) -> str:
    """Was the lost text only the generation prompt, or was it conversation?"""
    if generation_prompt is None:
        return classify(common, prev_len)
    if len(lost) <= len(generation_prompt) and generation_prompt.endswith(lost):
        return "tail_marker"
    return "history_rewrite"


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def _divergence_report(earlier: str, later: str) -> str:
    common = _common_prefix(earlier, later)
    lost = len(earlier) - common
    window = 70
    start = max(0, common - window)
    return (
        f"agree for {common} of {len(earlier)} chars; {lost} chars of the previous "
        f"prompt ({100 * lost / max(1, len(earlier)):.1f}%) are invalidated\n"
        f"      context: ...{earlier[start:common]!r}\n"
        f"      turn N  : {earlier[common:common + window]!r}\n"
        f"      turn N+1: {later[common:common + window]!r}"
    )


def check_renders(template: Template, shape: Shape, rendering: Rendering | None = None) -> Result:
    """Does the template render this shape at all, given only standard inputs?"""
    _, err = rendering_for(template, shape, rendering).sequence()
    if err:
        return Result(template.name, shape.name, "renders", ERROR, err)
    return Result(template.name, shape.name, "renders", PASS)


def _generation_prompt(template: Template, shape: Shape, index: int) -> str | None:
    """The text a generation prompt adds to snapshot `index`, or None if unknowable.

    Rendered only when a divergence has already been found, so the extra render
    costs nothing on a template that passes.
    """
    messages = shape.snapshots[index]
    try:
        with_gen = template.render(messages, tools=shape.tools, add_generation_prompt=True)
        without_gen = template.render(messages, tools=shape.tools, add_generation_prompt=False)
    except TemplateError:
        return None
    if not with_gen.startswith(without_gen):
        return None
    return with_gen[len(without_gen) :]


def check_prefix_stability(template: Template, shape: Shape, rendering: Rendering | None = None) -> Result:
    """Each rendered prompt must extend the previous one, never rewrite it."""
    prompts, err = rendering_for(template, shape, rendering).sequence()
    if err:
        return Result(template.name, shape.name, "prefix_stability", SKIP, "did not render")
    for k in range(len(prompts) - 1):
        prev, nxt = prompts[k], prompts[k + 1]
        if not nxt.startswith(prev):
            common = _common_prefix(prev, nxt)
            kind = classify_divergence(
                prev[common:], _generation_prompt(template, shape, k), common, len(prev)
            )
            detail = f"snapshot {k} is not a prefix of snapshot {k + 1} [{kind}]\n      " + _divergence_report(  # noqa: E501
                prev, nxt
            )
            return Result(
                template.name,
                shape.name,
                "prefix_stability",
                FAIL,
                detail,
                metrics={
                    "kind": kind,
                    "common": common,
                    "prev_len": len(prev),
                    "lost": len(prev) - common,
                    "lost_frac": (len(prev) - common) / max(1, len(prev)),
                },
            )
    return Result(template.name, shape.name, "prefix_stability", PASS)


DAY_A = datetime.datetime(2026, 7, 27, 9, 0, 0)
DAY_B = datetime.datetime(2026, 11, 3, 9, 0, 0)


def check_time_invariance(template: Template, shape: Shape, rendering: Rendering | None = None) -> Result:
    """The same conversation must render identically on two different days.

    A template that stamps the current date into the prompt silently invalidates
    every persisted prefix cache whenever the clock rolls over.
    """
    r = rendering_for(template, shape, rendering)
    a, err_a = r.sequence(DAY_A)
    b, err_b = r.sequence(DAY_B)

    if err_a or err_b:
        return Result(template.name, shape.name, "time_invariance", SKIP, "did not render")
    for k, (pa, pb) in enumerate(zip(a, b, strict=False)):
        if pa != pb:
            return Result(
                template.name,
                shape.name,
                "time_invariance",
                FAIL,
                f"snapshot {k} differs across dates\n      " + _divergence_report(pa, pb),
            )
    return Result(template.name, shape.name, "time_invariance", PASS)


BASE_PROPERTIES = [check_renders, check_prefix_stability, check_time_invariance]


def all_properties() -> list:
    """Base properties plus the structural ones.

    Imported lazily: structure.py imports Result and the verdict constants from
    here, so a module-level import would be circular.
    """
    from .structure import STRUCTURAL_PROPERTIES

    return BASE_PROPERTIES + STRUCTURAL_PROPERTIES


def run(templates: list[Template], shapes: list[Shape], properties: list | None = None) -> list[Result]:
    props = properties if properties is not None else all_properties()
    results: list[Result] = []
    for t in templates:
        for s in shapes:
            r = Rendering(t, s)
            for prop in props:
                results.append(prop(t, s, r))
    return results
