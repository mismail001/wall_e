"""Read tools. They use only permission-checked Frappe APIs for ERP data.

`catalog` queries read DocType and Report metadata, not business records, and each result
is filtered by what the session user may read.
"""
import re

import frappe
from frappe import _
from frappe.desk import query_report
from frappe.model import table_fields
from frappe.utils import cint, cstr, strip_html_tags

from ..policy import (
	NOT_FOUND,
	app_of_module,
	is_blocked,
	is_secret_field,
	module_blocked_for_report,
)
from ._fields import NUMERIC, clean_filters, readable_fields, require_readable

MAX_VALUE_CHARS = 2000
MAX_PARENTS_FOR_CHILD_QUERY = 5000
LAYOUT = {"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Image", "Fold", "Heading"}
HIDDEN_DOC_KEYS = {"_user_tags", "_comments", "_assign", "_liked_by", "_seen", "doctype"}
FILTER_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,60}$")
UNSAFE_FILTER_VALUE = re.compile(r"""['"`;\\]|--|/\*""")
ORDER_RE = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)(\s+(asc|desc))?$", re.IGNORECASE)
JS_FILTERS = re.compile(r"""\bfilters["']?\]?\s*[:=]\s*\[""")
JS_PROP = re.compile(r"""^["']?(\w+)["']?\s*:\s*(.*)$""", re.DOTALL)
JS_STRING = re.compile(r"""^(?:__\(\s*)?(["'`])((?:\\.|(?!\1).)*)\1(?:\s*\))?$""", re.DOTALL)


def _major_version() -> int:
	return cint(frappe.__version__.split(".")[0])


def _denied():
	raise frappe.PermissionError(NOT_FOUND)


def _all_doctypes() -> list[dict]:
	return frappe.get_all(
		"DocType",
		fields=["name", "module", "istable", "issingle", "is_submittable", "custom", "is_virtual"],
		limit_page_length=0,
		order_by="name asc",
	)


def _visible_doctypes() -> list[dict]:
	"""Non-child DocTypes the user can read, on any app, minus the blocked ones."""
	can_read = set(frappe.get_user().get_can_read())
	return [
		d
		for d in _all_doctypes()
		if not d.istable and d.name in can_read and not is_blocked(d.name, d.module)
	]


def _visible_reports() -> dict[str, dict]:
	allowed = frappe.get_user().get_all_reports() or {}
	can_read = set(frappe.get_user().get_can_read())
	# One query, because looking each DocType up in is_blocked costs a query per report.
	modules = dict(frappe.get_all("DocType", fields=["name", "module"], as_list=True, limit_page_length=0, order_by="name asc"))
	out = {}
	for key, row in allowed.items():
		name = cstr(key)
		ref = row.get("ref_doctype")
		if not name or row.get("report_type") not in REPORT_TYPES_RUNNABLE or ref not in can_read:
			continue
		if module_blocked_for_report(row.get("module")) or is_blocked(ref, modules.get(ref)):
			continue
		out[name] = row
	return out


REPORT_TYPES_RUNNABLE = {"Script Report", "Query Report", "Custom Report"}


def _terms(query: str | None) -> list[str]:
	return [t for t in re.split(r"\s+", cstr(query).strip().lower()) if t]


def _score(terms: list[str], *texts: str) -> int:
	if not terms:
		return 1
	blob = " ".join(cstr(t).lower() for t in texts)
	return sum(1 for term in terms if term in blob)


def list_modules(ctx, args: dict) -> dict:
	doctypes = _visible_doctypes()
	reports = _visible_reports()
	modules: dict[str, dict] = {}
	for d in doctypes:
		modules.setdefault(d.module, {"doctypes": 0, "reports": 0})["doctypes"] += 1
	for r in reports.values():
		if r.get("module"):
			modules.setdefault(r["module"], {"doctypes": 0, "reports": 0})["reports"] += 1
	apps: dict[str, list] = {}
	for module, counts in sorted(modules.items()):
		apps.setdefault(app_of_module(module) or "custom", []).append({"module": module, **counts})
	return {"apps": [{"app": a, "modules": m} for a, m in sorted(apps.items())]}


def find_doctypes(ctx, args: dict) -> dict:
	terms = _terms(args.get("query"))
	module = args.get("module")
	limit = args.get("limit") or 30
	hits = []
	for d in _visible_doctypes():
		if module and d.module != module:
			continue
		score = _score(terms, d.name, _(d.name), d.module)
		if score:
			hits.append((-score, d.name, d))
	hits.sort(key=lambda h: (h[0], h[1]))
	rows = [
		{
			"doctype": d.name,
			"label": _(d.name),
			"module": d.module,
			"submittable": bool(d.is_submittable),
			"single": bool(d.issingle),
		}
		for _s, _n, d in hits[:limit]
	]
	return {"doctypes": rows, "total_matches": len(hits)}


