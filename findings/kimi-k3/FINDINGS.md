# Kimi K3 ships no chat template, and the one that appeared is not equivalent

Found with [ChatLint](../../README.md). Verified against `moonshotai/Kimi-K3` at
revision `9f62e4e9fffb` (2026-07-27), with candidate templates compiled by
`transformers`' own compiler (`transformers.utils.chat_template_utils._compile_jinja_template`,
v5.14.1) rather than a reimplementation, and rendered under minja by a compiled
llama.cpp engine rather than an assumption about it.

Two claims, both reproducible in one command each: K3 has no Jinja template, and
the template that appeared on `unsloth/Kimi-K3` three hours after release renders a
different prompt from the model's own renderer for every conversation that declares
tools. A byte-exact template is attached.

## What K3 shipped

There is no `chat_template.jinja` in the repo, and `tokenizer_config.json` has no
`chat_template` key. `tokenization_kimi.py` overrides `apply_chat_template` and
delegates to `build_chat_segments` in `encoding_k3.py`, which emits a new tagged
format the module calls XTML:

```
<|open|>message role="assistant"<|sep|><|open|>think<|sep|><|close|>think<|sep|><|open|>response<|sep|><|close|>response<|sep|><|open|>tools<|sep|><|open|>call tool="get_weather" index="1"<|sep|><|open|>argument key="city" type="string"<|sep|>Zurich<|close|>argument<|sep|><|close|>call<|sep|><|close|>tools<|sep|><|close|>message<|sep|><|end_of_msg|>
```

Kimi K2 shipped a Jinja template, and it is one of only 14 templates in ChatLint's
786-template corpus with no errors and no warnings. K3 replaced it with 22KB of
Python reachable only through `trust_remote_code=True`.

The consequence is mechanical: anything that reads `tokenizer.chat_template` gets
nothing. That includes llama.cpp/minja, GGUF metadata, and any OpenAI-compatible
server that renders prompts from the template rather than importing the model's
Python.

## The one template that now exists is not equivalent

When this was first swept (2026-07-27, ~16:30 UTC) none of the 40 K3-related repos
on the Hub shipped a Jinja template or a `chat_template` key. At 17:10 UTC
`unsloth/Kimi-K3` uploaded one, and as of this writing it is still the only real
K3 template on the Hub — which makes it the file that GGUF conversions will bake
into their metadata.

It is a serious attempt: it is a genuine XTML port, its header documents two known
differences, and it scores 294/294 in ChatLint with no errors and no warnings. It
is also not what `apply_chat_template` produces. [`compare_hub.py`](compare_hub.py)
measures any Hub template against `encoding_k3.py`, at a pinned revision, and runs
the same probes against a local file so the script cannot be rigged in our favour:

```
$ HF_TOKEN=... python findings/kimi-k3/compare_hub.py
candidate: unsloth/Kimi-K3@105c5bb3184f/chat_template.jinja
           sha256 9f91ca7aa32898b566b522dd64a2f771f6abb173431b67bf39e8ddb8ffc10b45
```

| | unsloth | this template |
| --- | --- | --- |
| conversations that declare tools | **0 / 1176** | 1176 / 1176 |
| conversations without tools | 419 / 824 | 824 / 824 |
| ChatLint shapes | 134 / 296 | 292 / 296 |
| the four probes below | 0 / 4 | 4 / 4 |

Its header calls the tool-declaration difference cosmetic — "key order follows the
caller instead of `deep_sort_dict()`, and separators are `", "` / `": "` rather
than compact ... Neither changes the structure of the rendered JSON". That is true
about the JSON, but the tool block is *prompt text*: every tool-declaring
conversation reaches the model as a different token sequence than the one K3's own
renderer produces. Since tools are the point of an agent stack, that is every
request that matters.

Three further divergences its header does not mention, minimised from the
randomised corpus:

**1. Parallel tool results returned out of order are attached to the wrong tool.**
The reference matches a run of tool messages to the preceding `tool_calls` by
`tool_call_id` and reorders them into call order; `encoding_k3.py` says outright
that "the matched call is authoritative". Results that come back in completion
order rather than call order are the normal case for concurrent tool execution:

```python
{"role": "assistant", "tool_calls": [
    {"id": "a", "type": "function", "function": {"name": "get_weather", ...}},
    {"id": "b", "type": "function", "function": {"name": "get_time", ...}}]},
{"role": "tool", "tool_call_id": "b", "content": "14:00"},   # b finished first
{"role": "tool", "tool_call_id": "a", "content": "18C"},
```

