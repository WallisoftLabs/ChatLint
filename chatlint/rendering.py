"""One render pass per (template, shape), shared by every property.

Six properties each need some subset of the same prompts. Rendered
independently they duplicate the work about fivefold, which is invisible at 63
templates and dominant at several hundred. A `Rendering` computes each distinct
prompt once and hands the same string to every property that asks for it.

It is deliberately short-lived: the caller builds one per (template, shape) and
drops it. Caching every prompt for a whole corpus would cost hundreds of
megabytes to save work that is already done.
"""

from __future__ import annotations

import datetime

from .render import Template, TemplateError, reset_clock, set_clock
from .shapes import Shape

# The only way a template can observe the current time is the `strftime_now`
# shim: the sandbox has no imports and no other clock in its globals. So a
# template whose source never names it renders identically at any clock, and
# the two dates time invariance compares can share one cache entry. This is a
# deduplication, not a heuristic -- it cannot change a verdict.
_CLOCK_FN = "strftime_now"


class Rendering:
    """Every prompt one (template, shape) produces, computed on demand once."""

    __slots__ = ("_last", "_seq", "_uses_clock", "shape", "template")

    def __init__(self, template: Template, shape: Shape):
        self.template = template
        self.shape = shape
        self._uses_clock = _CLOCK_FN in template.source
        self._seq: dict[datetime.datetime | None, tuple[list[str], str | None]] = {}
        self._last: dict[tuple[bool, datetime.datetime | None], tuple[str | None, str | None]] = {}

    def _key(self, clock: datetime.datetime | None) -> datetime.datetime | None:
        return clock if self._uses_clock else None

    def _render(self, messages: list[dict], agp: bool, clock: datetime.datetime | None) -> str:
        token = set_clock(clock)
        try:
            return self.template.render(
                messages,
                tools=self.shape.tools,
                add_generation_prompt=agp,
                **self.shape.kwargs,
            )
        finally:
            reset_clock(token)

    def sequence(self, clock: datetime.datetime | None = None) -> tuple[list[str], str | None]:
        """Render every snapshot in order. Returns (prompts, first_error)."""
        key = self._key(clock)
        hit = self._seq.get(key)
        if hit is not None:
            return hit

        prompts: list[str] = []
        err: str | None = None
        for snap in self.shape.snapshots:
            try:
                prompts.append(self._render(snap, True, key))
            except TemplateError as exc:
                err = str(exc)
                break
        self._seq[key] = (prompts, err)
        return prompts, err

    def final(
        self, add_generation_prompt: bool = True, clock: datetime.datetime | None = None
    ) -> tuple[str | None, str | None]:
        """Render the last snapshot. Returns (prompt, error)."""
        key = self._key(clock)
        if add_generation_prompt:
            prompts, err = self.sequence(key)
            if err:
                return None, err
            return prompts[-1], None

        cache_key = (add_generation_prompt, key)
        hit = self._last.get(cache_key)
        if hit is not None:
            return hit

        try:
            out = (self._render(self.shape.snapshots[-1], add_generation_prompt, key), None)
        except TemplateError as exc:
            out = (None, str(exc))
        self._last[cache_key] = out
        return out


def rendering_for(template: Template, shape: Shape, given: Rendering | None = None) -> Rendering:
    """Reuse the caller's Rendering when there is one, else build a throwaway.

    Lets every property keep the plain `(template, shape)` signature while the
    batch runners hand down a shared instance.
    """
    if given is not None:
        return given
    return Rendering(template, shape)
