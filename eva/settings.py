import frappe

from .agent.providers import PROVIDERS, Provider, get_provider, make_adapter

DT = "EVA Settings"
WRITE_OFF = "Off"
WRITE_DRAFTS = "Submittable drafts only"
WRITE_ALL = "All records"
SEP = "::"


def get():
	return frappe.get_cached_doc(DT)


def provider(cfg=None) -> Provider:
	"""The default provider."""
	return get_provider((cfg or get()).get("provider"))


def api_key(cfg=None, p: Provider | None = None) -> str | None:
	cfg = cfg or get()
	return cfg.get_password((p or provider(cfg)).key_field, raise_exception=False)


def has_key(cfg=None, p: Provider | None = None) -> bool:
	cfg = cfg or get()
	p = p or provider(cfg)
	return bool(api_key(cfg, p)) or not p.key_required


def base_url(cfg=None, p: Provider | None = None) -> str | None:
	cfg = cfg or get()
	p = p or provider(cfg)
	if p.custom_url:
		return (cfg.get("base_url") or "").strip() or p.base_url
	return p.base_url


def web_search_enabled(cfg=None, p: Provider | None = None) -> bool:
	"""Web search runs on Anthropic's servers, so only chats on Anthropic can have it."""
	cfg = cfg or get()
	return bool(cfg.allow_web_search) and (p or provider(cfg)).web_search


def adapter(cfg=None, p: Provider | None = None, timeout: float = 600.0, max_retries: int = 2):
	cfg = cfg or get()
	p = p or provider(cfg)
	return make_adapter(p, api_key(cfg, p), base_url(cfg, p), timeout=timeout, max_retries=max_retries)


def model_id(provider_name: str, model: str) -> str:
	return f"{provider_name}{SEP}{model}"


def chat_models(cfg=None) -> list[dict]:
	"""The models users may pick for a chat: the default first, then the admin's list.
	A model is offered only if its provider has a key, so every choice can actually run."""
	cfg = cfg or get()
	out, seen = [], set()

	def add(p: Provider, model: str, label: str, default: bool = False):
		mid = model_id(p.name, model)
		if model and mid not in seen and has_key(cfg, p):
			seen.add(mid)
			out.append({"id": mid, "provider": p.name, "model": model, "label": label or model, "default": default})

	if cfg.model:
		add(provider(cfg), cfg.model, cfg.model, default=True)
	for row in cfg.get("chat_models") or []:
		if row.provider in PROVIDERS:
			add(PROVIDERS[row.provider], (row.model or "").strip(), (row.label or "").strip())
	return out


def resolve(cfg, provider_name: str | None, model: str | None) -> tuple[Provider, str]:
	"""The provider and model a chat runs on. A choice the admin has since removed, or whose key
	is gone, falls back to the default, so a stored choice can never get round the list."""
	if provider_name and model:
		mid = model_id(provider_name, model)
		if any(m["id"] == mid for m in chat_models(cfg)):
			return PROVIDERS[provider_name], model
	return provider(cfg), cfg.model


def parse_choice(cfg, choice: str | None) -> tuple[str | None, str | None]:
	"""A model id from the chat page, checked against the list. None means the default."""
	if not choice:
		return None, None
	for m in chat_models(cfg):
		if m["id"] == choice:
			return (None, None) if m["default"] else (m["provider"], m["model"])
	frappe.throw(frappe._("That model isn't available. Reload the page to see the current list."))
