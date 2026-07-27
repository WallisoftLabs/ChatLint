"""Score the suite against labelled pairs.

For each (broken, fixed) pair the suite should do two things. Separate them: some
check must change verdict. And improve: the change must be fail -> pass, because
a vendor fix that makes a property newly fail means either the fix regressed or
the property is wrong. Both are worth knowing.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .history import Pair
from .properties import FAIL, PASS, all_properties
from .render import Template
from .rendering import Rendering
from .shapes import Shape, all_shapes


@dataclass
class PairScore:
    pair: str
    repo: str
    title: str
    fixed: list[tuple[str, str]] = field(default_factory=list)  # (prop, shape) fail -> pass
    broke: list[tuple[str, str]] = field(default_factory=list)  # (prop, shape) pass -> fail
    other: list[tuple[str, str]] = field(default_factory=list)  # any other verdict change
    unresolved: list[str] = field(default_factory=list)  # props failing on both sides

    @property
    def separated(self) -> bool:
        return bool(self.fixed or self.broke or self.other)


def score(pair: Pair, shapes: list[Shape] | None = None) -> PairScore:
    shapes = shapes if shapes is not None else all_shapes()
    props = all_properties()
    before = Template(name=f"{pair.name}~before", source=pair.before.source)
    after = Template(name=f"{pair.name}~after", source=pair.after.source)

    out = PairScore(pair=pair.name, repo=pair.repo, title=pair.after.title)
    both_fail: set[str] = set()
    for shape in shapes:
        r_before = Rendering(before, shape)
        r_after = Rendering(after, shape)
        for prop in props:
            a = prop(before, shape, r_before)
            b = prop(after, shape, r_after)
            key = (a.prop, shape.name)
            if a.verdict == b.verdict:
                if a.verdict == FAIL:
                    both_fail.add(a.prop)
                continue
            if a.verdict == FAIL and b.verdict == PASS:
                out.fixed.append(key)
            elif a.verdict == PASS and b.verdict == FAIL:
                out.broke.append(key)
            else:
                out.other.append(key)
    out.unresolved = sorted(both_fail)
    return out


def coverage(pairs: list[Pair], shapes: list[Shape] | None = None) -> tuple[list[PairScore], dict]:
    scores = [score(p, shapes) for p in pairs]
    n = len(scores) or 1
    return scores, {
        "pairs": len(scores),
        "separated": sum(1 for s in scores if s.separated),
        "separated_frac": sum(1 for s in scores if s.separated) / n,
        "with_regression": sum(1 for s in scores if s.broke),
    }