def find_reports(ctx, args: dict) -> dict:
	terms = _terms(args.get("query"))
	module = args.get("module")
	limit = args.get("limit") or 30
	hits = []
	for name, r in _visible_reports().items():
		if module and r.get("module") != module:
			continue
		score = _score(terms, name, _(name), r.get("module"), r.get("ref_doctype"))
		if score:
			hits.append((-score, name, r))
	hits.sort(key=lambda h: (h[0], h[1]))
	rows = [
		{"report": n, "label": _(n), "module": r.get("module"), "type": r.get("report_type"), "ref_doctype": r.get("ref_doctype")}
		for _s, n, r in hits[:limit]
	]
	return {"reports": rows, "total_matches": len(hits)}


def child_parents(child: str) -> list[str]:
	parents = frappe.get_all(
		"DocField", filters={"fieldtype": ["in", list(table_fields)], "options": child}, pluck="parent"
	)
	parents += frappe.get_all(
		"Custom Field", filters={"fieldtype": ["in", list(table_fields)], "options": child}, pluck="dt"
	)
	return sorted(set(parents))


def _resolve(doctype: str, parent: str | None = None) -> tuple:
	"""Return (meta, parent) after the block lists and DocType-level read checks."""
	if not frappe.db.exists("DocType", doctype) or is_blocked(doctype):
		_denied()
	meta = frappe.get_meta(doctype)
	if not meta.istable:
		if parent:
			raise frappe.ValidationError(f"{doctype} isn't a child table, so don't pass parent_doctype.")
		if not frappe.has_permission(doctype, "read"):
			_denied()
		return meta, None
	readable = [
		p for p in child_parents(doctype) if not is_blocked(p) and frappe.has_permission(p, "read")
	]
	if parent:
		if parent not in readable:
			_denied()
		return meta, parent
	if not readable:
		_denied()
	if len(readable) > 1:
		raise frappe.ValidationError(
			f"{doctype} is used by several DocTypes. Pass parent_doctype, one of: {', '.join(readable[:40])}"
		)
	return meta, readable[0]


def _describe_field(df) -> dict:
	row = {"fieldname": df.fieldname, "label": _(df.label) if df.label else df.fieldname, "type": df.fieldtype}
	if df.fieldtype in ("Link", "Select", "Dynamic Link") or df.fieldtype in table_fields:
		row["options"] = cstr(df.options)[:500]
	if df.reqd:
		row["required"] = True
	if df.read_only:
		row["read_only"] = True
	return row


def describe_doctype(ctx, args: dict) -> dict:
	meta, parent = _resolve(args["doctype"], args.get("parent_doctype"))
	allowed = readable_fields(meta.name, parent)
	fields = [_describe_field(df) for df in meta.fields if df.fieldname in allowed and df.fieldtype not in LAYOUT]
	out = {
		"doctype": meta.name,
		"module": meta.module,
		"app": app_of_module(meta.module),
		"submittable": bool(meta.is_submittable),
		"single": bool(meta.issingle),
		"child_table": bool(meta.istable),
		"title_field": meta.title_field,
		"fields": fields,
	}
	if meta.istable:
		out["parent_doctypes"] = [p for p in child_parents(meta.name) if not is_blocked(p)][:40]
	return out


def _parent_row_filter(doctype: str, parent: str | None) -> list:
	"""Keep child-table results inside the parent rows this user may see.

	Frappe checks DocType-level access to the parent, but older v15 releases don't apply the
	parent's row-level rules (User Permissions, owner-only, permission query) to child rows.
	Applying them here gives the same result on every supported version.
	"""
	if not parent:
		return []
	out = [["parenttype", "=", parent]]
	from frappe.model.db_query import DatabaseQuery

	if not DatabaseQuery(parent).build_match_conditions():
		return out
	names = frappe.get_list(
		parent, fields=["name"], limit_page_length=MAX_PARENTS_FOR_CHILD_QUERY + 1, order_by="creation desc"
	)
	if len(names) > MAX_PARENTS_FOR_CHILD_QUERY:
		raise frappe.ValidationError(
			f"This user has row-level limits on {parent} and it has too many rows to check for a child-table "
			f"query. Query {parent} directly, or use a report."
		)
	return out + [["parent", "in", [n.name for n in names] or [""]]]


