"""eva/agent/providers.py - the model providers EVA can use. No Frappe imports.

History is always stored in Anthropic's message format. Anthropic gets it as is. Every other
provider is reached through the OpenAI-compatible Chat Completions API: the history is translated
on the way out, and the reply is translated back into the same block format before it's stored.
So a chat keeps working when an admin switches provider halfway through it.
"""
import base64
import io
import json
import re
import uuid
from dataclasses import dataclass, field

ANTHROPIC_BETAS = ["server-side-fallback-2026-07-01"]


@dataclass(frozen=True)
class Provider:
	name: str
	kind: str  # anthropic | openai
	key_field: str
	base_url: str | None = None
	web_search: bool = False  # Anthropic's server-side web search tool
	reasoning: bool = False  # accepts reasoning_effort
	pdf: bool = False  # reads PDF file parts itself; otherwise EVA sends the PDF's text
	key_required: bool = True
	custom_url: bool = False  # the admin can give a base URL


PROVIDERS = {
	p.name: p
	for p in (
		Provider("Anthropic", "anthropic", "api_key", web_search=True, pdf=True),
		Provider("OpenAI", "openai", "openai_api_key", reasoning=True, pdf=True),
		Provider("Google Gemini", "openai", "gemini_api_key", "https://generativelanguage.googleapis.com/v1beta/openai/", reasoning=True),
		Provider("DeepSeek", "openai", "deepseek_api_key", "https://api.deepseek.com/v1"),
		Provider("Mistral", "openai", "mistral_api_key", "https://api.mistral.ai/v1"),
		Provider("xAI Grok", "openai", "xai_api_key", "https://api.x.ai/v1"),
		Provider("Groq", "openai", "groq_api_key", "https://api.groq.com/openai/v1"),
		Provider("OpenRouter", "openai", "openrouter_api_key", "https://openrouter.ai/api/v1"),
		Provider("Ollama (local)", "openai", "custom_api_key", "http://localhost:11434/v1", key_required=False, custom_url=True),
		Provider("Other (OpenAI-compatible)", "openai", "custom_api_key", key_required=False, custom_url=True),
	)
}
DEFAULT_PROVIDER = "Anthropic"


def get_provider(name: str | None) -> Provider:
	return PROVIDERS.get(name or DEFAULT_PROVIDER) or PROVIDERS[DEFAULT_PROVIDER]


@dataclass
class Reply:
	blocks: list[dict]  # Anthropic-format content blocks, ready to store and replay
	stop: str  # end_turn | tool_use | max_tokens | pause_turn | refusal | other
	usage: dict = field(default_factory=dict)  # Anthropic usage key names
	context_tokens: int = 0


def make_adapter(provider: Provider, api_key: str | None, base_url: str | None = None, timeout: float = 600.0, max_retries: int = 2):
	if provider.kind == "anthropic":
		return AnthropicAdapter(provider, api_key, timeout, max_retries)
	return OpenAIAdapter(provider, api_key, base_url or provider.base_url, timeout, max_retries)


# ---------------------------------------------------------------- Anthropic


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