```
reference:  role="tool" tool="get_weather" index="1"<|sep|>18C
unsloth:    role="tool" tool="get_weather" index="1"<|sep|>14:00
```

The model is told the weather tool returned `14:00`. Content stays in arrival
order while the name and index are taken from the rendered position, so the labels
and the payloads come apart.

**2. An explicit `name` on a tool message overrides the matched call.** The
reference deliberately ignores it, to stop a stale name drifting out of sync with
the reordered position:

```
messages: assistant calls get_weather as call_1; tool message replies to call_1 with name="search"
reference:  role="tool" tool="get_weather"
unsloth:    role="tool" tool="search"
```

**3. Whitespace-only reasoning reaches the think channel.** The reference emits an
empty channel; `reasoning_content: "   "` renders as `<|open|>think<|sep|>   `.

None of this is caught by ChatLint, and that is worth stating plainly: the suite
checks properties a prompt must satisfy — it renders, markers balance, content
survives, history stays a prefix — and unsloth's template satisfies all of them.
Equivalence to a reference implementation is a different question, and it is only
askable at all because K3 ships the reference. The corpus has no oracle for the
other 785 templates.

## The reference renderer itself is clean

`encoding_k3.py` is stdlib-only and side-effect free, so ChatLint can drive it
directly with no weights and no tokenizer. Against 49 conversation shapes:

| | pass | fail | error | skip |
| --- | --- | --- | --- | --- |
| `build_chat_segments` | **294** | 0 | 0 | 0 |

K3 cost ChatLint two fixes to reach that, both of which were the harness being
wrong rather than the renderer:

1. **Pair discovery.** The heuristic knew `start`/`end`, `begin`/`end` and
   `bos`/`eos`, but K3 puts the tag name *after* the marker
   (`<|open|>message<|sep|>`), so `open`/`close` was unknown and all 49
   `marker_balance` checks skipped.
2. **The dangling rule.** K3's generation prompt leaves *two* markers open,
   `message` then `think`, because thinking is mandatory. The old rule allowed
   one, which assumes flat turns. It now allows as many as the format nests, and
   nesting depth is measured across every shape rather than the shape at hand —
   a system-and-user conversation never nests, so per-shape evidence would have
   failed a correct renderer on exactly those shapes. Depth counts only from
   transcripts that balance, or a template that never closes a turn would read as
   deeply nested and license its own defect.

Neither fix moved any other row on the board: the 786-template scoreboard is
byte-identical before and after. The 29 findings the old numeric cap produced were
all on templates already failing the same marker pair for an unbalanced
transcript, so they were one defect counted twice, and the generation-prompt check
now stays quiet when the transcript itself is broken.

## The deliverable

[`chat_template.jinja`](chat_template.jinja) reproduces `apply_chat_template`
byte-for-byte, under `transformers` **and** under minja, so one file serves both
llama.cpp and every `transformers`-based stack. It includes the pieces that are
easy to miss:

- `thinking_effort` defaults to `"max"`, as `apply_chat_template` sets it, which
  means the thinking-effort system block is part of a production prompt.
- Tools are declared as `json.dumps(..., sort_keys=True, separators=(",", ":"))`
  after a recursive key sort, expressed as `tojson(sort_keys=true, separators=(',', ':'))`.
- Attribute values escape `&` before `"`, in that order.
- `reasoning_content` falls back to `reasoning`, and a whitespace-only value emits
  an empty `think` channel rather than the whitespace.
- Per-argument tags carry a JSON type name, where `bool` must be tested before
  `number` because Python treats `bool` as a number.
- A run of consecutive tool results is matched against the preceding assistant's
  `tool_calls` by id. Only a **fully** matched run is reordered into call order and
  has its tool name overridden by the matched call; a partially matched run is left
  untouched and falls back to explicit `tool`/`name`, then to position. Reproducing
  that took a two-pass template.
- `tool_choice` and `response_format` (`json_object` and `json_schema`, including
  schema extraction from `response_format.json_schema.schema`) emit their own
  trailing system blocks.

### Equivalence

[`verify.py`](verify.py) downloads `encoding_k3.py` at the pinned revision, checks
its sha256, and refuses to run if the reference moved:

```
$ HF_TOKEN=... python findings/kimi-k3/verify.py
ChatLint shapes:  292/296 renders byte-exact across 49 shapes
json encoding:    29/29 scalar encodings byte-exact
randomised:       24000/24000 conversations byte-exact
RESULT: equivalent within the documented limitation
```

