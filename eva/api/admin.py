import frappe
from frappe.utils import get_first_day, get_last_day, getdate, nowdate

from .. import settings as app_settings
from ..access import require_admin
from ..agent.providers import PROVIDERS, pick_default
from ..agent.worker import TURN


def _adapter(provider_name: str | None = None):
	cfg = app_settings.get()
	p = PROVIDERS.get(provider_name) if provider_name else app_settings.provider(cfg)
	if not p:
		frappe.throw(frappe._("Unknown provider."))
	if not app_settings.has_key(cfg, p):
		return cfg, None, {"ok": False, "error_code": "no_api_key", "provider": p.name}
	return cfg, app_settings.adapter(cfg, p, timeout=30.0, max_retries=0), None


def _failure(adapter, e: Exception) -> dict:
	code = adapter.error_code(e)
	if not code:
		frappe.log_error(title="EVA: model provider call failed", message=frappe.get_traceback())
	return {"ok": False, "error_code": code or "internal_error"}


@frappe.whitelist(methods=["POST"])
def test_connection() -> dict:
	require_admin()
	cfg, adapter, problem = _adapter()
	if problem:
		return problem
	if not cfg.model:
		return {"ok": False, "error_code": "no_model"}
	try:
		adapter.ping(cfg.model)
		return {"ok": True, "provider": app_settings.provider(cfg).name, "model": cfg.model}
	except Exception as e:
		return _failure(adapter, e)


@frappe.whitelist(methods=["POST"])
def list_models(provider: str | None = None) -> dict:
	"""The models a provider's saved key can use, straight from the provider. Default: the default provider."""
	require_admin()
	cfg, adapter, problem = _adapter(provider)
	if problem:
		return problem
	try:
		return {"ok": True, "provider": adapter.provider.name, "models": adapter.list_models()}
	except Exception as e:
		return _failure(adapter, e)


@frappe.whitelist(methods=["POST"])
def suggest_model(provider: str | None = None) -> dict:
	"""A good model to fill in for a provider, chosen from the models its saved key can use."""
	require_admin()
	cfg, adapter, problem = _adapter(provider)
	if problem:
		return problem
	try:
		chosen = pick_default(adapter.provider.name, adapter.list_models())
	except Exception as e:
		return _failure(adapter, e)
	if not chosen:
		return {"ok": False, "error_code": "no_models", "provider": adapter.provider.name}
	return {"ok": True, "provider": adapter.provider.name, "model": chosen["id"], "label": chosen["label"]}


@frappe.whitelist()
def get_usage(month: str | None = None) -> list:
	"""Tokens per user for a month, given as YYYY-MM. Defaults to the current month."""
	require_admin()
	day = getdate(f"{month}-01") if month else getdate(nowdate())
	rows = frappe.get_all(
		TURN,
		filters={"creation": ["between", [get_first_day(day), f"{get_last_day(day)} 23:59:59"]]},
		fields=["user", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"],
		limit_page_length=0,
	)
	totals: dict[str, dict] = {}
	for row in rows:
		t = totals.setdefault(row.user, {"user": row.user, "turns": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0})
		t["turns"] += 1
		t["input"] += row.input_tokens or 0
		t["output"] += row.output_tokens or 0
		t["cache_read"] += row.cache_read_tokens or 0
		t["cache_write"] += row.cache_write_tokens or 0
	return sorted(totals.values(), key=lambda t: -(t["input"] + t["output"]))