class AnthropicAdapter:
	def __init__(self, provider, api_key, timeout, max_retries):
		import anthropic

		self.sdk = anthropic
		self.provider = provider
		self.client = anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=max_retries)

	def respond(self, cfg, system, tools, messages, on_text, cancelled) -> Reply | None:
		with self.client.beta.messages.stream(
			model=cfg.model,
			max_tokens=cfg.max_tokens,
			system=system,
			tools=tools,
			messages=messages,
			thinking={"type": "adaptive"},
			output_config={"effort": cfg.effort},
			cache_control={"type": "ephemeral"},
			betas=ANTHROPIC_BETAS,
			fallbacks="default",
		) as stream:
			for event in stream:
				if cancelled():
					return None
				if event.type == "text":
					on_text(event.text)
			message = stream.get_final_message()
		u = message.usage
		usage = {k: getattr(u, k, 0) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
		blocks = [] if message.stop_reason == "refusal" else echoable([b.model_dump(mode="json", exclude_none=True) for b in message.content])
		context = usage["input_tokens"] + usage["cache_read_input_tokens"] + usage["cache_creation_input_tokens"]
		return Reply(blocks, message.stop_reason, usage, context)

	def ping(self, model: str) -> None:
		self.client.messages.create(model=model, max_tokens=64, messages=[{"role": "user", "content": "Reply with OK."}])

	def list_models(self) -> list[dict]:
		return [{"id": m.id, "label": getattr(m, "display_name", None) or m.id} for m in self.client.models.list(limit=1000)]

	def error_code(self, e: Exception) -> str | None:
		a = self.sdk
		if isinstance(e, a.AuthenticationError):
			return "bad_api_key"
		if isinstance(e, a.RateLimitError):
			return "rate_limited"
		if isinstance(e, a.NotFoundError):
			return "model_not_found"
		if isinstance(e, a.BadRequestError):
			return "no_credit" if "credit balance" in str(e).lower() else "bad_request"
		if isinstance(e, a.APIStatusError):
			return "no_credit" if "credit balance" in str(e).lower() else f"api_{e.status_code}"
		if isinstance(e, a.APIConnectionError):
			return "connection_error"
		return None


# ---------------------------------------------------------------- OpenAI-compatible

# Optional request parameters some compatible servers reject. When one is named in a 400, the
# request is sent again without it, and this process stops sending it to that server.
OPTIONAL_PARAMS = ("reasoning_effort", "stream_options", "parallel_tool_calls")
EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}
NOT_CHAT = ("embed", "tts", "whisper", "dall-e", "moderation", "transcribe", "image", "audio", "realtime", "search", "davinci", "babbage", "rerank", "sora", "veo", "imagen", "aqa")
_dropped: dict[tuple, set] = {}


def _pdf_text(data: str) -> str:
	try:
		from pypdf import PdfReader

		reader = PdfReader(io.BytesIO(base64.b64decode(data)))
		return "\n\n".join((page.extract_text() or "") for page in reader.pages).strip()
	except Exception:
		return ""


def _result_text(block: dict) -> str:
	content = block.get("content")
	if isinstance(content, list):
		content = "\n".join(c.get("text", "") for c in content if c.get("type") == "text")
	text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
	return f"Error: {text}" if block.get("is_error") else text


def _user_part(block: dict, pdf_ok: bool) -> dict | None:
	kind = block.get("type")
	if kind == "text":
		return {"type": "text", "text": block.get("text", "")}
	src = block.get("source") or {}
	if kind == "image":
		url = src.get("url") if src.get("type") == "url" else f"data:{src.get('media_type')};base64,{src.get('data')}"
		return {"type": "image_url", "image_url": {"url": url}}
	if kind == "document":
		title = block.get("title") or "document"
		if src.get("type") == "text":
			return {"type": "text", "text": f'<document title="{title}">\n{src.get("data", "")}\n</document>'}
		if src.get("type") == "base64" and src.get("media_type") == "application/pdf":
			if pdf_ok:
				name = title if title.lower().endswith(".pdf") else f"{title}.pdf"
				return {"type": "file", "file": {"filename": name, "file_data": f"data:application/pdf;base64,{src.get('data')}"}}
			text = _pdf_text(src.get("data", ""))
			return {"type": "text", "text": f'<document title="{title}">\n{text or "(This PDF has no readable text, for example a scan.)"}\n</document>'}
	return None


def to_openai_messages(system: list[dict], messages: list[dict], pdf_ok: bool) -> list[dict]:
	"""Translate stored Anthropic-format history. Thinking and Anthropic web search blocks are
	Anthropic-only and are left out; the text the model wrote around them is kept."""
	out = [{"role": "system", "content": "\n\n".join(b.get("text", "") for b in system)}]
	for m in messages:
		blocks = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
		if m["role"] == "assistant":
			text = "\n\n".join(b["text"] for b in blocks if b.get("type") == "text" and b.get("text"))
			calls = [
				{"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}}
				for b in blocks
				if b.get("type") == "tool_use"
			]
			if not text and not calls:
				continue
			msg = {"role": "assistant", "content": text or None}
			if calls:
				msg["tool_calls"] = calls
			out.append(msg)
			continue
		parts = []
		for b in blocks:
			if b.get("type") == "tool_result":
				# Tool results must come straight after the assistant's calls, before other content.
				out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": _result_text(b)})
			else:
				part = _user_part(b, pdf_ok)
				if part:
					parts.append(part)
		if parts:
			out.append({"role": "user", "content": parts})
	return out


def to_openai_tools(tools: list[dict]) -> list[dict]:
	return [
		{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""), "parameters": t["input_schema"]}}
		for t in tools
		if "input_schema" in t  # Anthropic server tools such as web_search have no equivalent
	]


