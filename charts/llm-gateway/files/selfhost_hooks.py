"""LiteLLM pre-call hook.

lab-selfhost-moe: inline $ref in tool schemas. vLLM 0.27.1's qwen3_coder
tool parser converts argument values by the declared JSON type and does not
resolve $ref. An object argument behind "$ref": "#/$defs/..." comes back as
a JSON string, so a client validating against its own schema rejects the
write. Fireworks resolves $ref, so other routes are left exactly as the
client sent them.

lab-sonnet: Claude Sonnet 5.5 rejects tool_choice type "tool" and "any".
A forced choice becomes "auto". The tool stays strict when the client set it.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

try:
    from litellm.integrations.custom_logger import CustomLogger
except ImportError:  # self-test without litellm installed
    CustomLogger = object  # type: ignore[assignment,misc]

INLINE_REF_MODELS = frozenset({"lab-selfhost-moe"})
AUTO_TOOL_CHOICE_MODELS = frozenset({"lab-sonnet"})
_DEF_KEYS = ("$defs", "definitions")


def _lookup(ref: str, defs: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    for key in _DEF_KEYS:
        prefix = f"#/{key}/"
        if ref.startswith(prefix):
            return defs.get(ref[len(prefix):])
    return None


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with local $refs expanded. A recursive $ref is left as is."""
    defs: dict[str, dict[str, Any]] = {}
    for key in _DEF_KEYS:
        defs.update(schema.get(key) or {})
    if not defs:
        return schema
    unresolved = False

    def walk(node: Any, seen: tuple[str, ...]) -> Any:
        nonlocal unresolved
        if isinstance(node, list):
            return [walk(item, seen) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str):
            target = _lookup(ref, defs)
            if target is None or ref in seen:
                unresolved = True
                return node
            # Siblings of $ref (description, default) override the target's.
            merged = {**deepcopy(target), **{k: v for k, v in node.items() if k != "$ref"}}
            return walk(merged, (*seen, ref))
        return {k: walk(v, seen) for k, v in node.items() if k not in _DEF_KEYS}

    out = walk(schema, ())
    if unresolved:
        for key in _DEF_KEYS:
            if key in schema:
                out[key] = schema[key]
    return out


def inline_tool_refs(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("model") not in INLINE_REF_MODELS:
        return data
    for tool in data.get("tools") or []:
        fn = tool.get("function") if isinstance(tool, dict) else None
        params = fn.get("parameters") if isinstance(fn, dict) else None
        if isinstance(params, dict):
            fn["parameters"] = inline_refs(params)
    return data


def _forced_tool_choice(choice: object) -> bool:
    if choice in ("required", "any"):
        return True
    if isinstance(choice, dict):
        return choice.get("type") in ("function", "tool", "any", "required")
    return False


def auto_tool_choice(data: dict[str, Any]) -> dict[str, Any]:
    """Sonnet 5.5 accepts tool_choice auto, and the conversation must end on a user turn.

    Forced types are a 400. A trailing assistant message is the old prefill shape,
    which this model also rejects. The assistant turn stays; a user turn follows it.
    """
    if data.get("model") not in AUTO_TOOL_CHOICE_MODELS:
        return data
    if _forced_tool_choice(data.get("tool_choice")):
        data["tool_choice"] = "auto"
    messages = data.get("messages")
    if not isinstance(messages, list):
        return data
    roles = [item.get("role") for item in messages if isinstance(item, dict)]
    if not roles or roles[-1] == "assistant" or "user" not in roles:
        messages.append(
            {"role": "user", "content": "Call the tool with the draft now. Do not answer in prose."}
        )
    return data


class SelfhostHooks(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):  # noqa: ANN001
        return auto_tool_choice(inline_tool_refs(data))


proxy_handler_instance = SelfhostHooks()


def _self_test() -> None:
    vehicle = {"type": "object", "properties": {"year": {"type": "integer"}}}
    params = {
        "type": "object",
        "$defs": {"Vehicle": vehicle, "Node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/Node"}}}},
        "properties": {
            "vehicle": {"anyOf": [{"$ref": "#/$defs/Vehicle"}, {"type": "null"}], "default": None},
            "plain": {"$ref": "#/$defs/Vehicle", "description": "kept"},
        },
    }
    data = {"model": "lab-selfhost-moe", "tools": [{"type": "function", "function": {"name": "w", "parameters": deepcopy(params)}}]}
    out = inline_tool_refs(data)["tools"][0]["function"]["parameters"]
    assert out["properties"]["vehicle"]["anyOf"][0] == vehicle
    assert out["properties"]["plain"] == {**vehicle, "description": "kept"}
    assert "$defs" not in out
    rec = inline_refs({"$defs": params["$defs"], "properties": {"n": {"$ref": "#/$defs/Node"}}})
    assert rec["properties"]["n"]["properties"]["next"] == {"$ref": "#/$defs/Node"}
    assert "$defs" in rec
    other = {"model": "lab-nemotron-lightning", "tools": [{"type": "function", "function": {"name": "w", "parameters": deepcopy(params)}}]}
    assert inline_tool_refs(other)["tools"][0]["function"]["parameters"] == params
    forced = {"model": "lab-sonnet", "tool_choice": {"type": "function", "function": {"name": "draft"}}}
    assert auto_tool_choice(forced)["tool_choice"] == "auto"
    assert auto_tool_choice({"model": "lab-sonnet", "tool_choice": "required"})["tool_choice"] == "auto"
    kept = {"model": "lab-haiku", "tool_choice": "required"}
    assert auto_tool_choice(kept)["tool_choice"] == "required"
    assert auto_tool_choice({"model": "lab-sonnet", "tool_choice": "auto"})["tool_choice"] == "auto"
    trailed = auto_tool_choice(
        {"model": "lab-sonnet", "tool_choice": "auto", "messages": [{"role": "assistant", "content": "looked"}]}
    )
    assert [item["role"] for item in trailed["messages"]] == ["assistant", "user"]
    untouched = {"model": "lab-haiku", "messages": [{"role": "assistant", "content": "looked"}]}
    assert auto_tool_choice(untouched)["messages"] == untouched["messages"]
    print("self-test ok")


if __name__ == "__main__":
    _self_test()
