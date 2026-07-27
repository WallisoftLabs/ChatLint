"""Retarget Swiss AI's canonical Apertus chat template onto v1.1's token names.

The v1.1 instruct models ship a template that cannot consume the OpenAI message
schema: no `tool` role, `message.tool_calls` ignored, and the standard `tools`
argument ignored in favour of a pre-formatted `formatted_tools` string that is
documented nowhere. Swiss AI's own canonical template in swiss-ai/apertus-format
handles all three correctly, and is byte-identical to what Apertus 2509 ships.

v1.1 kept the same twelve special-token ids (61-72) but renamed them from
semantic names to unnamed `<SPECIAL_NN>` placeholders. So the fix is a
substitution, not a rewrite: the model was trained on these token ids either way.
"""

from __future__ import annotations

import pathlib

# id -> (name in the canonical template, surface string in v1.1)
TOKENS = {
    61: ("<|system_start|>", "<SPECIAL_61>"),
    62: ("<|system_end|>", "<SPECIAL_62>"),
    63: ("<|developer_start|>", "<SPECIAL_63>"),
    64: ("<|developer_end|>", "<SPECIAL_64>"),
    65: ("<|user_start|>", "<SPECIAL_65>"),
    66: ("<|user_end|>", "<SPECIAL_66>"),
    67: ("<|assistant_start|>", "<SPECIAL_67>"),
    68: ("<|assistant_end|>", "<SPECIAL_68>"),
    69: ("<|inner_prefix|>", "<SPECIAL_69>"),
    70: ("<|inner_suffix|>", "<SPECIAL_70>"),
    71: ("<|tools_prefix|>", "<SPECIAL_71>"),
    72: ("<|tools_suffix|>", "<SPECIAL_72>"),
}

HERE = pathlib.Path(__file__).parent


