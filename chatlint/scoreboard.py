"""Generate the public scoreboard.

A composite score invites gaming and hides which defect a template has, so the
board reports the per-property breakdown next to the number. The number exists
because a board without one does not get read.

Scoring rule, stated so it can be argued with:

- The denominator is every check that applies to the template. A check is skipped
  and excluded only when the suite cannot judge it -- marker_balance on a template
  whose special tokens the pair-discovery heuristic cannot parse.
- A crash in `renders` cascades: the downstream properties on that shape cannot be
  evaluated. Those skips stay in the denominator and count as failures, because a
  template that will not render is not thereby exempt.
"""

from __future__ import annotations

from .check import check
from .render import Template
from .shapes import all_shapes

PROPERTY_ORDER = [
    "renders",
    "marker_balance",
    "no_repr_leak",
    "prefix_stability",
    "content_order",
    "time_invariance",
]

SHORT = {
    "renders": "renders",
    "marker_balance": "markers",
    "no_repr_leak": "literals",
    "prefix_stability": "prefix",
    "content_order": "order",
    "time_invariance": "time",
}


def row(template: Template, index: dict | None = None) -> dict:
    report = check(template)
    by_prop: dict[str, int] = {}
    for r in report.errors + report.warnings:
        by_prop[r.prop] = by_prop.get(r.prop, 0) + 1
    meta = (index or {}).get(template.name, {})
    return {
        "template": template.name,
        "score": report.score,
        "passed": report.passed,
        "applicable": report.applicable,
        "errors": len(report.errors),
        "warnings": len(report.warnings),
        "by_property": by_prop,
        # One row is one distinct template. `models` is how many repositories on
        # the Hub ship that exact template, which is the number that says how
        # much of the ecosystem a finding actually reaches.
        "models": 1 + len(meta.get("aliases", [])),
        "repo": meta.get("repo"),
    }


def build(templates: list[Template]) -> list[dict]:
    from .fetch import load_index

    index = load_index()
    rows = [row(t, index) for t in templates]
    rows.sort(key=lambda r: (-r["score"], r["errors"], -r["models"], r["template"].lower()))
    return rows


def to_markdown(rows: list[dict]) -> str:
    shapes = len(all_shapes())
    clean = [r for r in rows if r["errors"] == 0 and r["warnings"] == 0]
    no_errors = [r for r in rows if r["errors"] == 0]
    models = sum(r["models"] for r in rows)
    failing_models = sum(r["models"] for r in rows if r["errors"])
    checks = len(rows) * shapes * len(PROPERTY_ORDER)

    out: list[str] = []
    out.append("# ChatLint scoreboard")
    out.append("")
    out.append(
        f"{len(rows)} distinct chat templates, shipped across {models} model repositories, "
        f"against {shapes} conversation shapes and {len(PROPERTY_ORDER)} properties. "
        f"{checks:,} checks."
    )
    out.append("")
    out.append(f"- **{len(clean)} / {len(rows)}** templates are clean: no errors, no warnings.")
    out.append(f"- **{len(no_errors)} / {len(rows)}** have no errors.")
    out.append(
        f"- **{len(rows) - len(no_errors)} / {len(rows)}** would fail a CI gate today, "
        f"covering {failing_models} of the {models} repositories."
    )
    out.append("")
    out.append(
        "One row is one distinct template. Identical templates are not scored twice; "
        "`models` is how many repositories ship that exact file. "
        "A cell shows the number of findings for that property, and blank means clean."
    )
    out.append("")

    header = "| template | models | score | " + " | ".join(SHORT[p] for p in PROPERTY_ORDER) + " |"
    sep = "| --- | ---: | --- | " + " | ".join("---" for _ in PROPERTY_ORDER) + " |"
    out.append(header)
    out.append(sep)
    for r in rows:
        cells = []
        for p in PROPERTY_ORDER:
            n = r["by_property"].get(p, 0)
            cells.append(str(n) if n else "")
        badge = "clean" if r["errors"] == 0 and r["warnings"] == 0 else f"{100 * r['score']:.0f}%"
        out.append(
            f"| `{r['template']}` | {r['models']} | {badge} | " + " | ".join(cells) + " |"
        )

    out.append("")
    out.append("## What each column means")
    out.append("")
    out.append("| column | property | severity |")
    out.append("| --- | --- | --- |")
    out.append("| renders | renders at all given only what an OpenAI-compatible server sends | error |")
    out.append("| markers | every opened turn marker is closed exactly once | error |")
    out.append("| literals | no Python repr (`None`, `True`, dict reprs) reaches the prompt | error |")
    out.append(
        "| prefix | prompt N+1 extends prompt N rather than rewriting it | "
        "error if history is rewritten, else warning |"
    )
    out.append(
        "| order | message text appears in the order it was sent | error if text is dropped, else warning |"
    )
    out.append("| time | the same conversation renders identically on two different days | warning |")
    return "\n".join(out)
