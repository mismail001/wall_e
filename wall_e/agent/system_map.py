"""A map of the site, so the model can skip looking up what exists before it answers.

It's a shortcut, not a permission: every tool still checks the user's access when it runs. It lists
only what this user can already discover with the tools, and it's frozen into the first message of a
chat, because the conversation sent to the API must not change afterwards.
"""
import re

import frappe
from frappe.desk import query_report
from frappe.model import table_fields

from ..tools._fields import readable_fields
from ..tools.read import LAYOUT, REPORT_TYPES_RUNNABLE, _filters_from_script, _visible_doctypes, _visible_reports

CACHE_SECONDS = 600
WITH_DATA_SECONDS = 1800
WITH_DATA_KEY = "wall_e:map:with_data"
MAX_CHARS = 40000
MAX_FIELDS = 18
REPORT_FILTERS_KEY = "wall_e:map:report_filters"
MAX_REPORT_FILTERS = 16
MAX_REPORT_CHARS = 12000
USEFUL_TYPES = {"Link", "Select", "Date", "Datetime", "Currency", "Check"}
SHORT_TYPES = {"Date": "date", "Datetime": "datetime", "Currency": "money", "Check": "0/1"}


def _clean(value) -> str:
	return str(value).replace("<", "&lt;").replace("|", "/").replace("\n", " ").strip()


def _has_rows(doctype: str) -> bool:
	"""Plain SQL, because frappe.get_all loads each DocType's meta, which takes seconds on a cold cache.
	The names come from the DocType table, and this reveals only whether a table has rows."""
	table = "tab" + doctype.replace("`", "")
	try:
		return bool(frappe.db.sql(f"select 1 from `{table}` limit 1"))
	except Exception:
		return False  # For example a DocType whose table doesn't exist yet.


def _doctypes_with_data() -> set[str]:
	"""Shared by all users, because it holds names only and each user's list is filtered below."""
	cached = frappe.cache.get_value(WITH_DATA_KEY, expires=True)
	return set(cached) if cached is not None else refresh_doctypes_with_data()


def refresh_doctypes_with_data() -> set[str]:
	"""Checks every table, so the scheduler runs it and people don't have to wait for it."""
	rows = frappe.get_all("DocType", filters={"istable": 0, "issingle": 0, "is_virtual": 0}, pluck="name", limit_page_length=0)
	names = [name for name in rows if _has_rows(name)]
	frappe.cache.set_value(WITH_DATA_KEY, names, expires_in_sec=WITH_DATA_SECONDS)
	return set(names)


def warm() -> None:
	"""Runs on the scheduler and after an upgrade. Loads everything a map needs that is the same for
	every user, so the first chat after a cache clear doesn't wait seconds for it."""
	with_data = refresh_doctypes_with_data()
	for name in with_data:
		try:
			frappe.get_meta(name)
		except Exception:
			pass  # The map skips what it can't describe, as it does without this.
	reports = frappe.get_all(
		"Report",
		filters={"report_type": ["in", sorted(REPORT_TYPES_RUNNABLE)], "disabled": 0, "ref_doctype": ["in", sorted(with_data)]},
		pluck="name",
		limit_page_length=0,
	)
	_report_filters(reports, fresh=True)


def _describe_field(df) -> str:
	name = _clean(df.fieldname)
	if df.fieldtype == "Link":
		return f"{name}>{_clean(df.options)}"
	if df.fieldtype in table_fields:
		return f"{name}[]>{_clean(df.options)}"
	if df.fieldtype == "Select":
		options = [_clean(o) for o in str(df.options or "").split("\n") if o.strip()]
		return f"{name}{{{','.join(options)}}}" if 0 < len(options) <= 10 else name
	short = SHORT_TYPES.get(df.fieldtype)
	return f"{name}:{short}" if short else name


def _fields_of(doctype: str) -> str:
	meta = frappe.get_meta(doctype)
	allowed = readable_fields(doctype)
	picked = []
	for df in meta.fields:
		if df.fieldname not in allowed or df.fieldtype in LAYOUT:
			continue
		if df.in_list_view or df.in_standard_filter or df.reqd or df.fieldtype in USEFUL_TYPES or df.fieldtype in table_fields:
			picked.append(_describe_field(df))
		if len(picked) >= MAX_FIELDS:
			break
	return ",".join(picked)


def _skip(source: str, i: int) -> int:
	"""If a string or comment starts at i, the index just after it, otherwise i."""
	if source.startswith("//", i):
		end = source.find("\n", i)
		return len(source) if end < 0 else end
	if source.startswith("/*", i):
		end = source.find("*/", i + 2)
		return len(source) if end < 0 else end + 2
	quote = source[i] if i < len(source) and source[i] in "\"'`" else None
	if not quote:
		return i
	i += 1
	while i < len(source) and source[i] != quote:
		i += 2 if source[i] == "\\" else 1
	return i + 1