def build() -> str:
    src = (HERE / "canonical.jinja").read_text(encoding="utf-8")
    for _id, (old, new) in TOKENS.items():
        if old not in src:
            raise SystemExit(f"canonical template does not contain {old}")
        src = src.replace(old, new)

    # v1.1-4B-Instruct has no vision tower and no <|image|> token, so an image
    # part cannot be represented. Fail loudly instead of emitting a token the
    # tokenizer will split into ordinary text.
    src = src.replace(
        "{%- set image_token = '<|image|>' -%}",
        "{%- set image_token = none -%}",
    )
    src = src.replace(
        """                    {%- elif part.type == "image" -%}
                        {{ image_token }}""",
        """                    {%- elif part.type == "image" -%}
                        {{- raise_exception("This model is text-only and cannot accept image parts") -}}""",
    )

    # Bug in the canonical template, not specific to v1.1. render_tools reads
    # tool.description and tool.name, but every OpenAI-compatible server nests
    # those under tool.function. Accept both.
    src = _require_replace(
        src,
        """{%- macro render_tools(tools) -%}
    {%- for tool in tools %}
        {{- "// " + tool.description + "\\n" }}""",
        """{%- macro render_tools(tools) -%}
    {%- for raw_tool in tools %}
        {%- set tool = raw_tool.function if raw_tool.function is defined else raw_tool -%}
        {{- "// " + tool.description + "\\n" }}""",
    )

    # Same class of bug on the call side: `arguments` is concatenated as a
    # string, but clients legitimately send it as a JSON object.
    src = _require_replace(
        src,
        """                    {%- set function = tool_call.function -%}
                    {{- '{"' + function.name + '": ' + function.arguments + '}' }}""",
        """                    {%- set function = tool_call.function -%}
                    {%- set arguments = function.arguments if function.arguments is string else function.arguments | tojson -%}
                    {{- '{"' + function.name + '": ' + arguments + '}' }}""",
    )
    src = _require_replace(
        src,
        """                            {{- '{"' + tool_call.name + '": ' + tool_call.arguments + '}' }}""",
        """                            {%- set arguments = tool_call.arguments if tool_call.arguments is string else tool_call.arguments | tojson -%}
                            {{- '{"' + tool_call.name + '": ' + arguments + '}' }}""",
    )

    # `content: null` on an assistant message carrying tool calls is what the
    # OpenAI API sends, and the canonical template rejects it outright. Treat it
    # as "no visible content" and fall through to the tool_calls block.
    src = _require_replace(
        src,
        """        {%- if "content" in message -%}
            {%- if message.content is string and (ns.assistant_format is none or ns.assistant_format == "string") -%}""",
        """        {%- if "content" in message -%}
            {%- if message.content is none -%}
                {%- if ns.in_tool -%}
                    {{ ']' }}
                    {%- set ns.in_tool = false -%}
                {%- endif -%}
            {%- elif message.content is string and (ns.assistant_format is none or ns.assistant_format == "string") -%}""",
    )

    # Prefix stability. A tool episode is one continuous assistant span, so the
    # template only emits <|assistant_start|> when not already inside one -- but
    # the generation prompt closed and reopened the span unconditionally. When
    # the history ended on a tool result the model was conditioned on a turn
    # boundary that the next render denies, and every cached token past it is
    # invalid. Continue the open span instead.
    src = _require_replace(
        src,
        """{%- if ns.in_assistant and not (continue_assistant_message is defined and continue_assistant_message) and not ns.waiting_for_tool_outputs -%}
    {{ end_assistant_token }}
{%- endif -%}
{%- if add_generation_prompt -%}
    {{ assistant_token }}
{%- endif -%}""",
        """{%- if ns.in_assistant and not (continue_assistant_message is defined and continue_assistant_message) and not ns.waiting_for_tool_outputs and not add_generation_prompt -%}
    {{ end_assistant_token }}
{%- endif -%}
{%- if add_generation_prompt and not ns.in_assistant -%}
    {{ assistant_token }}
{%- endif -%}""",
    )

    # Same for user content. The canonical template accepts Apertus's own
    # `content: {"parts": [...]}` shape but not OpenAI's plain list of parts.
    src = _require_replace(
        src,
        """            {%- else -%}
                {{- raise_exception("Invalid user message: " + message.role) -}}
            {%- endif -%}
            {{ end_user_token }}""",
        """            {%- elif message.content is sequence -%}
                {%- for part in message.content -%}
                    {%- if part.type == "text" -%}
                        {{ part.text }}
                    {%- else -%}
                        {{- raise_exception("Invalid user part: " + part.type) -}}
                    {%- endif -%}
                {%- endfor -%}
            {%- else -%}
                {{- raise_exception("Invalid user message: " + message.role) -}}
            {%- endif -%}
            {{ end_user_token }}""",
    )

    # System content as a list of typed parts is legal under the OpenAI schema.
    src = _require_replace(
        src,
        """        {%- elif messages[0].content is mapping and "text" in messages[0].content -%}
            {{ system_token + messages[0].content.text + end_system_token }}""",
        """        {%- elif messages[0].content is mapping and "text" in messages[0].content -%}
            {{ system_token + messages[0].content.text + end_system_token }}
        {%- elif messages[0].content is sequence -%}
            {{ system_token }}
            {%- for part in messages[0].content -%}
                {%- if part.type == "text" -%}
                    {{ part.text }}
                {%- else -%}
                    {{- raise_exception("Invalid system content part type: " + part.type) -}}
                {%- endif -%}
            {%- endfor -%}
            {{ end_system_token }}""",
    )
    return src


def _require_replace(src: str, old: str, new: str) -> str:
    if old not in src:
        raise SystemExit(f"canonical template shape changed, patch no longer applies:\n{old[:120]}")
    return src.replace(old, new)


if __name__ == "__main__":
    out = build()
    (HERE / "Apertus-v1.1-Instruct-fixed.jinja").write_text(out, encoding="utf-8")
    print(f"wrote Apertus-v1.1-Instruct-fixed.jinja ({len(out)} bytes)")
