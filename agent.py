"""Model client and the tool-calling loop.

The loop owns what the model cannot: the phase deadline, retries, context
compaction, and keeping the last good summary so a cancelled task still sends a
useful `done` message.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import openai

import taskbridge
from agent_config import Config
from tools import Toolbox, ToolResult

# Endpoints word a full context window differently: Claude, OpenAI, vLLM, Gemini.
CONTEXT_FULL = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
RETRY_WAITS = (5, 15, 30, 60, 120, 180)
MAX_NUDGES = 3
WRAP = (
    "Time for this step is nearly up. Stop calling tools and reply now with your "
    "answer: the deliverables you wrote, their paths, and the key results."
)
COMPACT_NOTE = "Context was compacted to fit the model window."


def _tokens(messages: list[dict[str, Any]]) -> int:
    """Cheap estimate of the conversation size in tokens."""
    chars = 0
    for message in messages:
        content = message.get("content")
        chars += len(content) if isinstance(content, str) else len(json.dumps(content))
        for call in message.get("tool_calls") or []:
            chars += len(call.get("function", {}).get("arguments") or "")
    return int(chars / 3.4)


class Model:
    """OpenAI-compatible client with Claude prompt caching and usage reporting."""

    def __init__(self, cfg: Config, session: taskbridge.Session):
        self.cfg = cfg
        self.session = session
        self.client = openai.AsyncOpenAI(max_retries=4, timeout=1800)
        self.cache_mark = "claude" in cfg.model.lower()
        self.calls = 0
        # Input plus output tokens reported by the endpoint for this task.
        self.spent = 0
        # Endpoints differ on these two names. Each is dropped once if refused.
        self.token_limit = "max_completion_tokens"
        self.effort = cfg.effort

    def _marked(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Marks the system prompt and newest message for Claude prompt caching."""
        if not self.cache_mark or not messages:
            return messages
        out = list(messages)
        for index in {0, len(out) - 1}:
            message = out[index]
            content = message.get("content")
            if isinstance(content, str) and content:
                out[index] = {
                    **message,
                    "content": [
                        {
                            "type": "text",
                            "text": content,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                }
            else:
                out[index] = {**message, "cache_control": {"type": "ephemeral"}}
        return out

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        tool_choice: str = "auto",
        timeout: float | None = None,
    ) -> Any:
        """Sends one chat completion request and reports its token usage.

        Some endpoints refuse `max_completion_tokens` or `reasoning_effort`.
        Each refusal drops that parameter once and sends the call again, so a
        gateway difference cannot end a task.
        """
        attempt = 0
        while True:
            kwargs: dict[str, Any] = {
                "model": self.cfg.model,
                "messages": self._marked(messages),
                self.token_limit: self.cfg.max_output_tokens,
            }
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = tool_choice
            if self.effort:
                kwargs["reasoning_effort"] = self.effort
            self.calls += 1
            try:
                reply = await asyncio.wait_for(
                    self.client.chat.completions.create(**kwargs), timeout
                )
            except openai.BadRequestError as exc:
                attempt += 1
                if attempt < 3 and self._relax(str(exc)):
                    await self.session.log(
                        f"{self.cfg.model}: endpoint refused a parameter; retrying"
                    )
                    continue
                raise
            usage = getattr(reply, "usage", None)
            if usage:
                details = getattr(usage, "prompt_tokens_details", None)
                prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
                completion = int(getattr(usage, "completion_tokens", 0) or 0)
                self.spent += prompt + completion
                await self.session.usage(
                    self.cfg.model,
                    input_tokens=prompt,
                    output_tokens=completion,
                    cache_read_tokens=int(getattr(details, "cached_tokens", 0) or 0),
                )
            return reply

    def over_budget(self) -> bool:
        """True when the task's total token cap is spent."""
        cap = self.cfg.max_total_tokens
        return cap > 0 and self.spent >= cap

    def _relax(self, error: str) -> bool:
        """Drops one parameter the endpoint refused. Returns True if it did."""
        if self.token_limit == "max_completion_tokens" and "max_completion_tokens" in error:
            self.token_limit = "max_tokens"
            return True
        if self.effort and "reasoning_effort" in error:
            self.effort = None
            return True
        return False


class Agent:
    """One conversation with a model, with tools bound to the task container."""

    def __init__(
        self,
        session: taskbridge.Session,
        cfg: Config,
        model: Model,
        toolbox: Toolbox,
        label: str,
    ):
        self.session = session
        self.cfg = cfg
        self.model = model
        self.toolbox = toolbox
        self.label = label
        self.last_text = ""
        self.stripped = 0
        self.failures = 0
        self.budget_logged = False

    async def _compact(self, messages: list[dict[str, Any]], keep: int = 8) -> int:
        """Shrinks the conversation: stubs old tool text, then drops old turns.

        Every step must make progress toward the target. Dropping whole
        assistant/tool groups keeps the tool-call pairing valid.
        """
        target = self.cfg.context_tokens * 0.55
        if _tokens(messages) <= self.cfg.context_tokens * 0.72:
            return 0
        stubbed = 0
        edge = max(2, len(messages) - keep)
        for message in messages[2:edge]:
            content = message.get("content")
            if (
                message.get("role") == "tool"
                and isinstance(content, str)
                and len(content) > 300
            ):
                message["content"] = (
                    content[:280].rstrip()
                    + "\n[... older tool output trimmed to save context ...]"
                )
                stubbed += 1

        total = _tokens(messages)
        removed = 0
        limit = max(2, len(messages) - keep)
        while total > target and limit > 2 and len(messages) > 4:
            end = 3
            if messages[2].get("role") == "assistant" and messages[2].get("tool_calls"):
                while end < len(messages) and messages[end].get("role") == "tool":
                    end += 1
            block = messages[2:end]
            if not block:
                break
            for item in block:
                total -= _tokens([item])
            del messages[2:end]
            limit -= len(block)
            removed += len(block)

        if stubbed or removed:
            last = messages[-1]
            repeated = (
                last.get("role") == "user"
                and str(last.get("content") or "").startswith(COMPACT_NOTE)
            )
            if not repeated:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            COMPACT_NOTE
                            + "\nNotes recorded so far:\n"
                            + (self.toolbox.manifest.notes_text() or "(none)")
                            + "\nEvery file you wrote is still in the workdir. Continue."
                        ),
                    }
                )
            await self.session.log(
                f"{self.label}: compacted (stubbed {stubbed}, dropped {removed} messages)"
            )
        return stubbed + removed

    async def run(
        self,
        messages: list[dict[str, Any]],
        deadline: float,
        tools: list[dict[str, Any]],
        *,
        final: bool = False,
        max_steps: int = 400,
    ) -> str:
        """Runs the loop until the model answers without tools or time runs out."""
        nudges = 0
        repeated: dict[str, int] = {}
        steps = 0
        while steps < max_steps:
            steps += 1
            if self.model is not None and self.model.over_budget():
                if not self.budget_logged:
                    self.budget_logged = True
                    await self.session.log(
                        f"{self.label}: token budget spent "
                        f"({self.model.spent:,} tokens); stopping and sealing"
                    )
                break
            left = deadline - time.monotonic()
            if left <= 2:
                break
            if _tokens(messages) > self.cfg.context_tokens * 0.72:
                await self._compact(messages)
            # A short task must still get tools on its first calls, or the
            # model can never write a file. Wrap only after a few steps.
            wrapping = left < 150 and steps > 2
            if wrapping and messages[-1].get("role") != "user":
                messages.append({"role": "user", "content": WRAP})
            try:
                reply = await self.model.chat(
                    messages,
                    tools if not wrapping else None,
                    tool_choice="auto",
                    timeout=max(20.0, min(1750.0, left)),
                )
            except asyncio.TimeoutError:
                await self.session.log(f"{self.label}: model call hit its timeout")
                if wrapping:
                    break
                continue
            except openai.APIError as exc:
                if not await self._recover(exc, messages, left):
                    raise
                continue

            self.failures = 0
            choice = reply.choices[0]
            message = choice.message
            text = (message.content or "").strip()
            turn = message.model_dump(exclude_none=True)
            if wrapping or not turn.get("tool_calls"):
                turn.pop("tool_calls", None)
                if text:
                    messages.append(turn)
                    self.last_text = text
                    if final and len(text) > 40:
                        self.session.final_message = text
                if text and (wrapping or choice.finish_reason != "length"):
                    return text
                if nudges >= MAX_NUDGES:
                    return text or self.last_text
                nudges += 1
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your reply was cut at the output limit; continue from the "
                            "exact point it stopped, then finish with your answer."
                            if choice.finish_reason == "length"
                            else "Continue: finish the work and reply with your answer."
                        ),
                    }
                )
                continue

            nudges = 0
            messages.append(turn)
            for call in turn["tool_calls"]:
                function = call.get("function") or {}
                name = str(function.get("name") or "")
                raw = function.get("arguments") or "{}"
                try:
                    args = json.loads(raw)
                    if not isinstance(args, dict):
                        raise TypeError("not a JSON object")
                except (TypeError, ValueError) as exc:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id", ""),
                            "content": (
                                f"error: arguments are not a JSON object ({exc}); "
                                "send the call again with valid JSON"
                            ),
                        }
                    )
                    continue
                signature = name + json.dumps(args, sort_keys=True)[:400]
                repeated[signature] = repeated.get(signature, 0) + 1
                if repeated[signature] >= 3:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id", ""),
                            "content": (
                                "error: you already ran this exact call three times. "
                                "Change the approach, read the file, or move on."
                            ),
                        }
                    )
                    continue
                await self.session.log(
                    f"{self.label}: {name} {json.dumps(args)[:200]}"
                )
                result: ToolResult = await self.toolbox.call(name, args)
                summary = result.text
                if summary.startswith("error"):
                    await self.session.log(f"{self.label}: {name} failed: {summary[:300]}")
                if (steps % 4) == 0:
                    minutes = int((deadline - time.monotonic()) // 60)
                    summary += f"\n[time left for this phase: {minutes} min]"
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id", ""),
                        "content": summary,
                    }
                )
                if result.images:
                    await self._add_images(messages, result.images)
                if (
                    self.toolbox.writes == 0
                    and steps == 14
                    and self.toolbox.manifest.candidates
                ):
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "You have not written a deliverable yet. Write a minimal "
                                "valid version of each requested file at its exact path "
                                "now, then improve it."
                            ),
                        }
                    )
        return self.last_text

    async def _add_images(
        self, messages: list[dict[str, Any]], images: list[tuple[bytes, str]]
    ) -> None:
        """Adds rendered pages as an image message for vision models."""
        if not self.cfg.vision:
            return
        blocks: list[dict[str, Any]] = [
            {"type": "text", "text": "Image from the task container:"}
        ]
        import base64

        for data, label in images[:2]:
            if len(data) > 3_500_000:
                continue
            mime = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
            encoded = base64.b64encode(data).decode()
            blocks.append({"type": "text", "text": label})
            blocks.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{encoded}"},
                }
            )
        if len(blocks) > 1:
            messages.append({"role": "user", "content": blocks})

    async def _recover(
        self, exc: Exception, messages: list[dict[str, Any]], left: float
    ) -> bool:
        """Handles one failed model call. Returns whether to retry."""
        status = getattr(exc, "status_code", None)
        text = str(exc)
        if status == 400 and CONTEXT_FULL.search(text):
            await self._compact(messages)
            return True
        if status == 400 and self.cfg.vision and "image" in text.lower():
            self.cfg.vision = False
            await self.session.log(f"{self.label}: vision rejected; disabled for this task")
            return True
        # One malformed assistant turn (a tool call the endpoint refuses) must
        # not end the task: drop that turn and its results, then continue.
        if status == 400 and self.stripped < 2 and len(messages) > 4:
            if self._strip_last_turn(messages):
                self.stripped += 1
                await self.session.log(f"{self.label}: dropped a refused turn; continuing")
                return True
        if status is not None and status not in (408, 409, 429) and status < 500:
            return False
        if left < 30:
            return False
        wait = RETRY_WAITS[min(self.failures, len(RETRY_WAITS) - 1)]
        self.failures += 1
        wait = min(wait, max(1.0, left - 20))
        await self.session.log(
            f"{self.label}: model call failed ({text[:160]}); retrying in {wait:.0f}s"
        )
        await asyncio.sleep(wait)
        return True

    @staticmethod
    def _strip_last_turn(messages: list[dict[str, Any]]) -> bool:
        """Removes the trailing assistant tool turn and its tool results."""
        for index in range(len(messages) - 1, 1, -1):
            if messages[index].get("role") == "assistant":
                if not messages[index].get("tool_calls"):
                    return False
                del messages[index:]
                return True
        return False
