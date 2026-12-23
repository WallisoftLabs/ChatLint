"""Structural properties: is the rendered prompt even well-formed?

Prefix stability asks whether prompt N+1 extends prompt N. It says nothing about
whether either prompt is valid. The Gemma 4 tool-calling bug that Google patched
on 2026-07-09 was entirely structural: after a tool round-trip the template
failed to close the model's turn, so the model read its own turn and the user's
next turn as one fused span. Prefix stability scored the broken template and its
fix identically. These checks separate them.

Every check here is config-free. Nothing is hardcoded per template family, so a
finding cannot be an artifact of this file knowing something about one model.

They are also input-attributed. Each check works on the rendered prompt, and the
rendered prompt contains the fixture's own text, so a fixture carrying a
`<|im_end|>` or the word `None` could otherwise be scored against the template
that faithfully copied it. Before counting, anything traceable to the input is
withdrawn. Without that, every adversarial shape added to the suite would
manufacture false findings, and one bad row discredits the whole board.
"""

from __future__ import annotations

import functools
import html
import json
import re

from .properties import FAIL, PASS, SKIP, Result
from .render import Template
from .rendering import Rendering, rendering_for
from .shapes import Shape

# Special tokens as they appear literally in template source. Deliberately does
# not match arbitrary XML, or every `<b>` in a docstring becomes a marker.
_TOKEN = re.compile(
    r"<\|[A-Za-z0-9_]{2,30}\|>"  # <|im_start|>
    r"|<\|[A-Za-z0-9_]{2,30}>"  # <|turn>
    r"|<[A-Za-z0-9_]{2,30}\|>"  # <turn|>
    r"|</?[a-z_]{2,30}>"  # <think> </think>
    r"|\[/?[A-Z_]{2,20}\]"  # [INST] [/INST]
)

# Stands in for withdrawn input text. Contains no character that can take part
# in a marker or a repr, so redaction can never splice two fragments into a
# token that neither the template nor the input actually emitted.
_SENTINEL = "\x00"


def _walk_strings(node) -> list[str]:
    """Every string anywhere in a messages array or tools array."""
    out: list[str] = []
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for v in node.values():
            out.extend(_walk_strings(v))
    elif isinstance(node, (list, tuple)):
        for v in node:
            out.extend(_walk_strings(v))
    return out


def input_strings(messages: list[dict], tools: list[dict] | None) -> list[str]:
    """Text the caller supplied, longest first so redaction takes the widest span."""
    seen = set(_walk_strings(messages)) | set(_walk_strings(tools or []))
    return sorted((s for s in seen if s), key=len, reverse=True)


def _redact(text: str, inputs: list[str], pattern: re.Pattern) -> str:
    """Withdraw input strings that themselves carry `pattern` from the output.

    Only those. Redacting every input string indiscriminately would delete
    ordinary words like `user` out of the middle of a `</user>` marker the
    template legitimately emitted, and invent a defect that way.
    """
    for s in inputs:
        if pattern.search(s):
            text = text.replace(s, _SENTINEL)
    return text


def _close_candidates(token: str) -> list[str]:
    """Given a token, what would its closing partner be called?"""
    out: list[str] = []
    if token.startswith("<|") and token.endswith("|>"):
        body = token[2:-2]
        # `open`/`close` is Kimi K3's convention: `<|open|>message ... <|close|>message`,
        # where the tag name follows the marker instead of living inside it.
        for a, b in (("start", "end"), ("begin", "end"), ("bos", "eos"), ("open", "close")):
            if a in body:
                out.append(f"<|{body.replace(a, b)}|>")
    elif token.startswith("<|") and token.endswith(">"):
        out.append(f"<{token[2:-1]}|>")  # <|turn>  -> <turn|>
    elif token.startswith("<") and not token.startswith("</") and token.endswith(">"):
        out.append(f"</{token[1:-1]}>")  # <think>  -> </think>
    elif token.startswith("[") and not token.startswith("[/"):
        out.append(f"[/{token[1:-1]}]")  # [INST]   -> [/INST]
    return [c for c in out if c != token]


def discover_pairs(source: str) -> list[tuple[str, str]]:
    """Find open/close marker pairs a template actually uses.

    Both members must appear in the source. A template that only ever emits the
    opening half has no pair here, so it is never judged against one.
    """
    tokens = set(_TOKEN.findall(source))
    pairs: list[tuple[str, str]] = []
    for tok in sorted(tokens):
        for close in _close_candidates(tok):
            if close in tokens:
                pairs.append((tok, close))
    return pairs