class OpenAIAdapter:
	def __init__(self, provider, api_key, base_url, timeout, max_retries):
		import openai

		self.sdk = openai
		self.provider = provider
		self.base_url = base_url
		# Local servers such as Ollama ignore the key, but the SDK needs one.
		self.client = openai.OpenAI(api_key=api_key or "not-needed", base_url=base_url, timeout=timeout, max_retries=max_retries)

	def _params(self, cfg, system, tools, messages) -> dict:
		params = {
			"model": cfg.model,
			"messages": to_openai_messages(system, messages, self.provider.pdf),
			"stream": True,
			"stream_options": {"include_usage": True},
		}
		api_tools = to_openai_tools(tools)
		if api_tools:
			params["tools"] = api_tools
			params["parallel_tool_calls"] = True
		if self.provider.reasoning and cfg.effort in EFFORT:
			params["reasoning_effort"] = EFFORT[cfg.effort]
		for name in _dropped.get((self.base_url, cfg.model), ()):
			params.pop(name, None)
		return params

	def _open(self, params: dict):
		"""Start the stream, dropping optional parameters the server says it doesn't accept."""
		while True:
			try:
				return self.client.chat.completions.create(**params)
			except self.sdk.BadRequestError as e:
				message = str(e).lower()
				name = next((p for p in OPTIONAL_PARAMS if p in params and p.replace("_", "") in message.replace("_", "")), None)
				if not name:
					raise
				_dropped.setdefault((self.base_url, params["model"]), set()).add(name)
				params.pop(name)

	def respond(self, cfg, system, tools, messages, on_text, cancelled) -> Reply | None:
		stream = self._open(self._params(cfg, system, tools, messages))
		text, calls, finish, usage = [], {}, None, None
		try:
			for chunk in stream:
				if cancelled():
					return None
				if getattr(chunk, "usage", None):
					usage = chunk.usage
				if not chunk.choices:
					continue
				choice = chunk.choices[0]
				delta = choice.delta
				if delta is not None:
					if delta.content:
						text.append(delta.content)
						on_text(delta.content)
					for tc in delta.tool_calls or []:
						key = tc.index if tc.index is not None else len(calls)
						call = calls.setdefault(key, {"id": None, "name": "", "args": []})
						if tc.id:
							call["id"] = tc.id
						if tc.function is not None:
							if tc.function.name:
								call["name"] += tc.function.name
							if tc.function.arguments:
								call["args"].append(tc.function.arguments)
				if choice.finish_reason:
					finish = choice.finish_reason
		finally:
			stream.close()

		blocks = []
		if "".join(text).strip():
			blocks.append({"type": "text", "text": "".join(text)})
		for key in sorted(calls):
			call = calls[key]
			raw = "".join(call["args"]).strip() or "{}"
			try:
				args = json.loads(raw)
			except json.JSONDecodeError:
				if finish == "length":
					args = {}  # cut off; the loop sees max_tokens with a tool call and stops safely
				else:
					raise ValueError("tool arguments are not valid JSON") from None
			if not isinstance(args, dict):
				raise ValueError("tool arguments are not an object")
			blocks.append({"type": "tool_use", "id": call["id"] or f"call_{uuid.uuid4().hex[:24]}", "name": call["name"], "input": args})

		has_calls = any(b["type"] == "tool_use" for b in blocks)
		if finish == "length":
			stop = "max_tokens"
		elif finish == "content_filter":
			stop, blocks = "refusal", []
		elif has_calls:
			stop = "tool_use"  # some servers report "stop" even when they called tools
		else:
			stop = "end_turn"

		prompt = getattr(usage, "prompt_tokens", 0) or 0
		details = getattr(usage, "prompt_tokens_details", None)
		cached = (getattr(details, "cached_tokens", 0) or 0) if details else 0
		totals = {
			"input_tokens": max(prompt - cached, 0),
			"output_tokens": getattr(usage, "completion_tokens", 0) or 0,
			"cache_read_input_tokens": cached,
			"cache_creation_input_tokens": 0,
		}
		return Reply(blocks, stop, totals, prompt)

	def ping(self, model: str) -> None:
		self.client.chat.completions.create(model=model, messages=[{"role": "user", "content": "Reply with OK."}])

	def list_models(self) -> list[dict]:
		models = []
		for m in self.client.models.list():
			model_id = m.id.removeprefix("models/")
			if not any(word in model_id.lower() for word in NOT_CHAT):
				models.append({"id": model_id, "label": model_id})
		return sorted(models, key=lambda m: m["id"])

	def error_code(self, e: Exception) -> str | None:
		o = self.sdk
		text = str(e).lower()
		if isinstance(e, o.AuthenticationError):
			return "bad_api_key"
		if isinstance(e, o.RateLimitError):
			return "no_credit" if "quota" in text or "billing" in text or "credit" in text else "rate_limited"
		if isinstance(e, o.NotFoundError):
			return "model_not_found"
		if isinstance(e, o.PermissionDeniedError):
			return "model_not_allowed"
		if isinstance(e, o.BadRequestError):
			return "bad_request"
		if isinstance(e, o.APIStatusError):
			return "no_credit" if e.status_code == 402 else f"api_{e.status_code}"
		if isinstance(e, (o.APIConnectionError, o.APITimeoutError)):
			return "connection_error"
		return None


