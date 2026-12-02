import frappe

from .access import ROLE
from .settings import DT, WRITE_OFF


def ensure_role() -> None:
	if not frappe.db.exists("Role", ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert(ignore_permissions=True)


def seed_settings() -> None:
	"""Fill in missing defaults. Never overwrites a value an admin has set."""
	defaults = {
		"provider": "Anthropic",
		"model": "claude-sonnet-5-5",
		"effort": "medium",
		"write_mode": WRITE_OFF,
		"max_iterations": 15,
		"max_tool_result_chars": 35000,
		"max_concurrent_turns": 4,
		"monthly_token_cap_per_user": 2000000,
		"action_expiry_hours": 24,
	}
	# A checkbox an admin turned off reads the same as one never set, so these are set only if
	# the site has never stored them, which is once, on the upgrade that added them.
	first_time = {"allow_messages": 1, "alerts_enabled": 1, "allow_web_search": 0, "max_watches_per_user": 5}
	doc = frappe.get_single(DT)
	changed = False
	for field, value in defaults.items():
		if not doc.get(field):
			doc.set(field, value)
			changed = True
	stored = set(frappe.db.sql("select field from `tabSingles` where doctype = %s", DT, pluck=True))
	for field, value in first_time.items():
		if field not in stored:
			doc.set(field, value)
			changed = True
	if changed:
		doc.flags.ignore_permissions = True
		doc.save()


def before_install() -> None:
	ensure_role()


def after_install() -> None:
	ensure_role()
	seed_settings()


def after_migrate() -> None:
	ensure_role()
	seed_settings()
	try:
		# A migrate clears the cache. Refill it in the background, so the first chat doesn't wait.
		frappe.enqueue("eva.agent.system_map.warm", queue="long", enqueue_after_commit=True, job_id="eva-map-warm", deduplicate=True)
	except Exception:
		pass  # No queue running yet. The scheduler fills it within 15 minutes, and a chat builds it if needed.
