import anthropic
import frappe
from frappe.utils import get_first_day, get_last_day, getdate, nowdate

from .. import settings as app_settings
from ..access import require_admin
from ..agent.worker import TURN


@frappe.whitelist(methods=["POST"])
def test_connection() -> dict:
	require_admin()
	cfg = app_settings.get()
	key = cfg.get_password("api_key", raise_exception=False)
	if not key:
		return {"ok": False, "error_code": "no_api_key"}
	try:
		client = anthropic.Anthropic(api_key=key, timeout=30.0, max_retries=0)
		client.messages.create(model=cfg.model, max_tokens=64, messages=[{"role": "user", "content": "Reply with OK."}])
		return {"ok": True}
	except anthropic.AuthenticationError:
		return {"ok": False, "error_code": "bad_api_key"}
	except anthropic.APIStatusError as e:
		if "credit balance" in str(e).lower():
			return {"ok": False, "error_code": "no_credit"}
		return {"ok": False, "error_code": f"api_{e.status_code}"}
	except anthropic.APIConnectionError:
		return {"ok": False, "error_code": "connection_error"}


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
