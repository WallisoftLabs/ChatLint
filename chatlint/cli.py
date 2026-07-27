"""Run the conformance suite and report."""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import sys

from .properties import ERROR, FAIL, PASS, SKIP, Result, run
from .render import Template, load_all
from .shapes import all_shapes


def summarise(results: list[Result]) -> dict:
    by_prop: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in results:
        by_prop[r.prop][r.verdict] += 1

    templates = {r.template for r in results}
    bad_templates: dict[str, set[str]] = collections.defaultdict(set)
    for r in results:
        if r.verdict in (FAIL, ERROR):
            bad_templates[r.prop].add(r.template)

    return {
        "templates": len(templates),
        "shapes": len({r.shape for r in results}),
        "checks": len(results),
        "by_property": {p: dict(c) for p, c in by_prop.items()},
        "templates_affected": {p: sorted(t) for p, t in bad_templates.items()},
    }


# Repos whose template history is public and has more than one revision.
AUDIT_REPOS = [
    "google/gemma-4-31B-it",
    "Qwen/Qwen3-8B",
    "Qwen/Qwen2.5-7B-Instruct",
    "Qwen/Qwen3-Coder-30B-A3B-Instruct",
    "MiniMaxAI/MiniMax-M2",
    "openai/gpt-oss-20b",
    "mistralai/Mistral-Small-24B-Instruct-2501",
    "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
    "swiss-ai/Apertus-8B-Instruct-2509",
    "NousResearch/Hermes-3-Llama-3.1-8B",
    "ibm-granite/granite-3.3-8b-instruct",
    "moonshotai/Kimi-K2-Instruct",
    "Qwen/Qwen3-235B-A22B-Instruct-2507",
]


def audit_pairs(show: int) -> int:
    """Score the suite against vendor template fixes, which are the ground truth."""
    from .audit import coverage
    from .history import harvest

    pairs = harvest(AUDIT_REPOS)
    scores, summary = coverage(pairs)

    print(f"{summary['pairs']} labelled (broken, fixed) pairs from {len(AUDIT_REPOS)} repos\n")
    print(f"{'pair':38s} {'sep':4s} {'detected':9s} {'regressed':9s} vendor's own title")
    for s in scores:
        print(
            f"{s.pair:38s} {'YES' if s.separated else '--':4s} {len(s.fixed):<9d} "
            f"{len(s.broke):<9d} {s.title[:40]}"
        )

    by_prop_fixed: collections.Counter = collections.Counter()
    by_prop_broke: collections.Counter = collections.Counter()
    for s in scores:
        by_prop_fixed.update(p for p, _ in s.fixed)
        by_prop_broke.update(p for p, _ in s.broke)

    print(
        f"\nseparated {summary['separated']}/{summary['pairs']} "
        f"({100 * summary['separated_frac']:.0f}%). "
        f"{summary['with_regression']} pairs where the vendor's fix newly broke a property."
    )
    print("\ndetected the vendor's fix (fail -> pass):")
    for p, n in by_prop_fixed.most_common():
        print(f"   {p:20s} {n:4d} checks")
    print("\nnewly failed after the vendor's fix (pass -> fail, i.e. the fix introduced this):")
    for p, n in by_prop_broke.most_common():
        print(f"   {p:20s} {n:4d} checks")

    missed = [s for s in scores if not s.separated]
    if missed:
        print(f"\n--- {len(missed)} pairs the suite cannot tell apart, showing {min(show, len(missed))} ---")
        print("    each one is a property or shape this suite is still missing")
        for s in missed[:show]:
            print(f"    {s.pair:34s} {s.title[:60]}")
    return 0


def cmd_check(args) -> int:
    """The CI gate. One template in, nonzero exit on defects."""
    from .check import check, render_report

    paths = args.template
    failed = False
    for i, path in enumerate(paths):
        template = Template.from_path(path)
        report = check(template)
        if i:
            print()
        print(render_report(report, show=args.show, strict=args.strict))
        if report.errors or (args.strict and report.warnings):
            failed = True
    return 1 if failed else 0


FAMILIES_OF_INTEREST = [
    # Recent or niche releases that download counts bury, but which people are
    # actually running. Fetched explicitly so the board covers them.
    "poolside/Laguna-S-2.1",
    "poolside/Laguna-XS-2.1",
    "google/gemma-4-31B-it",
    "google/gemma-3-27b-it",
    "google/gemma-2-9b-it",
    "Qwen/Qwen3-235B-A22B-Instruct-2507",
    "Qwen/Qwen3-Coder-30B-A3B-Instruct",
    "Qwen/Qwen3-8B",
    "Qwen/Qwen2.5-7B-Instruct",
    "swiss-ai/Apertus-8B-Instruct-2509",
    "swiss-ai/Apertus-70B-Instruct-2509",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "moonshotai/Kimi-K2-Instruct",
    "zai-org/GLM-4.6",
    "MiniMaxAI/MiniMax-M2",
    "deepseek-ai/DeepSeek-V3.2-Exp",
    "mistralai/Mistral-Small-3.2-24B-Instruct-2506",
    "meta-llama/Llama-3.3-70B-Instruct",
    "ibm-granite/granite-4.0-h-small",
    "nvidia/NVIDIA-Nemotron-Nano-9B-v2",
    "LiquidAI/LFM2-8B-A1B",
    "HuggingFaceTB/SmolLM3-3B",
]


