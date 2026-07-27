"""Score any Hub chat template for Kimi K3 against K3's own renderer.

Kimi K3 is the rare case where a chat template can be checked for *equivalence*
rather than only for the properties a prompt must satisfy: the model ships its
reference renderer as importable Python, so there is an oracle. A template can
pass every structural check and still put a different token sequence in front of
the model, and only a diff against the reference will say so.

Defaults to the one real K3 template on the Hub. Pin the revision, because the
answer is only meaningful for the bytes that were actually measured.

    HF_TOKEN=... python findings/kimi-k3/compare_hub.py
    HF_TOKEN=... python findings/kimi-k3/compare_hub.py --repo some/repo --file chat_template.jinja

Exits nonzero if the template is not byte-exact with the reference, apart from the
`arguments`-as-JSON-string case that no Jinja template can reproduce (FINDINGS.md).
"""

from __future__ import annotations

import argparse
import hashlib
import pathlib
import random
import sys

import requests

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE))

from verify import KNOWN_DIVERGENCE, load_oracle, rand_conversation, rand_kwargs, rand_tools  # noqa: E402

KW = {"thinking": True, "thinking_effort": "max"}

# Behaviours the reference documents but that a port can plausibly miss. Each is a
# conversation any agent stack produces, not an adversarial edge case.
PROBES = [
    (
        "parallel tool results returned out of call order",
        [
            {"role": "user", "content": "weather and time?"},
            {"role": "assistant", "tool_calls": [
                {"id": "a", "type": "function",
                 "function": {"name": "get_weather", "arguments": {"city": "Zurich"}}},
                {"id": "b", "type": "function",
                 "function": {"name": "get_time", "arguments": {"tz": "CET"}}},
            ]},
            {"role": "tool", "tool_call_id": "b", "content": "14:00"},
            {"role": "tool", "tool_call_id": "a", "content": "18C"},
        ],
    ),
    (
        "tool result carrying a name that disagrees with the matched call",
        [
            {"role": "assistant", "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "get_weather", "arguments": {"city": "Zurich"}}},
            ]},
            {"role": "tool", "tool_call_id": "call_1", "name": "search", "content": "18C"},
        ],
    ),
    (
        "whitespace-only reasoning content",
        [{"role": "assistant", "reasoning_content": "   ", "content": "hi"}],
    ),
    (
        "tool declaration key order and separators",
        [{"role": "user", "content": "hi"}],
    ),
]

PROBE_TOOLS = [{
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get weather.",
        # Deliberately not in sorted order: the reference deep-sorts keys.
        "parameters": {"type": "object", "properties": {"zone": {"type": "string"},
                                                        "city": {"type": "string"}}},
    },
}]


def fetch(repo: str, revision: str, filename: str, token: str | None) -> str:
    headers = {"User-Agent": "chatlint-compare"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"https://huggingface.co/{repo}/raw/{revision}/{filename}"
    response = requests.get(url, headers=headers, timeout=60)
    response.raise_for_status()
    return response.text


def first_difference(reference: str, candidate: str) -> str:
    i = 0
    while i < min(len(reference), len(candidate)) and reference[i] == candidate[i]:
        i += 1
    return f"byte {i}\n      reference: {reference[i:i + 70]!r}\n      candidate: {candidate[i:i + 70]!r}"


def main() -> int:
    import os

    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default="unsloth/Kimi-K3")
    ap.add_argument("--revision", default="105c5bb3184fe1091d19301eb918e1c84349774e")
    ap.add_argument("--file", default="chat_template.jinja")
    ap.add_argument(
        "--local",
        help="check a local template instead. The same probes have to be survivable, "
        "or this script is measuring nothing",
    )
    ap.add_argument("--cases", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()

    from transformers.utils.chat_template_utils import _compile_jinja_template

    from chatlint.shapes import all_shapes

    oracle = load_oracle(HERE / "_encoding_k3.py")
    if args.local:
        path = pathlib.Path(args.local)
        source = path.read_text()
        origin = str(path)
    else:
        source = fetch(args.repo, args.revision, args.file, os.environ.get("HF_TOKEN"))
        origin = f"{args.repo}@{args.revision[:12]}/{args.file}"
    compiled = _compile_jinja_template(source)

    print("oracle:    moonshotai/Kimi-K3 encoding_k3.py (sha256 verified)")
    print(f"candidate: {origin}")
    print(f"           sha256 {hashlib.sha256(source.encode()).hexdigest()}")
    print()

    def reference(messages, tools, agp, kw):
        return "".join(
            s.text for s in oracle.build_chat_segments(
                messages, tools=tools, add_generation_prompt=agp, **kw
            )
        )

    def render(messages, tools, agp, kw):
        try:
            return compiled.render(messages=messages, tools=tools, add_generation_prompt=agp, **kw)
        except Exception as exc:
            return f"<{type(exc).__name__}: {exc}>"

    shapes = all_shapes()
    shape_exact = shape_total = 0
    diverged: dict[str, str] = {}
    for shape in shapes:
        for snap in shape.snapshots:
            for agp in (True, False):
                try:
                    ref = reference(snap, shape.tools, agp, KW)
                except Exception:
                    continue
                shape_total += 1
                got = render(snap, shape.tools, agp, KW)
                if ref == got:
                    shape_exact += 1
                elif shape.name not in diverged:
                    diverged[shape.name] = first_difference(ref, got)
    print(f"shapes:    {shape_exact}/{shape_total} renders byte-exact across {len(shapes)} shapes")

    rng = random.Random(args.seed)
    buckets = {"with tools": [0, 0], "without tools": [0, 0]}
    for _ in range(args.cases):
        messages = rand_conversation(rng)
        tools = rand_tools(rng)
        agp = rng.random() < 0.7
        kw = rand_kwargs(rng)
        try:
            ref = reference(messages, tools, agp, kw)
        except Exception:
            continue
        bucket = buckets["with tools" if tools else "without tools"]
        bucket[1] += 1
        if ref == render(messages, tools, agp, kw):
            bucket[0] += 1
    for label, (exact, total) in buckets.items():
        if total:
            print(f"  {label:14} {exact}/{total} byte-exact")

    print()
    failed_probes = []
    for label, messages in PROBES:
        tools = PROBE_TOOLS if "declaration" in label else None
        try:
            ref = reference(messages, tools, False, KW)
        except Exception as exc:
            print(f"  [skip] {label}: reference raised {type(exc).__name__}")
            continue
        got = render(messages, tools, False, KW)
        if ref == got:
            print(f"  [ok]   {label}")
        else:
            failed_probes.append(label)
            print(f"  [DIFF] {label}: {first_difference(ref, got)}")

    unexpected_shapes = [n for n in diverged if n != KNOWN_DIVERGENCE]
    ok = not unexpected_shapes and not failed_probes and all(
        exact == total for exact, total in buckets.values()
    )
    print()
    if ok:
        print("RESULT: byte-exact with encoding_k3.py, within the documented limitation")
        return 0
    print("RESULT: NOT equivalent to encoding_k3.py")
    for name in sorted(unexpected_shapes)[:6]:
        print(f"  shape {name}: {diverged[name]}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