def _balanced(source: str, open_at: int) -> str:
	"""From the bracket at open_at to the one that closes it, ignoring strings and comments."""
	depth, i = 0, open_at
	while i < len(source):
		after = _skip(source, i)
		if after != i:
			i = after
			continue
		if source[i] in "[{(":
			depth += 1
		elif source[i] in "]})":
			depth -= 1
			if depth == 0:
				return source[open_at : i + 1]
		i += 1
	return ""


def _filter_objects(block: str) -> list[tuple[str, str]]:
	"""Each object directly inside a JavaScript array or call, as (its own keys, its full text).
	Nested values are left out of the first, so a get_query's keys can't pass for the filter's own."""
	objects, depth, i, start, own = [], 0, 0, 0, []
	while i < len(block):
		after = _skip(block, i)
		if after != i:
			if depth == 2:
				own.append(block[i:after])
			i = after
			continue
		ch = block[i]
		if ch in "[{(":
			depth += 1
			if depth == 2 and ch == "{":
				start, own = i, []
		elif ch in "]})":
			if depth == 2 and ch == "}":
				objects.append(("".join(own), block[start : i + 1]))
			depth -= 1
		elif depth == 2:
			own.append(ch)
		i += 1
	return objects


_JS_KEY = re.compile(r"""\b(fieldname|fieldtype|options|reqd)["']?\s*:\s*(?:(["'`])((?:\\.|(?!\2).)*)\2|(true|false|\d+))""", re.S)
_JS_OPTIONS_ARRAY = re.compile(r"""\boptions["']?\s*:\s*\[""")
_JS_VALUE = re.compile(r"""\bvalue["']?\s*:\s*(["'`])((?:\\.|(?!\1).)*)\1""")
_JS_STRING = re.compile(r"""(["'`])((?:\\.|(?!\1).)*)\1""")
_PUSH = re.compile(r"""(?:\[\s*["']filters["']\s*\]|\.filters)\.push\s*\(""")
# Scripts that start from a definition shared by several reports: (app, file, where it starts).
SHARED_FILTERS = {
	"erpnext.financial_statements": ("erpnext", ("public", "js", "financial_statements.js"), "function get_filters"),
	"erpnext.purchase_trends_filters": ("erpnext", ("public", "js", "purchase_trends_filters.js"), "erpnext.purchase_trends_filters"),
	"erpnext.sales_trends_filters": ("erpnext", ("public", "js", "sales_trends_filters.js"), "erpnext.sales_trends_filters"),
}


def _filter_blocks(script: str) -> list[str]:
	blocks = []
	for marker, (app, path, start) in SHARED_FILTERS.items():
		if marker in script and app in frappe.get_installed_apps():
			try:
				with open(frappe.get_app_path(app, *path)) as f:
					shared = f.read()
			except OSError:
				continue
			at = shared.find(start)
			if at >= 0:
				blocks.append(_filters_from_script(shared[at:]))
	blocks.append(_filters_from_script(script))
	blocks.extend(_balanced(script, m.end() - 1) for m in _PUSH.finditer(script))
	return blocks


def _select_options(full: str) -> str:
	"""Choices given as an array, such as [{value: "Monthly", label: ...}] or ["A", "B"]."""
	m = _JS_OPTIONS_ARRAY.search(full)
	if not m:
		return ""
	array = _balanced(full, m.end() - 1)
	values = [v[1] for v in _JS_VALUE.findall(array)] or [v[1] for v in _JS_STRING.findall(array)]
	return "\n".join(values)


def _describe_filter(fieldname: str, fieldtype: str, options: str, required: bool) -> str:
	name = _clean(fieldname) + ("*" if required else "")
	options = str(options or "")
	# Lower-case options name another filter, as in party>party_type, rather than a DocType.
	target = options if options and not re.fullmatch(r"[a-z_]+", options) else ""
	if fieldtype == "Link" and target:
		return f"{name}>{_clean(target)}"
	if fieldtype == "MultiSelectList":
		return f"{name}>{_clean(target)}+" if target else f"{name}+"
	if fieldtype == "Select":
		choices = [_clean(o) for o in re.split(r"\\n|\n", options) if o.strip()]
		return f"{name}{{{','.join(choices)}}}" if 0 < len(choices) <= 10 else name
	short = SHORT_TYPES.get(fieldtype)
	return f"{name}:{short}" if short else name


