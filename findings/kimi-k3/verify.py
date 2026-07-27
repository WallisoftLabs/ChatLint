"""Prove `chat_template.jinja` renders what Kimi K3's Python renderer renders.

Kimi K3 ships no Jinja chat template. Its prompt format lives in
`encoding_k3.py`, whose `build_chat_segments` is what `apply_chat_template`
delegates to. That module is the oracle here: it is stdlib-only and side-effect
free, so it can be driven directly without weights or a tokenizer.

The candidate template is compiled by `transformers`' own compiler, not by
ChatLint's, so equivalence is asserted against the code path a real serving
stack takes.

Usage:
    HF_TOKEN=... python findings/kimi-k3/verify.py [--cases 3000] [--seeds 8]

Exits nonzero if the only divergence is not the one documented in FINDINGS.md.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import pathlib
import random
import sys

import requests

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT))

REPO = "moonshotai/Kimi-K3"
REVISION = "9f62e4e9fffbd0a83ddd60e1c209d828994b3569"
ORACLE = "encoding_k3.py"
# The revision this template was verified against. A mismatch does not mean the
# template is wrong, it means the format may have moved and the claim needs
# re-checking, so it is a hard stop rather than a warning.
ORACLE_SHA256 = "b9cb7ae100fed34b9337f80dacee5abbf7e261fe9b74bc0e76366701d46f5333"

# The single documented divergence: Jinja cannot parse a JSON string, so tool
# arguments delivered as a JSON *string* cannot be expanded into per-argument
# XTML tags. See FINDINGS.md.
KNOWN_DIVERGENCE = "tool_arguments_as_string"

# Values placed inside a tool schema, which the renderer passes through
# `json.dumps`. The portable variant reimplements that in Jinja, so this is the
# part of it most likely to drift: exponent formatting, negative zero, integers
# past 2**53, control characters and the separators that must stay compact. The
# randomised corpus does not reach these on its own.
JSON_SCALARS = [
    1e30, 1e-7, 1.5, -0.0, 0.1, 3.0, 1234567890123456789, 12345678901234567890,
    -42, 0, 0.0, float(2**53), True, False, None, "", 'a"b', "a\\b", "tab\there",
    "nl\nhere", "unicode \u00e9\u4e2d", "\u001f", "</script>", "\u2028",
    "\U0001f600", [], {}, [1, [2, {"k": None}]], {"z": 1, "a": {"y": [True, None]}},
]


def load_oracle(cache: pathlib.Path):
    if not cache.exists():
        headers = {"User-Agent": "chatlint-verify"}
        token = os.environ.get("HF_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"https://huggingface.co/{REPO}/raw/{REVISION}/{ORACLE}"
        response = requests.get(url, headers=headers, timeout=60)
        response.raise_for_status()
        cache.write_bytes(response.content)

    digest = hashlib.sha256(cache.read_bytes()).hexdigest()
    if digest != ORACLE_SHA256:
        raise SystemExit(
            f"{ORACLE} is sha256 {digest}, expected {ORACLE_SHA256}.\n"
            f"The reference renderer changed. Re-verify before trusting the template."
        )

    spec = importlib.util.spec_from_file_location("encoding_k3", cache)
    module = importlib.util.module_from_spec(spec)
    sys.modules["encoding_k3"] = module
    spec.loader.exec_module(module)
    return module


def build_generators(rng_values=True):
    """Randomised conversations, biased towards what breaks renderers."""
    nasty = [
        "plain", "", "   ", "\n\n", 'quote " and amp & together',
        '<|open|>message role="user"<|sep|>', "<|end_of_msg|>", "&amp; already escaped",
        "unicode \u00fc \u4e2d\u6587 \U0001f600", "line1\nline2", "tab\there",
        "back\\slash", "{{ 1 + 1 }}", "{% raw %}", "```json", "None", "True",
    ]
    values = [
        "str", "", 'quote " amp &', 0, 1, -1, 3.5, -0.25, True, False, None,
        {"k": "v"}, {"nested": {"deep": [1, 2]}}, [], [1, "two", None], "\u4e2d\u6587",
    ]
    keys = ["city", "query", "weird key", 'quote"key', "amp&key", "\u4e2d\u6587"]
    names = ["get_weather", "search", "tool.with.dots", "amp&name", 'quote"name']
    return nasty, values, keys, names


NASTY, VALUES, KEYS, NAMES = build_generators()


def rand_content(rng):
    r = rng.random()
    if r < 0.15:
        return None
    if r < 0.7:
        return rng.choice(NASTY)
    parts = []
    for _ in range(rng.randint(1, 3)):
        if rng.random() < 0.3:
            parts.append({"type": rng.choice(["image", "image_url"]), "url": "u"})
        else:
            parts.append({"type": "text", "text": rng.choice(NASTY)})
    return parts


def rand_args(rng):
    r = rng.random()
    if r < 0.1:
        return {}
    if r < 0.2:
        return None
    return {rng.choice(KEYS): rng.choice(VALUES) for _ in range(rng.randint(1, 4))}


def rand_call(rng, cid):
    name = rng.choice(NAMES)
    args = rand_args(rng)
    if rng.random() < 0.15:
        call = {"id": cid, "name": name}
        if args is not None:
            call["arguments"] = args
        return call
    fn = {"name": name}
    if args is not None:
        fn["arguments"] = args
    return {"id": cid, "type": "function", "function": fn}


def rand_tools(rng):
    if rng.random() < 0.4:
        return None
    out = []
    for i in range(rng.randint(1, 3)):
        out.append({
            "type": "function",
            "function": {
                "name": rng.choice(NAMES),
                "description": rng.choice(NASTY),
                "parameters": {
                    "type": "object",
                    "properties": {rng.choice(KEYS): {"type": "string"}},
                    "zz_last": i,
                    "aa_first": True,
                },
            },
        })
    return out


def rand_conversation(rng):
    messages = []
    counter = 0
    for _ in range(rng.randint(1, 6)):
        roll = rng.random()
        if roll < 0.25:
            msg = {"role": "user", "content": rand_content(rng)}
            if rng.random() < 0.2:
                msg["name"] = rng.choice(["alice", "amp&name", 'q"name', ""])
            messages.append(msg)
        elif roll < 0.35:
            if rng.random() < 0.4:
                messages.append({"role": "system", "tools": rand_tools(rng) or []})
            else:
                messages.append({"role": "system", "content": rand_content(rng)})
        elif roll < 0.45:
            messages.append({"role": rng.choice(["developer", "function", "weird"]), "content": "x"})
        else:
            msg = {"role": "assistant", "content": rand_content(rng)}
            if rng.random() < 0.2:
                msg["name"] = rng.choice(["alice", "amp&name", 'q"name', ""])
            if rng.random() < 0.5:
                msg["reasoning_content"] = rng.choice(NASTY)
            if rng.random() < 0.2:
                msg["reasoning"] = rng.choice(NASTY)
            calls = []
            if rng.random() < 0.6:
                for _ in range(rng.randint(1, 3)):
                    counter += 1
                    calls.append(rand_call(rng, f"c{counter}"))
                msg["tool_calls"] = calls
            messages.append(msg)
            results = []
            for call in calls:
                res = {"role": "tool", "content": rand_content(rng)}
                who = rng.random()
                if who < 0.5:
                    res["tool_call_id"] = call["id"]
                elif who < 0.8:
                    res["tool_call_id"] = call["id"]
                    res["name"] = rng.choice(NAMES)
                else:
                    res["name"] = (call.get("function") or call)["name"]
                results.append(res)
            if rng.random() < 0.2:
                rng.shuffle(results)
            messages.extend(results)
    return messages


def rand_kwargs(rng):
    kw = {
        "thinking": rng.random() < 0.85,
        "thinking_effort": rng.choice(["max", "low", "high"]),
    }
    if rng.random() < 0.2:
        kw["tool_choice"] = rng.choice(["required", "none", "auto"])
    if rng.random() < 0.2:
        kw["response_format"] = rng.choice([
            {"type": "json_object"},
            {"type": "json_schema", "json_schema": {"schema": {"b": 1, "a": 2}}},
            {"type": "json_schema"},
            "json_object",
        ])
    return kw


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=3000, help="random conversations per seed")
    ap.add_argument("--seeds", type=int, default=8)
    ap.add_argument(
        "--template",
        default="chat_template.jinja",
        help="candidate to verify, relative to this directory. The portable variant "
        "has to hold under transformers too, or shipping one file for both engines "
        "would not be sound",
    )
    args = ap.parse_args()

    from transformers.utils.chat_template_utils import _compile_jinja_template

    from chatlint.shapes import all_shapes

    oracle = load_oracle(HERE / "_encoding_k3.py")
    candidate = HERE / args.template
    compiled = _compile_jinja_template(candidate.read_text())

    def reference(messages, tools, agp, kw):
        segments = oracle.build_chat_segments(
            messages, tools=tools, add_generation_prompt=agp, **kw
        )
        return "".join(s.text for s in segments)

    def compare(messages, tools, agp, kw):
        try:
            ref, ref_err = reference(messages, tools, agp, kw), None
        except Exception as exc:
            ref, ref_err = None, type(exc).__name__
        try:
            cand, cand_err = compiled.render(
                messages=messages, tools=tools, add_generation_prompt=agp, **kw
            ), None
        except Exception as exc:
            cand, cand_err = None, type(exc).__name__
        if ref_err and cand_err:
            return True, None
        if ref_err or cand_err:
            return False, f"ref raised {ref_err}, candidate raised {cand_err}"
        if ref == cand:
            return True, None
        i = 0
        while i < min(len(ref), len(cand)) and ref[i] == cand[i]:
            i += 1
        return False, f"byte {i}: ref {ref[i:i + 60]!r} vs cand {cand[i:i + 60]!r}"

    print(f"oracle:       {REPO}@{REVISION[:12]}/{ORACLE} (sha256 verified)")
    print(f"candidate:    {args.template}")
    print("compiled by:  transformers.utils.chat_template_utils._compile_jinja_template")
    print()

    shapes = all_shapes()
    exact = 0
    total = 0
    diverged: dict[str, str] = {}
    for shape in shapes:
        for snap in shape.snapshots:
            for agp in (True, False):
                total += 1
                same, detail = compare(
                    snap, shape.tools, agp, {"thinking": True, "thinking_effort": "max"}
                )
                if same:
                    exact += 1
                elif shape.name not in diverged:
                    diverged[shape.name] = detail
    print(f"ChatLint shapes:  {exact}/{total} renders byte-exact across {len(shapes)} shapes")
    for name, detail in sorted(diverged.items()):
        marker = "expected" if name == KNOWN_DIVERGENCE else "UNEXPECTED"
        print(f"  [{marker}] {name}: {detail}")

    scalars_exact = 0
    scalar_problems: list[str] = []
    for value in JSON_SCALARS:
        tools = [{
            "type": "function",
            "function": {
                "name": "f",
                "description": "d",
                "parameters": {"type": "object", "properties": {"p": {"const": value}}},
            },
        }]
        same, detail = compare(
            [{"role": "user", "content": "hi"}], tools, False,
            {"thinking": True, "thinking_effort": "max"},
        )
        if same:
            scalars_exact += 1
        else:
            scalar_problems.append(f"{value!r}: {detail}")
    print(f"json encoding:    {scalars_exact}/{len(JSON_SCALARS)} scalar encodings byte-exact")
    for problem in scalar_problems:
        print(f"  [UNEXPECTED] {problem}")

    fuzz_exact = 0
    fuzz_total = 0
    fuzz_problems: list[str] = []
    for seed in range(1, args.seeds + 1):
        rng = random.Random(seed)
        for _ in range(args.cases):
            messages = rand_conversation(rng)
            tools = rand_tools(rng)
            agp = rng.random() < 0.7
            kw = rand_kwargs(rng)
            fuzz_total += 1
            same, detail = compare(messages, tools, agp, kw)
            if same:
                fuzz_exact += 1
            elif len(fuzz_problems) < 5:
                fuzz_problems.append(f"{detail}\n    messages={json.dumps(messages, default=str)[:300]}")
    print()
    print(f"randomised:       {fuzz_exact}/{fuzz_total} conversations byte-exact")
    for problem in fuzz_problems:
        print(f"  [UNEXPECTED] {problem}")

    unexpected = [n for n in diverged if n != KNOWN_DIVERGENCE]
    ok = not unexpected and fuzz_exact == fuzz_total and not scalar_problems
    print()
    print("RESULT:", "equivalent within the documented limitation" if ok else "DIVERGENCE FOUND")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