def cmd_fetch(args) -> int:
    """Rebuild the corpus from llama.cpp and the Hub."""
    import os

    from .fetch import build, write

    token = args.token or os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    corpus = build(
        want=args.want,
        token=token,
        include_llama_cpp=not args.no_llama_cpp,
        extra_repos=FAMILIES_OF_INTEREST,
        workers=args.workers,
        progress=lambda m: print(m, flush=True),
    )
    n = write(corpus)
    covered = sum(1 + len(e.aliases) for e in corpus.entries)
    print(f"\nwrote {n} distinct chat templates covering {covered} model repositories")
    return 0


def cmd_scoreboard(args) -> int:
    from .scoreboard import build, to_markdown

    templates = load_all(args.templates)
    rows = build(templates)
    text = to_markdown(rows)
    if args.out:
        pathlib.Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {args.out} ({len(rows)} templates)")
    else:
        print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="chatlint")
    sub = ap.add_subparsers(dest="cmd")

    p_check = sub.add_parser("check", help="CI gate: check one chat template, exit nonzero on defects")
    p_check.add_argument("template", nargs="+", help="path(s) to a chat_template.jinja")
    p_check.add_argument("--strict", action="store_true", help="treat warnings as errors")
    p_check.add_argument("--show", type=int, default=12)
    p_check.set_defaults(func=cmd_check)

    p_fetch = sub.add_parser("fetch", help="rebuild the corpus from llama.cpp and the Hub")
    p_fetch.add_argument("--want", type=int, default=1200, help="repos to consider per sort order")
    p_fetch.add_argument("--workers", type=int, default=12)
    p_fetch.add_argument("--token", help="Hugging Face token (or set HF_TOKEN)")
    p_fetch.add_argument("--no-llama-cpp", action="store_true", help="skip llama.cpp's bundled templates")
    p_fetch.set_defaults(func=cmd_fetch)

    p_board = sub.add_parser("scoreboard", help="generate the public scoreboard")
    p_board.add_argument(
        "--templates", default=None, help="directory of .jinja templates (default: the bundled corpus)"
    )
    p_board.add_argument("--out", help="write markdown here instead of stdout")
    p_board.set_defaults(func=cmd_scoreboard)

    ap.add_argument(
        "--templates", default=None, help="directory of .jinja templates (default: the bundled corpus)"
    )
    ap.add_argument("--property", action="append", help="only report this property")
    ap.add_argument("--show", type=int, default=6, help="how many failure details to print")
    ap.add_argument("--json", action="store_true", help="emit machine-readable summary")
    ap.add_argument(
        "--audit",
        action="store_true",
        help="score the suite against vendor template fixes instead of running it",
    )
    args = ap.parse_args(argv)

    if getattr(args, "func", None):
        return args.func(args)

    if args.audit:
        return audit_pairs(args.show)

    templates = load_all(args.templates)
    shapes = all_shapes()
    results = run(templates, shapes)
    if args.property:
        results = [r for r in results if r.prop in args.property]

    summary = summarise(results)
    if args.json:
        print(json.dumps(summary, indent=2))
        return 0

    print(f"{summary['templates']} templates x {summary['shapes']} shapes = {summary['checks']} checks\n")
    for prop, counts in summary["by_property"].items():
        n_pass = counts.get(PASS, 0)
        n_fail = counts.get(FAIL, 0)
        n_err = counts.get(ERROR, 0)
        n_skip = counts.get(SKIP, 0)
        affected = summary["templates_affected"].get(prop, [])
        print(
            f"{prop:18s} pass {n_pass:4d}  fail {n_fail:4d}  error {n_err:4d}  skip {n_skip:4d}"
            f"   ({len(affected)}/{summary['templates']} templates affected)"
        )

    for prop in summary["by_property"]:
        bad = [r for r in results if r.prop == prop and r.verdict in (FAIL, ERROR)]
        if not bad:
            continue
        print(f"\n--- {prop}: {len(bad)} failing checks, showing {min(args.show, len(bad))} ---")
        for r in bad[: args.show]:
            print(f"\n  {r.template}  [{r.shape}]\n      {r.detail}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