# ---------------------------------------------------------------- a sensible default model


# Dated snapshots, previews and special-purpose models are skipped when a plain model exists.
SPECIAL = re.compile(
	r"(preview|exp\b|experimental|beta|\d{4}-\d{2}-\d{2}|\d{8}|-\d{4}$|vision|instruct|tts|audio|search|realtime|codex|nano|oss|guard|thinking|research|computer|lite|embed)",
	re.IGNORECASE,
)
# Per provider, the tiers to try in order: a capable all-rounder first, since EVA works through many tool calls.
TIERS = {
	"Anthropic": [r"sonnet", r"opus", r"haiku"],
	"OpenAI": [r"^gpt-\d+(\.\d+)?$", r"^gpt-\d+(\.\d+)?-mini$", r"^gpt-", r"^o\d"],
	"Google Gemini": [r"^gemini-[\d.]+-pro$", r"^gemini-[\d.]+-flash$", r"^gemini-"],
	"DeepSeek": [r"^deepseek-chat$", r"^deepseek-"],
	"Mistral": [r"^mistral-large-latest$", r"^mistral-medium-latest$", r"large", r"medium"],
	"xAI Grok": [r"^grok-[\d.]+$", r"^grok-"],
	"Groq": [r"llama.*70b", r"qwen", r"llama"],
	"OpenRouter": [r"^anthropic/claude-sonnet", r"^openai/gpt-\d+(\.\d+)?$", r"^google/gemini-[\d.]+-pro$"],
}


def _version(model_id: str) -> tuple:
	return tuple(int(n) for n in re.findall(r"\d+", model_id))


def pick_default(provider_name: str, models: list[dict]) -> dict | None:
	"""The model to fill in when an admin picks a provider: the newest model of the best tier."""
	if not models:
		return None
	for strict in (True, False):
		pool = [m for m in models if not (strict and SPECIAL.search(m["id"]))]
		for tier in TIERS.get(provider_name, []):
			matches = [m for m in pool if re.search(tier, m["id"], re.IGNORECASE)]
			if matches:
				return max(matches, key=lambda m: _version(m["id"]))
	plain = [m for m in models if not SPECIAL.search(m["id"])]
	return (plain or models)[0]
