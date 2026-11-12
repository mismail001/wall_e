"""wall_e/agent/loop.py - no Frappe imports, so it can be tested without a bench."""
from dataclasses import dataclass, field
from typing import Callable

BETAS = ["server-side-fallback-2026-07-01"]
JSON_RETRIES = 2


class TurnFailed(Exception):
	def __init__(self, code: str):
		super().__init__(code)
		self.code = code


@dataclass
class ModelConfig:
	model: str = "claude-sonnet-5-5"
	effort: str = "medium"
	max_tokens: int = 64000
	max_iterations: int = 12


@dataclass
class TurnResult:
	stop: str  # end_turn | max_tokens | refusal | iteration_limit | cancelled
	iterations: int = 0
	usage: dict = field(default_factory=dict)
	context_tokens: int = 0  # size of the prompt on the last call, including cached tokens


def echoable(blocks: list[dict]) -> list[dict]:
	"""Return the blocks that may be stored and replayed.

	After a mid-output fallback, only text from before the last `fallback` block may be
	echoed. Web search blocks from before it are dropped too: the fallback model searched again
	after it, and its own blocks are kept.
	"""
	last = max((i for i, b in enumerate(blocks) if b["type"] == "fallback"), default=None)
	if last is None:
		return blocks
	return [b for b in blocks[:last] if b["type"] == "text"] + blocks[last + 1 :]


def _dump(message) -> list[dict]:
	return [b.model_dump(mode="json", exclude_none=True) for b in message.content]


def _add_usage(total: dict, usage) -> None:
	for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
		total[key] = total.get(key, 0) + (getattr(usage, key, 0) or 0)


def _call_model(client, cfg, system, tools, messages, on_text, on_reset, cancelled):
	"""Stream one model response. Returns None if the user cancelled during the stream."""
	for attempt in range(JSON_RETRIES + 1):
		try:
			with client.beta.messages.stream(
				model=cfg.model,
				max_tokens=cfg.max_tokens,
				system=system,
				tools=tools,
				messages=messages,
				thinking={"type": "adaptive"},
				output_config={"effort": cfg.effort},
				cache_control={"type": "ephemeral"},
				betas=BETAS,
				fallbacks="default",
			) as stream:
				for event in stream:
					if cancelled():
						return None
					if event.type == "text":
						on_text(event.text)
				return stream.get_final_message()
		except ValueError:
			# JSON the SDK could not parse at all. No tool_use_id exists to answer, so
			# re-issue the request. API errors are not ValueError and propagate.
			if attempt == JSON_RETRIES:
				raise TurnFailed("invalid_tool_json") from None
			on_reset()


def run_turn(
	client,
	cfg: ModelConfig,
	*,
	system: list[dict],
	tools: list[dict],
	messages: list[dict],
	persist: Callable[[str, list[dict]], None],
	execute_tools: Callable[[list[dict]], list[dict]],
	on_text: Callable[[str], None],
	on_reset: Callable[[], None],
	cancelled: Callable[[], bool],
) -> TurnResult:
	"""Run the model and tools until the turn ends.

	`messages` is the full append-only history and already ends with a user message.
	`persist(role, blocks)` must save and commit before the next model call.
	"""
	result = TurnResult(stop="iteration_limit")
	for _ in range(cfg.max_iterations):
		if cancelled():
			result.stop = "cancelled"
			return result

		message = _call_model(client, cfg, system, tools, messages, on_text, on_reset, cancelled)
		if message is None:
			result.stop = "cancelled"
			return result

		result.iterations += 1
		_add_usage(result.usage, message.usage)
		u = message.usage
		result.context_tokens = (
			u.input_tokens + (u.cache_read_input_tokens or 0) + (u.cache_creation_input_tokens or 0)
		)
		stop = message.stop_reason

		if stop == "refusal":
			# A refusal can cut a tool_use off. Run nothing and keep nothing from this response.
			result.stop = "refusal"
			return result

		blocks = echoable(_dump(message))
		tool_uses = [b for b in blocks if b["type"] == "tool_use"]

		if stop == "max_tokens" and tool_uses:
			# A truncated input can parse as a valid partial object, so never run it.
			raise TurnFailed("tool_input_truncated")
		if stop not in ("end_turn", "tool_use", "max_tokens", "pause_turn"):
			raise TurnFailed(f"stop_{stop}")

		messages.append({"role": "assistant", "content": blocks})
		persist("assistant", blocks)

		if stop == "pause_turn":
			# A long web search paused on the server. Sending the history back, with no new user
			# message, resumes it. Each resume counts toward max_iterations.
			continue

		if stop != "tool_use" or not tool_uses:
			result.stop = stop if stop == "max_tokens" else "end_turn"
			return result

		# One result per tool_use, all in a single user message, including failures.
		results = execute_tools(tool_uses)
		messages.append({"role": "user", "content": results})
		persist("user", results)

	return result
