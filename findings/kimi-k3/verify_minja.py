"""Prove `chat_template.jinja` matches Kimi K3's Python renderer under minja.

`verify.py` checks the same file under `transformers`. This one runs minja's actual
C++ engine, because the claim is that one template serves both stacks, and only
minja itself can settle its half.

Build the runner first (see minja/run.cpp for the three commands), then:

    HF_TOKEN=... python findings/kimi-k3/verify_minja.py --runner /path/to/run

One subprocess per render, so this is slow. `--cases` defaults low; the published
figure used 1200.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import random
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE))

from verify import (  # noqa: E402
    KNOWN_DIVERGENCE,
    load_oracle,
    rand_conversation,
    rand_kwargs,
    rand_tools,
)

TEMPLATE = HERE / "chat_template.jinja"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runner", required=True, help="compiled minja/run.cpp binary")
    ap.add_argument("--cases", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    from chatlint.shapes import all_shapes

    oracle = load_oracle(HERE / "_encoding_k3.py")

    def minja_render(messages, tools, agp, kw):
        ctx = {"messages": messages, "add_generation_prompt": agp}
        if tools is not None:
            ctx["tools"] = tools
        ctx.update(kw)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(ctx, handle)
            path = handle.name
        try:
            proc = subprocess.run(
                [args.runner, str(TEMPLATE), path], capture_output=True, text=True
            )
        finally:
            pathlib.Path(path).unlink()
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "?").strip().splitlines()[0][:140])
        return proc.stdout

    def compare(messages, tools, agp, kw):
        try:
            ref, ref_err = "".join(
                s.text
                for s in oracle.build_chat_segments(
                    messages, tools=tools, add_generation_prompt=agp, **kw
                )
            ), None
        except Exception as exc:
            ref, ref_err = None, type(exc).__name__
        try:
            cand, cand_err = minja_render(messages, tools, agp, kw), None
        except Exception as exc:
            cand, cand_err = None, str(exc)[:140]
        if ref_err and cand_err:
            return True, None
        if ref_err or cand_err:
            return False, f"ref={ref_err} minja={cand_err}"
        if ref == cand:
            return True, None
        i = 0
        while i < min(len(ref), len(cand)) and ref[i] == cand[i]:
            i += 1
        return False, f"byte {i}: ref {ref[i:i + 70]!r} vs minja {cand[i:i + 70]!r}"

    print("engine:    minja (llama.cpp), via", args.runner)
    print(f"candidate: {TEMPLATE.name}")
    print()

    shapes = all_shapes()
    exact = total = 0
    problems: dict[str, str] = {}
    for shape in shapes:
        for snap in shape.snapshots:
            for agp in (True, False):
                total += 1
                same, detail = compare(
                    snap, shape.tools, agp, {"thinking": True, "thinking_effort": "max"}
                )
                if same:
                    exact += 1
                elif shape.name not in problems:
                    problems[shape.name] = detail
    print(f"shapes:     {exact}/{total} renders byte-exact across {len(shapes)} shapes")
    for name, detail in sorted(problems.items()):
        tag = "expected" if name == KNOWN_DIVERGENCE else "UNEXPECTED"
        print(f"  [{tag}] {name}: {detail}")

    rng = random.Random(args.seed)
    fexact = ftotal = 0
    fproblems: list[str] = []
    for _ in range(args.cases):
        messages = rand_conversation(rng)
        tools = rand_tools(rng)
        agp = rng.random() < 0.7
        kw = rand_kwargs(rng)
        ftotal += 1
        same, detail = compare(messages, tools, agp, kw)
        if same:
            fexact += 1
        elif len(fproblems) < 6:
            fproblems.append(f"{detail}\n    messages={json.dumps(messages, default=str)[:260]}")
    print(f"randomised: {fexact}/{ftotal} conversations byte-exact")
    for problem in fproblems:
        print(f"  [UNEXPECTED] {problem}")

    unexpected = [n for n in problems if n != KNOWN_DIVERGENCE]
    ok = not unexpected and fexact == ftotal
    print()
    print("RESULT:", "equivalent within the documented limitation" if ok else "DIVERGENCE FOUND")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