def _open_pattern(token: str) -> re.Pattern:
    """Count an open marker even when it carries an attribute.

    Qwen3-Coder opens `<parameter=query>` and closes `</parameter>`. Counting the
    bare literal only would report every open as missing.
    """
    if token.startswith("<") and not token.startswith("<|") and token.endswith(">") and "|" not in token:
        name = re.escape(token[1:-1])
        return re.compile(rf"<{name}(?:[=\s][^<>]*)?>")
    return re.compile(re.escape(token))


def _counts(text: str, pair: tuple[str, str]) -> tuple[int, int]:
    o, c = pair
    return len(_open_pattern(o).findall(text)), text.count(c)


def _nesting_depth(text: str, pair: tuple[str, str]) -> int:
    """How deeply one marker pair nests in a rendered transcript.

    A flat format returns 1. Kimi K3 nests `message > tools > call > argument`
    under a single `<|open|>`/`<|close|>` pair, and its generation prompt opens
    `message` then `think`, so it legitimately leaves two markers dangling.
    """
    o, c = pair
    combined = re.compile(f"({_open_pattern(o).pattern})|({re.escape(c)})")
    depth = deepest = 0
    for match in combined.finditer(text):
        depth += 1 if match.group(1) else -1
        deepest = max(deepest, depth)
    return deepest


@functools.lru_cache(maxsize=128)
def _format_depths(template: Template) -> dict[tuple[str, str], int]:
    """Deepest nesting a renderer reaches for each pair, across every shape.

    Nesting is a property of the format, not of one conversation: a shape with no
    assistant turn never exercises it, so `system_only` renders Kimi K3 as flat
    even though the format nests four deep. Judging the generation prompt on
    per-shape evidence alone would fail a correct renderer on exactly those
    shapes.

    Consulted only when a shape is about to fail the dangling check, since that is
    the only time the cheap per-shape depth is not already sufficient.

    Only transcripts that balance count. A template that never closes a turn shows
    a depth equal to its turn count, which would let it license its own defect.

    Renders through the object it was given rather than recompiling its source, so
    a renderer that is not a Jinja string -- K3's Python builder, driven directly
    -- is measured by what it actually emits.
    """
    from .shapes import all_shapes

    pairs = discover_pairs(template.source)
    depths = dict.fromkeys(pairs, 0)
    for shape in all_shapes():
        out, err = Rendering(template, shape).final(add_generation_prompt=False)
        if err:
            continue
        for pair in pairs:
            opens, closes = _counts(out, pair)
            if opens == closes:
                depths[pair] = max(depths[pair], _nesting_depth(out, pair))
    return depths


