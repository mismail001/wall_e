"""eva/agent/loop.py - no Frappe imports, so it can be tested without a bench."""
from dataclasses import dataclass, field
from typing import Callable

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


def _add_usage(total: dict, usage: dict) -> None:
	for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
		total[key] = total.get(key, 0) + (usage.get(key, 0) or 0)


def _call_model(adapter, cfg, system, tools, messages, on_text, on_reset, cancelled):
	"""Stream one model response through the provider's adapter. Returns None if the user cancelled."""
	for attempt in range(JSON_RETRIES + 1):
		try:
			return adapter.respond(cfg, system, tools, messages, on_text, cancelled)
		except ValueError:
			# JSON that could not be parsed at all. No tool_use_id exists to answer, so
			# re-issue the request. API errors are not ValueError and propagate.
			if attempt == JSON_RETRIES:
				raise TurnFailed("invalid_tool_json") from None
			on_reset()


def run_turn(
	adapter,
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

		reply = _call_model(adapter, cfg, system, tools, messages, on_text, on_reset, cancelled)
		if reply is None:
			result.stop = "cancelled"
			return result

		result.iterations += 1
		_add_usage(result.usage, reply.usage)
		result.context_tokens = reply.context_tokens
		stop = reply.stop

		if stop == "refusal":
			# A refusal can cut a tool_use off. Run nothing and keep nothing from this response.
			result.stop = "refusal"
			return result

		blocks = reply.blocks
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