def _trim(value):
	if isinstance(value, str) and len(value) > MAX_VALUE_CHARS:
		return value[:MAX_VALUE_CHARS] + " ...[cut]"
	return value


def _order(order_by: str | None, doctype: str, parent: str | None, extra: set[str] | None = None) -> str | None:
	if not order_by:
		return None
	match = ORDER_RE.match(order_by.strip())
	if not match:
		raise frappe.ValidationError("order_by must be a fieldname, optionally followed by asc or desc.")
	field = match.group(1)
	if field not in (extra or set()):
		require_readable(doctype, {field}, parent)
	return f"{field} {(match.group(3) or 'asc').lower()}"


def _queryable(meta) -> None:
	if meta.issingle:
		raise frappe.ValidationError(f"{meta.name} is a settings DocType with one record. Use get_record.")
	# Virtual DocTypes, and child tables of single or virtual parents, have no stored rows.
	if not frappe.db.table_exists(meta.name):
		raise frappe.ValidationError(f"{meta.name} has no stored records to query. Look for a report or a related DocType.")


def search_records(ctx, args: dict) -> dict:
	meta, parent = _resolve(args["doctype"], args.get("parent_doctype"))
	_queryable(meta)
	doctype = meta.name
	require_readable(doctype, set(args["fields"]), parent)
	filters = clean_filters(doctype, args.get("filters"), parent)
	order_by = _order(args.get("order_by"), doctype, parent)
	limit = args.get("limit") or 20
	rows = frappe.get_list(
		doctype,
		fields=args["fields"],
		filters=filters + _parent_row_filter(doctype, parent),
		order_by=order_by,
		limit_start=args.get("start") or 0,
		limit_page_length=limit + 1,
		parent_doctype=parent,
	)
	more = len(rows) > limit
	rows = rows[:limit]
	return {"rows": [{k: _trim(v) for k, v in r.items()} for r in rows], "has_more": more}


def _metric(fn: str, field: str, alias: str):
	# v16 only accepts the dict form, and v15 only the string form. Each part is already checked:
	# fn by the schema's enum, field by require_readable, alias by the schema's pattern.
	if _major_version() >= 16:
		return {fn: field, "as": alias}
	return f"{fn}({field}) as {alias}"


def aggregate_records(ctx, args: dict) -> dict:
	meta, parent = _resolve(args["doctype"], args.get("parent_doctype"))
	_queryable(meta)
	doctype = meta.name
	group_by = args.get("group_by") or []
	metrics = args["metrics"]
	require_readable(doctype, set(group_by) | {m["field"] for m in metrics}, parent)
	for metric in metrics:
		if metric["fn"] in ("SUM", "AVG"):
			df = meta.get_field(metric["field"])
			if not df or df.fieldtype not in NUMERIC:
				raise frappe.ValidationError(f"{metric['fn']} needs a numeric field: {metric['field']}")
	filters = clean_filters(doctype, args.get("filters"), parent)
	aliases = {m["as"] for m in metrics}
	order_by = _order(args.get("order_by"), doctype, parent, extra=aliases)
	fields = list(group_by) + [_metric(m["fn"], m["field"], m["as"]) for m in metrics]
	kwargs = {"group_by": ", ".join(group_by)} if group_by else {}
	if order_by and group_by:
		kwargs["order_by"] = order_by
	elif not group_by:
		kwargs["order_by"] = ""
	limit = args.get("limit") or 100
	rows = frappe.get_list(
		doctype,
		fields=fields,
		filters=filters + _parent_row_filter(doctype, parent),
		limit_page_length=limit + 1,
		parent_doctype=parent,
		**kwargs,
	)
	more = len(rows) > limit
	return {"rows": [dict(r) for r in rows[:limit]], "has_more": more}


def _clean_doc(doc, parent: str | None = None) -> dict:
	meta = frappe.get_meta(doc.doctype)
	allowed = readable_fields(doc.doctype, parent)
	out = {}
	for key, value in doc.as_dict(no_nulls=True, no_default_fields=False).items():
		if key in HIDDEN_DOC_KEYS or key.startswith("__"):
			continue
		df = meta.get_field(key)
		if df and df.fieldtype in table_fields:
			if df.fieldname in allowed:
				out[key] = [_clean_doc(row, doc.doctype) for row in doc.get(key) or []]
			continue
		if key in allowed:
			out[key] = _trim(value)
	return out


def get_record(ctx, args: dict) -> dict:
	doctype, name = args["doctype"], args["name"]
	meta, parent = _resolve(doctype, args.get("parent_doctype"))
	if meta.istable:
		raise frappe.ValidationError(f"{doctype} is a child table. Read its parent record instead.")
	doc = frappe.get_doc(doctype, doctype if meta.issingle else name)
	doc.check_permission("read")
	return _clean_doc(doc)