def check_marker_balance(template: Template, shape: Shape, rendering: Rendering | None = None) -> Result:
    """Every open marker must be closed exactly once.

    Rendered without a generation prompt a transcript is complete, so opens must
    equal closes. That is the load-bearing check and it needs no assumption about
    how a template marks turns. With a generation prompt a template may leave open
    only the turn the model is about to fill: one marker for a flat format, or as
    many as the format nests for one like Kimi K3, whose generation prompt opens
    `message` and then `think` inside it. Closes may never outnumber opens.

    Deliberately does not require that a generation prompt dangle. Llama 3,
    DeepSeek-R1 and Mistral terminate a turn with a single token rather than
    wrapping it in a pair, and demanding a dangling open flagged all three
    wrongly.

    Markers the caller put in message text are withdrawn first, so a shape that
    pastes `<|im_end|>` into a user turn tests whether the template escapes it
    rather than manufacturing an imbalance.

    Catches the real Gemma 4 bug in both directions: a missing close after a tool
    round-trip (the model's turn runs into the user's) and a spurious extra close
    (content stranded outside any turn).
    """
    pairs = discover_pairs(template.source)
    if not pairs:
        return Result(template.name, shape.name, "marker_balance", SKIP, "no marker pairs found")

    r = rendering_for(template, shape, rendering)
    closed, err_c = r.final(add_generation_prompt=False)
    opened, err_o = r.final(add_generation_prompt=True)
    if err_c or err_o:
        return Result(template.name, shape.name, "marker_balance", SKIP, f"did not render: {err_c or err_o}")

    inputs = input_strings(shape.snapshots[-1], shape.tools)
    closed = _redact(closed, inputs, _TOKEN)
    opened = _redact(opened, inputs, _TOKEN)

    problems: list[str] = []
    metrics: dict = {}
    for pair in pairs:
        o_c, c_c = _counts(closed, pair)
        o_o, c_o = _counts(opened, pair)
        metrics[f"{pair[0]}"] = {"closed": [o_c, c_c], "opened": [o_o, c_o]}
        if o_c != c_c:
            kind = "unclosed" if o_c > c_c else "spurious_close"
            problems.append(
                f"{pair[0]} .. {pair[1]}: complete transcript has {o_c} opens vs "
                f"{c_c} closes ({kind}, {abs(o_c - c_c)})"
            )
            # How many markers the generation prompt leaves open is not
            # independently meaningful once the transcript itself is unbalanced:
            # the count above already carries into it, so judging it too charges
            # one defect twice. Across the corpus every such finding was shadowed
            # by the line above, and none was ever the only evidence.
            continue

        # A generation prompt may leave open only the turn the model is about to
        # fill. For a flat format that is one marker; for a nested one it is how
        # deep the format nests, since opening a turn means opening its enclosing
        # markers too. It may never contain more closes than opens.
        slack = o_o - c_o
        allowed = max(1, _nesting_depth(closed, pair))
        if slack > allowed:
            allowed = max(allowed, _format_depths(template).get(pair, 0))
        if slack < 0:
            problems.append(f"{pair[0]} .. {pair[1]}: generation prompt has {-slack} more closes than opens")
        elif slack > allowed:
            problems.append(
                f"{pair[0]} .. {pair[1]}: generation prompt leaves {slack} markers open, "
                f"at most {allowed} may dangle"
            )

    if problems:
        return Result(
            template.name,
            shape.name,
            "marker_balance",
            FAIL,
            "\n      ".join(problems),
            metrics=metrics,
        )
    return Result(template.name, shape.name, "marker_balance", PASS, metrics=metrics)


# Python's repr leaking into the prompt. The model was trained on JSON, so `None`
# where `null` belongs is out-of-distribution text in the token stream.
_LEAKS = [
    (re.compile(r"(?<![A-Za-z0-9_'\"])None(?![A-Za-z0-9_'\"])"), "python None (JSON null)"),
    (re.compile(r"(?<![A-Za-z0-9_'\"])(?:True|False)(?![A-Za-z0-9_'\"])"), "python bool (JSON true/false)"),
    # Requires bracket context: a bare "', '" also occurs in ordinary prose.
    (re.compile(r"\[\{'|\{'[a-z_]+':\s|\['[^']*',\s'"), "python dict/list repr"),
    (
        re.compile(r"<generator object|<bound method|<function [^<>]+ at 0x|0x[0-9a-f]{9,}"),
        "python object repr",
    ),
]

_ANY_LEAK = re.compile("|".join(f"(?:{p.pattern})" for p, _ in _LEAKS))


def check_no_repr_leak(template: Template, shape: Shape, rendering: Rendering | None = None) -> Result:
    """No Python repr may reach the prompt.

    A hit has to be the template's doing, so text the caller supplied is
    withdrawn before scanning. A fixture that legitimately contains the word
    `None` in prose is then not chargeable to a template that copied it
    faithfully, and a template that turned a JSON `null` into `None` still is.
    """
    r = rendering_for(template, shape, rendering)
    prompts, err = r.sequence()
    if err:
        return Result(template.name, shape.name, "no_repr_leak", SKIP, "did not render")

    found: set[str] = set()
    for snap, out in zip(shape.snapshots, prompts, strict=False):
        out = _redact(out, input_strings(snap, shape.tools), _ANY_LEAK)
        for pat, label in _LEAKS:
            m = pat.search(out)
            if m:
                lo = max(0, m.start() - 45)
                found.add(f"{label}: ...{out[lo:m.end() + 25]!r}")
    if found:
        return Result(template.name, shape.name, "no_repr_leak", FAIL, "\n      ".join(sorted(found)))
    return Result(template.name, shape.name, "no_repr_leak", PASS)


def _text_of(message: dict) -> list[str]:
    """The user-visible text a message contributes, in order."""
    out: list[str] = []
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        out.append(content.strip())
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip():
                out.append(part["text"].strip())
    return out


