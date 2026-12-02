import frappe

ROLE = "EVA User"


def require_login() -> None:
	if frappe.session.user == "Guest":
		raise frappe.PermissionError("Sign in to use EVA.")


def require_admin() -> None:
	frappe.only_for("System Manager")


def require_access() -> None:
	user = frappe.session.user
	# Administrator bypasses every permission check, so answers given as Administrator would
	# ignore the permission model EVA relies on. Guest has no identity to act under.
	if user in ("Guest", "Administrator"):
		raise frappe.PermissionError("Sign in with your own user account to use EVA.")
	if ROLE not in frappe.get_roles(user):
		raise frappe.PermissionError("You don't have access to EVA. Ask an admin for the EVA User role.")
	if not frappe.db.get_single_value("EVA Settings", "enabled"):
		raise frappe.ValidationError("EVA is switched off on this site.")


def require_owner(conversation: str) -> None:
	if frappe.db.get_value("EVA Conversation", conversation, "user") != frappe.session.user:
		# Same error whether or not the conversation exists.
		raise frappe.DoesNotExistError("Conversation not found.")


def has_app_access() -> bool:
	return frappe.session.user != "Guest" and (
		ROLE in frappe.get_roles() or "System Manager" in frappe.get_roles()
	)


def conversation_query(user: str | None = None) -> str:
	user = user or frappe.session.user
	return f"`tabEVA Conversation`.`user` = {frappe.db.escape(user)}"


def conversation_permission(doc, ptype=None, user=None) -> bool:
	return doc.user == (user or frappe.session.user)


def own_rows_query(doctype: str):
	def query(user: str | None = None) -> str:
		user = user or frappe.session.user
		if "System Manager" in frappe.get_roles(user):
			return ""
		return f"`tab{doctype}`.`user` = {frappe.db.escape(user)}"

	return query


memory_query = own_rows_query("EVA Memory")
watch_query = own_rows_query("EVA Watch")


def own_row_permission(doc, ptype=None, user=None) -> bool:
	user = user or frappe.session.user
	return doc.user == user or "System Manager" in frappe.get_roles(user)