def _filters_from_script(script: str | None) -> str:
	"""Report filters are declared in JavaScript. Return that part as text for the model to read."""
	script = cstr(script)
	start = script.find("filters")
	if start < 0:
		return ""
	open_at = script.find("[", start)
	if open_at < 0:
		return ""
	depth, i, quote = 0, open_at, None
	while i < len(script):
		ch = script[i]
		if quote:
			if ch == "\\":
				i += 1
			elif ch == quote:
				quote = None
		elif ch in "\"'`":
			quote = ch
		elif ch == "[":
			depth += 1
		elif ch == "]":
			depth -= 1
			if depth == 0:
				return script[open_at : i + 1][:6000]
		i += 1
	return script[open_at : open_at + 6000]


def _js_without_comments(script: str) -> str:
	out, i, quote = [], 0, None
	while i < len(script):
		ch = script[i]
		if quote:
			out.append(ch)
			if ch == "\\":
				i += 1
				out.append(script[i : i + 1])
			elif ch == quote:
				quote = None
		elif script.startswith("//", i):
			end = script.find("\n", i)
			i = end if end >= 0 else len(script)
			continue
		elif script.startswith("/*", i):
			end = script.find("*/", i + 2)
			i = end + 2 if end >= 0 else len(script)
			continue
		else:
			if ch in "\"'`":
				quote = ch
			out.append(ch)
		i += 1
	return "".join(out)


def _js_items(text: str, start: int) -> list[str] | None:
	"""Split the [...] or {...} that opens at start into its top-level items.
	Returns None if the brackets don't balance. The text must have no comments."""
	items, current, depth, i, quote = [], [], 0, start, None
	while i < len(text):
		ch = text[i]
		if quote:
			current.append(ch)
			if ch == "\\":
				i += 1
				current.append(text[i : i + 1])
			elif ch == quote:
				quote = None
		elif ch in "\"'`":
			quote = ch
			current.append(ch)
		elif ch in "[{(":
			depth += 1
			if depth > 1:
				current.append(ch)
		elif ch in "]})":
			depth -= 1
			if depth == 0:
				last = "".join(current).strip()
				return items + [last] if last else items
			current.append(ch)
		elif ch == "," and depth == 1:
			items.append("".join(current).strip())
			current = []
		else:
			current.append(ch)
		i += 1
	return None


def _js_props(text: str) -> dict[str, str]:
	"""The key: value pairs of an object's source. Methods and spreads have no key here, so they're skipped."""
	props = {}
	for item in _js_items(text, 0) or []:
		match = JS_PROP.match(item)
		if match:
			props[match.group(1)] = match.group(2).strip()
	return props


def _js_text(value: str | None) -> str | None:
	"""The value of a plain string, optionally inside __(). None for anything that has to be computed."""
	match = JS_STRING.match(cstr(value).strip())
	if not match or (match.group(1) == "`" and "${" in match.group(2)):
		return None
	return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), match.group(2), flags=re.DOTALL)


def _js_options(value: str | None) -> str | None:
	"""A filter's options as Frappe's newline-separated text, or None if they have to be computed."""
	value = cstr(value).strip()
	if not value.startswith("["):
		return _js_text(value)
	options = []
	for item in _js_items(value, 0) or []:
		text = _js_text(_js_props(item).get("value") if item.startswith("{") else item)
		if text is None:
			return None
		options.append(text)
	return "\n".join(options)


def _filters_in_script(script: str | None) -> list[dict] | None:
	"""The filters a report's JavaScript declares. None if they can't all be read from the source,
	for example when they're built by shared code, because a partial list would look complete."""
	script = _js_without_comments(cstr(script))
	match = JS_FILTERS.search(script)
	items = _js_items(script, match.end() - 1) if match else None
	if items is None:
		return None
	out = []
	for item in items:
		props = _js_props(item) if item.startswith("{") else {}
		fieldname = _js_text(props.get("fieldname"))
		fieldtype = _js_text(props.get("fieldtype"))
		if fieldtype == "Break":
			continue  # A divider on the report page, not a filter.
		if not fieldname:
			return None
		out.append(
			{
				"fieldname": fieldname,
				"fieldtype": fieldtype or "Data",
				"options": _js_options(props.get("options")),
				"required": props.get("reqd") in ("1", "true"),
				"hidden": props.get("hidden") in ("1", "true"),
			}
		)
	return out