def _filters_of_report(name: str, table_rows: list) -> str:
	"""Filters from the report's script, or from its filters table. "?" when they can't be read here,
	"" when it has none."""
	try:
		script = query_report.get_script(name).get("script") or ""
	except Exception:
		return "?"
	found = {}
	for block in _filter_blocks(script):
		for own, full in _filter_objects(block):
			keys = {}
			for m in _JS_KEY.finditer(own):
				keys.setdefault(m.group(1), m.group(3) if m.group(2) else m.group(4))
			if not keys.get("fieldname"):
				continue
			if keys.get("fieldtype") == "Select" and not keys.get("options"):
				keys["options"] = _select_options(full)
			# A later definition replaces an earlier one, as it does in the browser.
			found[keys["fieldname"]] = (keys["fieldname"], keys.get("fieldtype") or "", keys.get("options") or "", keys.get("reqd") in ("1", "true"))
	for r in table_rows:
		if r.fieldname and r.fieldname not in found:
			found[r.fieldname] = (r.fieldname, r.fieldtype, r.options, bool(r.mandatory))
	if not found:
		# Filters built some other way, such as copied from an object this can't read.
		return "?" if re.search(r"\bfilters\b|extend\(", script) else ""
	ordered = sorted(found.values(), key=lambda f: not f[3])  # Required first, so the limit can't cut them.
	return ",".join(_describe_filter(*f) for f in ordered[:MAX_REPORT_FILTERS])


def _report_filters(names: list[str], fresh: bool = False) -> dict[str, str]:
	"""Shared by all users: a report's filter definition is the same for everyone who can see it."""
	cached = frappe.cache.get_value(REPORT_FILTERS_KEY, expires=True) or {}
	missing = list(names) if fresh else [n for n in names if n not in cached]
	if missing:
		rows = frappe.get_all(
			"Report Filter",
			filters={"parent": ["in", missing], "parenttype": "Report"},
			fields=["parent", "fieldname", "fieldtype", "options", "mandatory"],
			order_by="idx asc",
		)
		for name in missing:
			cached[name] = _filters_of_report(name, [r for r in rows if r.parent == name])
		frappe.cache.set_value(REPORT_FILTERS_KEY, cached, expires_in_sec=WITH_DATA_SECONDS)
	return cached


def _build() -> str:
	with_data = _doctypes_with_data()
	visible = [d for d in _visible_doctypes() if d.name in with_data]
	# Custom apps first, so the size limit can't cut the business's own DocTypes.
	visible.sort(key=lambda d: (0 if d.custom else 1, d.module or "", d.name))
	lines = []
	used = 0
	left_out = 0
	for d in visible:
		line = f"{_clean(d.name)}|{_clean(d.module)}|{'submittable' if d.is_submittable else ''}|{_fields_of(d.name)}"
		if used + len(line) > MAX_CHARS:
			left_out += 1
			continue
		lines.append(line)
		used += len(line) + 1
	reports = {name: row for name, row in _visible_reports().items() if row.get("ref_doctype") in with_data}
	filters = _report_filters(sorted(reports))
	report_lines, report_used = [], 0
	for name in sorted(reports):
		line = f"{_clean(name)}|{_clean(reports[name].get('ref_doctype'))}|{filters.get(name, '?')}"
		if report_used + len(line) > MAX_REPORT_CHARS:
			line = f"{_clean(name)}|{_clean(reports[name].get('ref_doctype'))}|?"
		report_lines.append(line)
		report_used += len(line) + 1
	note = f"{left_out} more DocTypes with data didn't fit. " if left_out else ""
	return (
		"<system_map>\n"
		f"DocTypes with data ({note}Empty ones aren't listed). Format: name|module|submittable|fields. "
		"field>Target is a Link, field[]>Target a child table, field{a,b} a Select.\n"
		+ "\n".join(lines)
		+ "\nReports on DocTypes with data. Format: name|DocType|filters. field* is required, "
		"field>Target+ takes a list, ? means call describe_report first. An empty filters part means none.\n"
		+ "\n".join(report_lines)
		+ "\n</system_map>"
	)


def get_system_map() -> str:
	"""The map for the session user, or nothing if it can't be built. A chat works without it."""
	key = f"wall_e:map:user:{frappe.session.user}"
	# expires=True, or a miss would be remembered in memory for the rest of this request.
	cached = frappe.cache.get_value(key, expires=True)
	if cached is not None:
		return cached
	try:
		text = _build()
	except Exception:
		frappe.log_error(title="WALL-E: system map failed", message=frappe.get_traceback())
		return ""
	frappe.cache.set_value(key, text, expires_in_sec=CACHE_SECONDS)
	return text