The randomised corpus covers adversarial content (injected `<|open|>` markers,
unicode, embedded quotes and ampersands in tool names, argument keys and tool
descriptions), every JSON value type as an argument, flat and `function`-wrapped
tool calls, `name` fields, dynamic tool declarations, unknown roles, shuffled and
partially matched tool-result runs, `thinking` on and off, and every
`tool_choice`/`response_format` combination.

Scored by ChatLint, the template matches the reference exactly: 294/294, no
errors, no warnings.

### llama.cpp

This is the reason the template is shaped the way it is. llama.cpp renders with
minja, a Jinja subset, and minja rejects three things the obvious implementation
needs: the `sort` filter, keyword arguments to `tojson`, and `replace` as a
filter. It also treats `namespace(items=...)` as a collision with `Value.items()`,
so a tool-result run that appends to `run.items` fails with `Unknown operator "+"
between Function and Array` — reported by GrEarl against both llama.cpp master and
the K3 text branch. The field is therefore `tool_messages`. Each has a portable
equivalent:

- the reorder pass is a selection sort over `range` instead of
  `sort(attribute='pos,off')`, so partially matched tool-result runs still behave
  as the reference does;
- `tojson(sort_keys=true, separators=(',', ':'))` becomes a recursive `cjson`
  macro over `dictsort`;
- attribute escaping calls `replace` as a string method, which both engines
  accept.

`cjson` is the one place this file reimplements `json.dumps`, so `verify.py`
checks it directly against the reference on 29 scalar encodings the randomised
corpus does not reach: `1e30`, `1e-7`, `-0.0`, integers past 2^53, control
characters, U+2028, emoji, and empty containers. All byte-exact.

Verified under minja itself by [`verify_minja.py`](verify_minja.py), which renders
through a compiled minja binary ([`minja/run.cpp`](minja/run.cpp)):

```
$ python findings/kimi-k3/verify_minja.py --runner /path/to/minja/run
engine:     minja (llama.cpp)
shapes:     292/296 renders byte-exact across 49 shapes
randomised: 300/300 conversations byte-exact
RESULT: equivalent within the documented limitation
```

Same 4 divergences under both engines, all the `arguments`-as-string case below.

[`chat_template.compact.jinja`](chat_template.compact.jinja) is the same format
written the direct way, ~1KB shorter and easier to review, and is `transformers`
-only. It is kept because it is the readable statement of what the portable file
does the hard way; both pass `verify.py` and both score 294/294 in ChatLint.

### The one thing Jinja cannot do

If `tool_calls[].function.arguments` arrives as a **JSON string**, the reference
parses it and expands it into per-argument tags. A Jinja chat template cannot:
`transformers` adds exactly three things to its sandbox — the `tojson` filter,
`raise_exception` and `strftime_now` — and the environment is an
`ImmutableSandboxedEnvironment`, so there is no way to reach a JSON parser.

This matters because a JSON string is what the OpenAI API returns and what most
clients replay. The template falls back to the `<|open|>json type="object"` block
that K3 itself emits for arguments it could not parse, so the content is correct
JSON in a format the model has seen, rather than corrupt:

| `arguments` | reference | template |
| --- | --- | --- |
| `{"city": "Zurich"}` (dict) | per-argument tags | identical |
| missing / `{}` / `""` / `"   "` | no arguments | identical |
| `"not json at all"` | `json` block | identical |
| `'{"city": "Zurich"}'` | per-argument tags | `json` block |
| `'[1, 2]'` | raises `ValueError` | `json` block |

So the template is exact whenever the caller passes arguments as an object. A
serving stack that hands the template raw OpenAI payloads should parse
`arguments` before rendering.

## Two smaller inconsistencies in the reference

1. The thinking-effort system block tells the model that supported values
   "include `low`, `medium`, `high`, and `max`", but `_VALID_THINKING_EFFORTS` is
   `{"low", "high", "max"}`. Passing `thinking_effort="medium"` trips an
   `assert`, so the prompt advertises a value the renderer rejects.
2. `build_chat_segments` silently drops any message whose role is not `user`,
   `system`, `tool` or `assistant`. A `developer` message — which the OpenAI API
   now prefers over `system` — disappears from the prompt with no error.

## Not yet verified

- **Model behaviour.** Everything here concerns the prompt. Confirming the
  rendered prompt produces good generations requires running a 2.8T-parameter
  model.
- **vLLM and SGLang.** Both use `transformers` to render, so the main template
  should apply unchanged, but neither was exercised end to end.