def report_filter_definitions(name: str) -> list[dict]:
	"""The filters of a report, from its script and its Report Filter table. The session user must be
	allowed to open the report. Empty if the script's filters can't be read."""
	info = query_report.get_script(name)
	found = _filters_in_script(info.get("script")) or []
	seen = {f["fieldname"] for f in found}
	for row in info.get("filters") or []:
		if row.fieldname not in seen:
			found.append(
				{"fieldname": row.fieldname, "fieldtype": row.fieldtype, "options": row.options, "required": bool(row.mandatory), "hidden": False}
			)
	return [f for f in found if not f["hidden"] and FILTER_NAME.match(f["fieldname"]) and not is_secret_field(f["fieldname"])]


def _report_row(name: str) -> dict:
	row = _visible_reports().get(name)
	if not row:
		_denied()
	return row


def describe_report(ctx, args: dict) -> dict:
	name = args["report_name"]
	row = _report_row(name)
	info = query_report.get_script(name)
	doc = frappe.get_doc("Report", name)
	return {
		"report": name,
		"module": row.get("module"),
		"type": row.get("report_type"),
		"ref_doctype": row.get("ref_doctype"),
		"prepared_report": bool(doc.prepared_report),
		"filters_source": _filters_from_script(info.get("script")),
		"filters_table": [
			{"fieldname": f.fieldname, "label": f.label, "type": f.fieldtype, "options": f.options, "required": bool(f.mandatory)}
			for f in doc.get("filters") or []
		],
		"note": "filters_source is the report's own filter definition: use it for fieldnames and which are required.",
	}


def _report_columns(columns: list) -> list[dict]:
	out = []
	for i, col in enumerate(columns or []):
		if isinstance(col, str):
			# Older format: "Label:Type/Options:Width" or "Label:Type".
			parts = col.split(":")
			out.append({"fieldname": frappe.scrub(parts[0]), "label": parts[0], "type": parts[1] if len(parts) > 1 else "Data", "_i": i})
		else:
			out.append(
				{
					"fieldname": col.get("fieldname") or frappe.scrub(cstr(col.get("label"))),
					"label": col.get("label"),
					"type": col.get("fieldtype"),
					"hidden": col.get("hidden"),
					"_i": i,
				}
			)
	return out


def _check_report_filters(filters: dict) -> None:
	"""A custom report might build SQL from a filter value, and filters come from the model."""
	scalar = (str, int, float, bool, type(None))
	for key, value in filters.items():
		if not FILTER_NAME.match(key):
			raise frappe.ValidationError(f"Invalid filter name: {key[:60]}")
		items = value if isinstance(value, list) else [value]
		if not all(isinstance(v, scalar) for v in items) or len(items) > 100:
			raise frappe.ValidationError(f"Filter {key} must be a value or a short list of values.")
		for item in items:
			if isinstance(item, str) and (len(item) > 300 or UNSAFE_FILTER_VALUE.search(item)):
				raise frappe.ValidationError(f"Filter {key} contains characters that aren't allowed.")


def run_report(ctx, args: dict) -> dict:
	name = args["report_name"]
	_report_row(name)
	filters = args.get("filters") or {}
	_check_report_filters(filters)
	res = query_report.run(name, filters=filters, are_default_filters=False)
	if res.get("prepared_report"):
		return {
			"prepared_report": True,
			"message": f"{name} is a background report on this site. Ask the user to open /app/query-report/{name} and generate it there.",
		}
	columns = [c for c in _report_columns(res.get("columns")) if not c.get("hidden") and not is_secret_field(c["fieldname"])]
	max_rows = args.get("max_rows") or 100
	rows = []
	raw_rows = res.get("result") or []
	for raw in raw_rows[:max_rows]:
		if isinstance(raw, dict):
			rows.append({c["fieldname"]: _trim(raw.get(c["fieldname"])) for c in columns if raw.get(c["fieldname"]) is not None})
		elif isinstance(raw, (list, tuple)):
			rows.append({c["fieldname"]: _trim(raw[c["_i"]]) for c in columns if c["_i"] < len(raw) and raw[c["_i"]] is not None})
	out = {
		"columns": [{k: c.get(k) for k in ("fieldname", "label", "type")} for c in columns],
		"rows": rows,
		"total_rows": len(raw_rows),
		"has_more": len(raw_rows) > max_rows,
		"last_row_is_total": bool(res.get("add_total_row")),
	}
	if res.get("message"):
		out["message"] = strip_html_tags(cstr(res["message"]))[:1000]
	if res.get("report_summary"):
		out["summary"] = res["report_summary"]
	return out
