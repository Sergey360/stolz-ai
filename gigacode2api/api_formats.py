"""Text-only OpenAI wire formats. No conversation or response store."""

import time
import uuid
from dataclasses import dataclass

from .api_cli import Failure
from .protocol import wire

CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"


def invalid(param):
    raise Failure(
        400,
        "invalid_parameter",
        "Параметр отсутствует, недопустим или не поддерживается.",
        param,
    )


def fields(obj, allowed, param):
    if not isinstance(obj, dict):
        invalid(param)
    for k in obj:
        if k not in allowed:
            invalid(f"{param}.{k}" if param else k)


def text(value, param):
    if not isinstance(value, str) or not value.strip():
        invalid(param)
    return value


def content(value, param, chat, role):
    if isinstance(value, str):
        return text(value, param)
    if not isinstance(value, list):
        invalid(param)
    parts = []
    for part in value:
        fields(part, {"type", "text"}, param)
        kinds = {"text"} if chat else {"input_text"}
        if not chat and role == "assistant":
            kinds.add("output_text")
        if part.get("type") not in kinds or not isinstance(part.get("text"), str):
            invalid(param)
        parts.append(part["text"])
    return text("".join(parts), param)


@dataclass
class Request:
    chat: bool
    model: str
    messages: list
    effort: str | None
    stream: bool
    include_usage: bool

    @property
    def effort_param(self):
        return "reasoning_effort" if self.chat else "reasoning.effort"


def parse(path, obj):
    chat = path == CHAT
    common = {"model", "stream", "store"}
    allowed = (
        {"messages", "reasoning_effort", "stream_options"}
        if chat
        else {"input", "instructions", "reasoning"}
    )
    fields(obj, common | allowed, "")
    model = text(obj.get("model"), "model")
    if obj.get("store", False) is not False:
        invalid("store")
    stream = obj.get("stream", False)
    if type(stream) is not bool:
        invalid("stream")

    messages = []
    use = False
    if chat:
        key = "messages"
        effort = obj.get("reasoning_effort")
        if "stream_options" in obj:
            fields(obj["stream_options"], {"include_usage"}, "stream_options")
            use = obj["stream_options"].get("include_usage", False)
            if not stream or type(use) is not bool:
                invalid("stream_options")
    else:
        key = "input"
        reasoning = obj.get("reasoning", {})
        fields(reasoning, {"effort"}, "reasoning")
        effort = reasoning.get("effort")
        if "instructions" in obj:
            messages.append(
                dict(role="system", content=text(obj["instructions"], "instructions"))
            )
    if effort is not None:
        text(effort, "reasoning_effort" if chat else "reasoning.effort")

    items = obj.get(key)
    if not chat and isinstance(items, str):
        items = [dict(role="user", content=items)]
    if not isinstance(items, list) or not items or len(items) > 1024:
        invalid(key)
    for index, item in enumerate(items):
        param = f"{key}[{index}]"
        fields(
            item, {"role", "content"} if chat else {"type", "role", "content"}, param
        )
        if item.get("type", "message") != "message":
            invalid(param + ".type")
        role = item.get("role")
        if role not in ("system", "developer", "user", "assistant"):
            invalid(param + ".role")
        messages.append(
            dict(
                role=role,
                content=content(item.get("content"), param + ".content", chat, role),
            )
        )
    if messages[-1]["role"] != "user":
        invalid(key)
    return Request(chat, model, messages, effort, stream, use)


def tokens(usage, chat):
    if isinstance(usage, dict):
        a, b = usage.get("input_tokens"), usage.get("output_tokens")
        total = usage.get("total_tokens")
        if all(type(n) is int and n >= 0 for n in (a, b, total)):
            if chat:
                return dict(prompt_tokens=a, completion_tokens=b, total_tokens=total)
            return dict(input_tokens=a, output_tokens=b, total_tokens=total)
    return None


class Output:
    """Encode the same validated answer as JSON or as typed SSE events."""

    def __init__(self, request, write):
        self.req, self.write = request, write
        suffix = uuid.uuid4().hex
        self.id = ("chatcmpl-" if request.chat else "resp_") + suffix
        self.item_id = "msg_" + suffix
        self.created = int(time.time())
        self.seq = 0
        self.started = False

    def chat(self, choices, **kwargs):
        return dict(
            id=self.id,
            object="chat.completion.chunk" if self.req.stream else "chat.completion",
            created=self.created,
            model=self.req.model,
            choices=choices,
            **kwargs,
        )

    def chunk(self, delta, stop=None):
        value = self.chat([dict(index=0, delta=delta, finish_reason=stop)])
        self.write(f"data: {wire(value)}\n\n")

    @staticmethod
    def part(value):
        return dict(type="output_text", text=value, annotations=[], logprobs=[])

    def item(self, value=None):
        return dict(
            id=self.item_id,
            type="message",
            role="assistant",
            status="in_progress" if value is None else "completed",
            content=[] if value is None else [self.part(value)],
        )

    def response(self, value=None, usage=None):
        return dict(
            id=self.id,
            object="response",
            created_at=self.created,
            status="in_progress" if value is None else "completed",
            model=self.req.model,
            error=None,
            incomplete_details=None,
            output=[] if value is None else [self.item(value)],
            parallel_tool_calls=False,
            tools=[],
            tool_choice="none",
            store=False,
            usage=usage,
            metadata={},
            temperature=None,
            top_p=None,
            instructions=None,
        )

    def event(self, kind, **kwargs):
        event = dict(type=kind, sequence_number=self.seq, **kwargs)
        self.seq += 1
        self.write(f"event: {kind}\ndata: {wire(event)}\n\n")

    def part_event(self, kind, **kwargs):
        self.event(
            kind, item_id=self.item_id, output_index=0, content_index=0, **kwargs
        )

    def delta(self, value):
        if not self.req.stream:
            return
        if not self.started:
            self.started = True
            if self.req.chat:
                self.chunk(dict(role="assistant", content=""))
            else:
                self.event("response.created", response=self.response())
                self.event("response.in_progress", response=self.response())
                self.event(
                    "response.output_item.added", output_index=0, item=self.item()
                )
                self.part_event("response.content_part.added", part=self.part(""))
        if self.req.chat:
            self.chunk(dict(content=value))
        else:
            self.part_event("response.output_text.delta", delta=value, logprobs=[])

    def finish(self, value, usage):
        counts = tokens(usage, self.req.chat)
        if self.req.chat:
            if not self.req.stream:
                message = dict(role="assistant", content=value)
                return self.chat(
                    [dict(index=0, message=message, finish_reason="stop")], usage=counts
                )
            self.chunk({}, "stop")
            if self.req.include_usage and counts is not None:
                self.write("data: " + wire(self.chat([], usage=counts)) + "\n\n")
            self.write("data: [DONE]\n\n")
        else:
            result = self.response(value, counts)
            if not self.req.stream:
                return result
            self.part_event("response.output_text.done", text=value, logprobs=[])
            self.part_event("response.content_part.done", part=self.part(value))
            self.event(
                "response.output_item.done", output_index=0, item=self.item(value)
            )
            self.event("response.completed", response=result)

    def error(self, failure):
        if self.req.chat:
            self.write("data: " + wire({"error": failure.error}) + "\n\n")
        else:
            self.event(
                "error", **{k: failure.error[k] for k in ("code", "message", "param")}
            )
