import frappe
from frappe.model import table_fields

from ..policy import UNWRITABLE_FIELDTYPES, is_secret_field

STANDARD_FIELDS = {"name", "creation", "modified", "owner", "docstatus"}
CHILD_STANDARD_FIELDS = {"parent", "parenttype", "parentfield", "idx"}
PROTECTED_ON_WRITE = (
	STANDARD_FIELDS | CHILD_STANDARD_FIELDS | {"doctype", "modified_by", "amended_from", "workflow_state"}
)
OPERATORS = {"=", "!=", ">", "<", ">=", "<=", "like", "not like", "in", "not in", "between", "is"}
NUMERIC = {"Int", "Long Int", "Float", "Currency", "Percent", "Duration", "Rating"}


def _permitted(meta, permission_type: str | None, parent: str | None) -> set[str]:
	"""get_permitted_fieldnames lists database columns only, so add permitted child-table fields."""
	permitted = set(meta.get_permitted_fieldnames(parenttype=parent, permission_type=permission_type))
	if meta.istable:
		return permitted
	levels = meta.get_permlevel_access(permission_type=permission_type or "read", parenttype=parent)
	return permitted | {
		df.fieldname for df in meta.fields if df.fieldtype in table_fields and (df.permlevel or 0) in levels
	}


def readable_fields(doctype: str, parent: str | None = None) -> set[str]:
	"""Fields the session user can read, filter, sort and aggregate on."""
	meta = frappe.get_meta(doctype)
	permitted = _permitted(meta, None, parent)
	hidden = {df.fieldname for df in meta.fields if df.fieldtype == "Password" or is_secret_field(df.fieldname)}
	# Field masking arrived in v16. It hides the value, so treat a masked field as unavailable.
	get_masked = getattr(meta, "get_masked_fields", None)
	if get_masked:
		hidden |= {df.fieldname for df in get_masked(parent)}
	base = STANDARD_FIELDS | (CHILD_STANDARD_FIELDS if meta.istable else set())
	return (permitted - hidden) | base


def require_readable(doctype: str, names: set[str], parent: str | None = None) -> None:
	"""For query arguments. Table fields aren't columns, so they can't be selected or filtered."""
	meta = frappe.get_meta(doctype)
	names = set(names)
	tables = {n for n in names if isinstance(n, str) and meta.get_field(n) and meta.get_field(n).fieldtype in table_fields}
	if tables:
		raise frappe.ValidationError(f"Child table field(s) can't be queried here: {', '.join(sorted(tables))}. Query the child DocType.")
	denied = {n for n in names if not isinstance(n, str)} | (names - readable_fields(doctype, parent))
	if denied:
		# Same wording whether the field is hidden or does not exist.
		raise frappe.ValidationError(
			f"Unknown or unavailable field(s): {', '.join(sorted(map(str, denied)))}. Use describe_doctype."
		)


def clean_filters(doctype: str, filters: list | None, parent: str | None = None) -> list:
	filters = filters or []
	for _field, operator, _value in filters:
		if str(operator).lower() not in OPERATORS:
			raise frappe.ValidationError(f"Operator not allowed: {operator}")
	require_readable(doctype, {f[0] for f in filters}, parent)
	return [list(f) for f in filters]


def _check_writable(meta, key: str, allowed: set[str], label: str) -> None:
	df = meta.get_field(key)
	if (
		key in PROTECTED_ON_WRITE
		or key not in allowed
		or not df
		or df.read_only
		or df.get("is_virtual")
		or df.fieldtype in UNWRITABLE_FIELDTYPES
		or is_secret_field(key)
	):
		raise frappe.ValidationError(f"Field cannot be set: {label}{key}")


def clean_write_values(doctype: str, values: dict) -> dict:
	"""Refuse anything the user may not write. Child rows are checked the same way."""
	meta = frappe.get_meta(doctype)
	allowed = _permitted(meta, "write", None)
	clean = {}
	for key, value in values.items():
		_check_writable(meta, key, allowed, "")
		if meta.get_field(key).fieldtype in table_fields:
			if not isinstance(value, list):
				raise frappe.ValidationError(f"{key} must be a list of rows.")
			clean[key] = [clean_child_row(meta.get_field(key).options, doctype, row) for row in value]
		else:
			if isinstance(value, (dict, list)):
				raise frappe.ValidationError(f"{key} must be a single value.")
			clean[key] = value
	return clean


def clean_child_row(child_doctype: str, parent: str, row: dict) -> dict:
	if not isinstance(row, dict):
		raise frappe.ValidationError(f"Each {child_doctype} row must be an object.")
	meta = frappe.get_meta(child_doctype)
	allowed = _permitted(meta, "write", parent)
	for key, value in row.items():
		_check_writable(meta, key, allowed, f"{child_doctype}.")
		if isinstance(value, (dict, list)):
			raise frappe.ValidationError(f"{child_doctype}.{key} must be a single value.")
	return dict(row)