def _encodings(text: str) -> list[tuple[str, str]]:
    """The same text as a template might legitimately have re-encoded it.

    A template that JSON-encodes message content, or HTML-escapes it, has not
    dropped anything -- and `content_order` calls dropped text an error. Trying
    the encodings first keeps that error tier meaning what it says.
    """
    out = [("verbatim", text)]
    escaped = json.dumps(text, ensure_ascii=False)[1:-1]
    if escaped != text:
        out.append(("json-escaped", escaped))
    ascii_escaped = json.dumps(text, ensure_ascii=True)[1:-1]
    if ascii_escaped not in (text, escaped):
        out.append(("json-ascii-escaped", ascii_escaped))
    htmled = html.escape(text, quote=False)
    if htmled != text:
        out.append(("html-escaped", htmled))
    return out


def _locate(out: str, text: str, cursor: int) -> tuple[int, int, str] | None:
    """Find `text` at or after `cursor`, allowing for re-encoding.

    Returns (start, end, how) for the earliest match across encodings.
    """
    best: tuple[int, int, str] | None = None
    for how, candidate in _encodings(text):
        at = out.find(candidate, cursor)
        if at != -1 and (best is None or at < best[0]):
            best = (at, at + len(candidate), how)
    return best


def _tool_block_call_order(messages: list[dict], start: int, end: int) -> list[int] | None:
    """Return tool block indices sorted by preceding `tool_calls` ID order when it differs."""
    if end - start < 2 or start == 0:
        return None
    prev = messages[start - 1]
    tcs = prev.get("tool_calls") if prev.get("role") == "assistant" else None
    if not isinstance(tcs, list):
        return None
    call_rank = {
        tc["id"]: idx
        for idx, tc in enumerate(tcs)
        if isinstance(tc, dict) and isinstance(tc.get("id"), str)
    }
    if not call_rank:
        return None
    indices = list(range(start, end))
    ranks: list[tuple[int, int]] = []
    for idx in indices:
        cid = messages[idx].get("tool_call_id")
        if not isinstance(cid, str) or cid not in call_rank:
            return None
        ranks.append((call_rank[cid], idx))
    reordered = [idx for _, idx in sorted(ranks)]
    return reordered if reordered != indices else None


def _match_sequence(out: str, messages: list[dict], indices: list[int], cursor: int) -> int | None:
    pos = cursor
    for idx in indices:
        for text in _text_of(messages[idx]):
            hit = _locate(out, text, pos)
            if hit is None:
                return None
            pos = hit[1]
    return pos


def check_content_order(template: Template, shape: Shape, rendering: Rendering | None = None) -> Result:
    """Message text must appear in the prompt in the order it was sent.

    Catches content the template moves or drops. Gemma 4's patched template still
    hoists an assistant preamble to after the tool response it preceded, which
    tells the model it spoke after seeing a result it had not yet requested.
    Adjacent tool results may legitimately be reordered to match the preceding
    assistant `tool_calls` ID order.
    """
    r = rendering_for(template, shape, rendering)
    out, err = r.final(add_generation_prompt=True)
    if err:
        return Result(template.name, shape.name, "content_order", SKIP, "did not render")

    messages = shape.snapshots[-1]
    cursor = 0
    i = 0
    while i < len(messages):
        if messages[i].get("role") == "tool":
            end = i + 1
            while end < len(messages) and messages[end].get("role") == "tool":
                end += 1
            alt = _tool_block_call_order(messages, i, end)
            if alt is not None:
                matched = _match_sequence(out, messages, list(range(i, end)), cursor)
                if matched is None:
                    matched = _match_sequence(out, messages, alt, cursor)
                if matched is not None:
                    cursor = matched
                    i = end
                    continue
        msg = messages[i]
        for text in _text_of(msg):
            hit = _locate(out, text, cursor)
            if hit is None:
                earlier = _locate(out, text, 0)
                if earlier is None:
                    return Result(
                        template.name,
                        shape.name,
                        "content_order",
                        FAIL,
                        f"message {i} ({msg['role']}) text is absent from the prompt: {text[:60]!r}",
                        metrics={"kind": "dropped", "index": i, "role": msg["role"]},
                    )
                return Result(
                    template.name,
                    shape.name,
                    "content_order",
                    FAIL,
                    f"message {i} ({msg['role']}) text appears out of order at {earlier[0]} "
                    f"(expected at or after {cursor}): {text[:60]!r}",
                    metrics={"kind": "reordered", "index": i, "role": msg["role"]},
                )
            cursor = hit[1]
        i += 1
    return Result(template.name, shape.name, "content_order", PASS)


STRUCTURAL_PROPERTIES = [check_marker_balance, check_no_repr_leak, check_content_order]
