"""What WALL-E may touch. Discovery is automatic, so a new app's DocTypes work with no setup.

Three layers apply to every call, in this order:
1. This policy: framework and security data is never available, whatever an admin configures.
2. The admin's block lists in WALL-E Settings.
3. Frappe's own permissions, enforced as the signed-in user.
"""
import re

import frappe
from frappe.utils import cstr

from . import settings as app_settings
from .settings import WRITE_ALL, WRITE_DRAFTS

NOT_FOUND = "Not found, or you don't have access."

# Users, roles, scripts, email, credentials, logs and WALL-E's own records.
HARD_BLOCKED_MODULES = {"Core", "Custom", "Email", "Integrations", "WALL-E"}

HARD_BLOCKED_DOCTYPES = {
	"Website Settings",
	"Portal Settings",
	"Personal Data Deletion Request",
	"Personal Data Download Request",
	"Workspace",
	"Workspace Sidebar",
	"Desktop Icon",
	"Notification Log",
	"Route History",
	"Dashboard Settings",
	"System Console",
}

# The framework app's DocTypes configure the system, so writes to them stay off, apart from these.
FRAMEWORK_WRITABLE = {"ToDo", "Event", "Note", "Contact", "Address"}

# Refused on any write: they hold code, markup or file references rather than business values.
UNWRITABLE_FIELDTYPES = {"Code", "HTML Editor", "Password", "Attach", "Attach Image", "Signature", "Button"}

# Custom apps sometimes keep credentials in plain Data fields, so names count as well as types.
SECRET_FIELD = re.compile(
	r"(^|_)(password|passwd|pwd|passphrase|secret|token|apikey|api_key|private_key|access_key|credential|credentials|otp)(_|$)",
	re.IGNORECASE,
)


def is_secret_field(fieldname: str | None) -> bool:
	return bool(SECRET_FIELD.search(cstr(fieldname)))


def admin_blocked() -> tuple[set[str], set[str]]:
	cfg = app_settings.get()
	return (
		{row.module for row in cfg.get("blocked_modules") or []},
		{row.document_type for row in cfg.get("blocked_doctypes") or []},
	)


def is_blocked(doctype: str, module: str | None = None) -> bool:
	if doctype in HARD_BLOCKED_DOCTYPES or doctype.startswith("WALL-E"):
		return True
	module = module or frappe.db.get_value("DocType", doctype, "module")
	if not module or module in HARD_BLOCKED_MODULES:
		return True
	blocked_modules, blocked_doctypes = admin_blocked()
	return module in blocked_modules or doctype in blocked_doctypes


def module_blocked_for_report(module: str | None) -> bool:
	if not module:
		return False
	return module in HARD_BLOCKED_MODULES or module in admin_blocked()[0]


def app_of_module(module: str | None) -> str:
	if not module:
		return ""
	return frappe.db.get_value("Module Def", module, "app_name") or ""


def write_refusal(doctype: str, is_update: bool = False) -> str | None:
	"""Reason this DocType can't be written, or None if a card may be prepared."""
	mode = app_settings.get().write_mode
	if mode not in (WRITE_DRAFTS, WRITE_ALL):
		return "Writing is switched off on this site. Tell the user an admin controls this in WALL-E Settings."
	if is_blocked(doctype):
		return NOT_FOUND
	meta = frappe.get_meta(doctype)
	if meta.issingle or meta.istable or meta.is_virtual:
		return f"{doctype} can't be written through WALL-E. Settings, child tables and virtual DocTypes are excluded."
	if meta.is_submittable:
		return None
	if mode == WRITE_DRAFTS:
		return f"{doctype} has no draft stage, and this site only allows drafts of submittable documents."
	if app_of_module(meta.module) == "frappe" and doctype not in FRAMEWORK_WRITABLE:
		return f"{doctype} is a system configuration DocType and can't be written through WALL-E."
	return None


def submit_doctypes() -> set[str]:
	cfg = app_settings.get()
	if not cfg.get("allow_submit"):
		return set()
	return {line.strip() for line in (cfg.get("submit_doctypes") or "").splitlines() if line.strip()}


def submit_refusal(doctype: str) -> str | None:
	"""Reason a draft of this DocType can't be submitted through WALL-E, or None."""
	refusal = write_refusal(doctype, is_update=True)
	if refusal:
		return refusal
	if not frappe.get_meta(doctype).is_submittable:
		return f"{doctype} has no submit step."
	allowed = submit_doctypes()
	if not allowed:
		return "Submitting is switched off on this site. Tell the user an admin controls this in WALL-E Settings, and where to submit it in the system."
	if doctype not in allowed:
		return f"WALL-E isn't allowed to submit {doctype} on this site. It can submit: {', '.join(sorted(allowed))}. Tell the user where to submit it in the system."
	return None


def validate_admin_lists(doc) -> None:
	"""Nothing to unlock: the hard lists always win. This just keeps the tables tidy."""
	for table, field in (("blocked_modules", "module"), ("blocked_doctypes", "document_type")):
		seen = set()
		for row in doc.get(table) or []:
			if row.get(field) in seen:
				frappe.throw(f"Duplicate entry in {table}: {row.get(field)}")
			seen.add(row.get(field))
