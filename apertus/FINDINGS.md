# Apertus v1.1 Instruct cannot do tool calling through any standard client

Found with [ChatSpec](../README.md). Every claim below was reproduced against
`transformers`' own renderer (`transformers.utils.chat_template_utils._compile_jinja_template`,
v5.14.1), not a reimplementation, on the revisions current at 2026-07-27.

Affects `swiss-ai/Apertus-v1.1-{0.5B,1.5B,4B}-Instruct` and their MLX/ONNX
derivatives, all of which ship the same 5250-byte `chat_template.jinja`.

## The headline: tool calling fails silently

Pass tools the way every OpenAI-compatible server passes them:

```python
tokenizer.apply_chat_template(
    [{"role": "user", "content": "Weather in Bern?"}],
    tools=[{"type": "function", "function": {"name": "get_weather", ...}}],
    add_generation_prompt=True,
)
```

The rendered prompt is:

```
<s><SPECIAL_61><SPECIAL_62><SPECIAL_63>Deliberation: disabled
Tool Capabilities: disabled<SPECIAL_64><SPECIAL_65>Weather in Bern?<SPECIAL_66><SPECIAL_67>
```

`get_weather` never appears. The model is explicitly told capabilities are
disabled. **No exception is raised**, so the client believes tools are active and
the model simply never calls one.

Tools are only honoured if the caller injects a `developer` message whose content
is a mapping containing a pre-formatted `formatted_tools` string. That contract is
documented in neither the model card (which contains one occurrence of the word
"tool", in the phrase "assistive tools") nor anywhere a client could discover it,
and the expected format of the string is never specified.

## The rest of the render-side failures

| input, legal under the OpenAI schema | result |
| --- | --- |
| `role: "tool"` message | `TemplateError: Invalid message role: tool` |
| assistant `content: null` + `tool_calls` | `UndefinedError: 'str' is undefined` |
| `tools=[...]` passed normally | silently ignored, see above |
| `message.tool_calls` | never read; tool calls must be nested in `content.blocks` |

Eleven of ChatSpec's thirteen conversation shapes fail to render at all.

### The error paths are themselves broken

`str` does not exist in `transformers`' Jinja sandbox. Verified directly:

```python
_compile_jinja_template("{{ str(1) }}").render()
# UndefinedError: 'str' is undefined
```

So all three `raise_exception("Invalid ... content: " + str(content))` calls in the
template are unreachable. Instead of the diagnostic its authors wrote, a user gets
`UndefinedError: 'str' is undefined`, which points at nothing.

## The token rename breaks vLLM's Apertus tool parser

Token ids 61–72 are identical between Apertus 2509 and v1.1. Only the surface
strings changed:

| id | 2509 | v1.1 |
| --- | --- | --- |
| 61 | `<\|system_start\|>` | `<SPECIAL_61>` |
| 67 | `<\|assistant_start\|>` | `<SPECIAL_67>` |
| 71 | `<\|tools_prefix\|>` | `<SPECIAL_71>` |
| 72 | `<\|tools_suffix\|>` | `<SPECIAL_72>` |

vLLM ships a dedicated `apertus_tool_parser` that extracts tool calls by matching
the literal string `<|tools_prefix|>`. Because v1.1 detokenises id 71 as
`<SPECIAL_71>`, that parser cannot match v1.1 output even if the model emits a
correct tool call. The semantics of these twelve tokens now exist nowhere in the
model artefacts except inside the Jinja template.

## A canonical template already exists and is not the one shipped

`swiss-ai/apertus-format`'s `src/templates/chat_template.jinja` is byte-identical
(sha256 `56f72c27fa2e5653…`, 14601 bytes) to what `Apertus-8B-Instruct-2509`
ships. It renders tools itself from the standard `tools` argument as TypeScript
type declarations, reads `message.tool_calls`, and handles `role: "tool"`. The
v1.1 template dropped all three.

## Defects that are in the canonical template too

Retargeting the canonical template onto v1.1's token names was not sufficient, so
these affect Apertus 2509 as well:

1. **`render_tools` expects flattened tools.** It reads `tool.description` and
   `tool.name`, but every OpenAI-compatible server nests those under
   `tool.function`. Result: `UndefinedError: 'dict object' has no attribute 'description'`.
2. **`function.arguments` is string-concatenated**, so a client sending arguments
   as a JSON object rather than a JSON string fails.
3. **Assistant `content: null` is rejected** (`Invalid assistant content`), which
   is exactly what the OpenAI API sends alongside tool calls.
4. **Prefix instability across a tool round-trip.** A tool episode is modelled as
   one continuous assistant span, so `<|assistant_start|>` is emitted only when not
   already inside one — but the generation prompt closed and reopened the span
   unconditionally. When the history ends on a tool result, the model is
   conditioned on a turn boundary that the next render denies, invalidating every
   cached token past it and showing the model a history it did not produce.
5. **Content as a list of typed parts is rejected** for user and system messages.

## Proposed fix

[`build_fix.py`](build_fix.py) derives a corrected template from Swiss AI's own
canonical one by explicit, auditable patches, and refuses to run if the canonical
template's shape changes. Output: [`Apertus-v1.1-Instruct-fixed.jinja`](Apertus-v1.1-Instruct-fixed.jinja).

Against ChatSpec's 13 shapes and 6 properties (78 checks):

| | pass | fail | error | skip |
| --- | --- | --- | --- | --- |
| shipped v1.1 | 10 | 0 | 11 | 57 |
| fixed | **65** | **0** | **0** | 13 |

The remaining skips are `marker_balance`, which cannot discover marker pairs from
unnamed `<SPECIAL_NN>` tokens — itself an argument for restoring the names.

A full OpenAI tool round-trip now renders, and matches the format documented in
`swiss-ai/apertus-format/docs/format.md`:

```
<|system_start|>You are Apertus, a helpful assistant created by the SwissAI initiative.
Knowledge cutoff: 2024-04
Current date: 2026-07-27<|system_end|>
<|developer_start|>Deliberation: disabled
Tool Capabilities:
// Get the weather for a city.
type get_weather = (_: {
// City name
city: string
}) => any;<|developer_end|>
<|user_start|>Weather in Bern?<|user_end|>
<|assistant_start|><|tools_prefix|>[{"get_weather": {"city": "Bern"}}]<|tools_suffix|>[16C, cloudy]It is 16C and cloudy in Bern.<|assistant_end|>
```

and prefix stability holds across the round-trip: rendering at turn *N* (history
ending on the tool result) produces a literal prefix of the render at turn *N+1*.

Two changes are recommended separately from the template:

- Restore the semantic names for token ids 61–72 in `tokenizer_config.json`, which
  is what makes vLLM's existing `apertus_tool_parser` work.
- Replace `str(...)` in `raise_exception` calls, or drop it, so validation errors
  are readable.

## Not yet verified

Whether the model's *behaviour* improves. Everything here concerns the prompt the
model is given. Confirming that Apertus v1.1 was trained to emit
`<|tools_prefix|>[...]<|tools_suffix|>` and does so once prompted correctly
requires running the weights, which is the next step.
