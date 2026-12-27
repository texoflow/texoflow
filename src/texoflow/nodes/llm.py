"""``llm``: one model call, with a validated output schema and one schema-repair retry."""

from __future__ import annotations

from typing import Any, cast

from texoflow.errors import RunError
from texoflow.nodes.base import NodeCall
from texoflow.providers.base import ChatRequest, Message
from texoflow.runtime.context import prompt_with_input
from texoflow.runtime.replies import structured
from texoflow.runtime.schema import object_schema
from texoflow.runtime.values import left_empty, resolve
from texoflow.security.untrusted import with_note
from texoflow.spec.nodes import LlmNode


async def run_llm(call: NodeCall) -> Any:
    """Ask a model once; with an output schema, ask again if the answer does not fit it."""
    spec = cast(LlmNode, call.pn.spec)
    if call.model is None:  # pragma: no cover - the compiler resolves every model
        raise RunError(f"Node '{call.id}' has no model.", "Set model:.", node=call.id)
    runtime = call.ctx.runtime
    value = resolve(spec.input, call.scope)
    untrusted = call.pn.untrusted_input
    messages = []
    system = runtime.text(spec.system) if spec.system else None
    if untrusted:
        system = with_note(system)
    if system:
        messages.append(Message(role="system", content=system))
    prompt = prompt_with_input(
        runtime.text(spec.prompt),
        value,
        f"Node '{call.id}' prompt",
        untrusted=untrusted,
        empty=left_empty(spec.input, call.scope),
    )
    messages.append(Message(role="user", content=prompt))
    request = ChatRequest(
        model=call.model.model,
        messages=tuple(messages),
        output_schema=object_schema(spec.output_schema) if spec.output_schema else None,
        temperature=spec.temperature,
    )
    if spec.output_schema is None:
        response = await call.ctx.call_model(call.model, request, call.budget, call.id)
        return {"text": response.text}
    output, calls = await structured(
        call.ctx,
        call.model,
        request,
        fields=spec.output_schema,
        budget=call.budget,
        node=call.id,
        who=f"Node '{call.id}'",
    )
    if calls > 1:
        call.meta["repaired"] = True
    return output
