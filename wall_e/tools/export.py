"""Export data to a file the user downloads.

The data comes through the same permission-checked paths as the read tools: a DocType query, a
report, one record, or content the model already gathered in this conversation. The file is
private and owned by the session user, so only they (and System Managers) can download it.
"""
import csv
import datetime
import decimal
import io
import json
import re
from xml.sax.saxutils import escape as xml_escape

import frappe
from frappe.model import table_fields
from frappe.utils import cstr, now_datetime

from ..policy import is_secret_field
from . import read
from ._fields import clean_filters, readable_fields, require_readable

FORMATS = ["csv", "tsv", "xlsx", "json", "jsonl", "xml", "yaml", "html", "md", "txt", "pdf", "doc", "sql"]
MAX_ROWS = 50000
MAX_FIELDS = 80
MAX_BYTES = 25 * 1024 * 1024
FILE_PREFIX = "wall-e-"
SLUG = re.compile(r"[^A-Za-z0-9_-]+")
WORD_NS = ' xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word"'
WORD_META = '<meta name="ProgId" content="Word.Document"><meta name="Generator" content="WALL-E">'

Sheet = dict  # {"name": str, "columns": [{"fieldname", "label"}], "rows": [dict]}


# ---------- Gathering ----------


def _labels(meta, fields: list[str]) -> list[dict]:
	return [{"fieldname": f, "label": "ID" if f == "name" else meta.get_label(f) if meta.get_field(f) else f} for f in fields]


def _default_fields(meta, parent: str | None) -> list[str]:
	allowed = readable_fields(meta.name, parent)
	fields = ["name"] + [
		df.fieldname
		for df in meta.fields
		if df.fieldname in allowed and df.fieldtype not in read.LAYOUT and df.fieldtype not in table_fields
	]
	return fields[:MAX_FIELDS]


def _from_query(spec: dict) -> list[Sheet]:
	meta, parent = read._resolve(spec["doctype"], spec.get("parent_doctype"))
	read._queryable(meta)
	doctype = meta.name
	fields = spec.get("fields") or _default_fields(meta, parent)
	require_readable(doctype, set(fields), parent)
	filters = clean_filters(doctype, spec.get("filters"), parent)
	order_by = read._order(spec.get("order_by"), doctype, parent)
	limit = min(spec.get("limit") or MAX_ROWS, MAX_ROWS)
	rows = frappe.get_list(
		doctype,
		fields=fields,
		filters=filters + read._parent_row_filter(doctype, parent),
		order_by=order_by,
		limit_page_length=limit,
		parent_doctype=parent,
	)
	return [{"name": doctype, "columns": _labels(meta, fields), "rows": [dict(r) for r in rows]}]


def _from_report(spec: dict) -> list[Sheet]:
	name = spec["report_name"]
	read._report_row(name)
	filters = spec.get("filters") or {}
	read._check_report_filters(filters)
	res = read.query_report.run(name, filters=filters, are_default_filters=False)
	if res.get("prepared_report"):
		raise frappe.ValidationError(
			f"{name} is a background report on this site. Ask the user to generate it at /app/query-report/{name} and export it there."
		)
	columns = [c for c in read._report_columns(res.get("columns")) if not c.get("hidden") and not is_secret_field(c["fieldname"])]
	rows = []
	for raw in (res.get("result") or [])[:MAX_ROWS]:
		if isinstance(raw, dict):
			rows.append({c["fieldname"]: raw.get(c["fieldname"]) for c in columns})
		elif isinstance(raw, (list, tuple)):
			rows.append({c["fieldname"]: raw[c["_i"]] if c["_i"] < len(raw) else None for c in columns})
	cols = [{"fieldname": c["fieldname"], "label": cstr(c.get("label") or c["fieldname"])} for c in columns]
	return [{"name": name, "columns": cols, "rows": rows}]


def _from_record(spec: dict) -> list[Sheet]:
	doc = read.get_record(None, {"doctype": spec["doctype"], "name": spec["name"]})
	meta = frappe.get_meta(spec["doctype"])
	main, sheets = [], []
	for key, value in doc.items():
		df = meta.get_field(key)
		if isinstance(value, list):
			if not value:
				continue
			child_meta = frappe.get_meta(df.options) if df else None
			keys = []
			for row in value:
				keys += [k for k in row if k not in keys and k not in ("parent", "parenttype", "parentfield", "name", "owner", "creation", "modified", "docstatus")]
			label = df.label if df and df.label else key
			cols = _labels(child_meta, keys) if child_meta else [{"fieldname": k, "label": k} for k in keys]
			sheets.append({"name": label, "columns": cols, "rows": value})
		else:
			main.append({"field": df.label if df and df.label else key, "value": value})
	head = {"name": f"{meta.name} {spec['name']}", "columns": [{"fieldname": "field", "label": "Field"}, {"fieldname": "value", "label": "Value"}], "rows": main}
	return [head, *sheets]


def _from_content(spec: dict) -> list[Sheet]:
	sheets = []
	for i, sheet in enumerate(spec.get("sheets") or []):
		rows = [r for r in sheet.get("rows") or [] if isinstance(r, dict)]
		names = sheet.get("columns") or []
		for row in rows:
			names += [k for k in row if k not in names]
		sheets.append({"name": cstr(sheet.get("name") or f"Sheet {i + 1}"), "columns": [{"fieldname": n, "label": n} for n in names], "rows": rows})
	return sheets


# ---------- Writing ----------


def _plain(value):
	if value is None:
		return ""
	if isinstance(value, decimal.Decimal):
		return float(value)
	if isinstance(value, (datetime.date, datetime.datetime, datetime.time, datetime.timedelta)):
		return str(value)
	if isinstance(value, (dict, list)):
		return json.dumps(value, ensure_ascii=False, default=str)
	return value


def _matrix(sheet: Sheet) -> tuple[list[str], list[list]]:
	head = [c["label"] for c in sheet["columns"]]
	body = [[_plain(r.get(c["fieldname"])) for c in sheet["columns"]] for r in sheet["rows"]]
	return head, body


def _records(sheet: Sheet) -> list[dict]:
	return [{c["label"]: _plain(r.get(c["fieldname"])) for c in sheet["columns"]} for r in sheet["rows"]]


def _delimited(sheets, text, delimiter):
	out = io.StringIO()
	writer = csv.writer(out, delimiter=delimiter)
	for n, sheet in enumerate(sheets):
		if len(sheets) > 1:
			if n:
				writer.writerow([])
			writer.writerow([sheet["name"]])
		head, body = _matrix(sheet)
		writer.writerow(head)
		writer.writerows(body)
	if text and not sheets:
		out.write(text)
	# The byte-order mark makes Excel read Arabic and other non-Latin text correctly.
	return "\ufeff" + out.getvalue()


def _xlsx(sheets, text, title):
	from openpyxl import Workbook
	from openpyxl.styles import Font

	book = Workbook()
	book.remove(book.active)
	used = set()
	for sheet in sheets or [{"name": title, "columns": [{"fieldname": "text", "label": title}], "rows": [{"text": line} for line in cstr(text).splitlines()]}]:
		name = re.sub(r"[\[\]:*?/\\]", " ", sheet["name"])[:28].strip() or "Sheet"
		base, k = name, 2
		while name.lower() in used:
			name, k = f"{base[:25]} {k}", k + 1
		used.add(name.lower())
		ws = book.create_sheet(name)
		head, body = _matrix(sheet)
		ws.append(head)
		for cell in ws[1]:
			cell.font = Font(bold=True)
		for row in body:
			ws.append([v if not isinstance(v, str) else re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", v) for v in row])
		ws.freeze_panes = "A2"
		for i, label in enumerate(head, 1):
			width = max([len(cstr(label))] + [len(cstr(r[i - 1])) for r in body[:200]])
			ws.column_dimensions[ws.cell(1, i).column_letter].width = min(max(width + 2, 8), 60)
	out = io.BytesIO()
	book.save(out)
	return out.getvalue()


def _html(sheets, text, title, for_print=False, word=False):
	e = frappe.utils.escape_html
	parts = [f"<h1>{e(title)}</h1>"]
	if text:
		# Escaped, never parsed as HTML or Markdown links: the file is served from this site.
		for block in re.split(r"\n\s*\n", cstr(text)):
			heading = re.match(r"^#{1,6}\s+(.*)$", block.strip())
			parts.append(f"<h2>{e(heading.group(1))}</h2>" if heading else f"<p>{e(block.strip()).replace(chr(10), '<br>')}</p>")
	for sheet in sheets:
		head, body = _matrix(sheet)
		if len(sheets) > 1 or not text:
			parts.append(f"<h2>{e(sheet['name'])}</h2>")
		rows = "".join("<tr>" + "".join(f"<td>{e(cstr(v))}</td>" for v in r) + "</tr>" for r in body)
		parts.append(f"<table><thead><tr>{''.join(f'<th>{e(h)}</th>' for h in head)}</tr></thead><tbody>{rows}</tbody></table>")
	style = (
		"body{font-family:'Noto Sans','Noto Naskh Arabic','DejaVu Sans',Arial,sans-serif;font-size:%s;margin:24px}"
		"table{border-collapse:collapse;width:100%%;margin-bottom:24px}th,td{border:1px solid #ccc;padding:4px 6px;vertical-align:top}"
		"th{background:#f2f2f2}thead{display:table-header-group}tr{page-break-inside:avoid}"
	) % ("9px" if for_print else "13px")
	stamp = e(now_datetime().strftime("%Y-%m-%d %H:%M"))
	return (
		f'<!doctype html><html dir="auto"{WORD_NS if word else ""}><head><meta charset="utf-8">{WORD_META if word else ""}<title>{e(title)}</title><style>{style}</style></head>'
		f'<body dir="auto">{"".join(parts)}<p style="color:#888">Exported by WALL-E, {stamp}</p></body></html>'
	)


def _md(sheets, text, title):
	cell = lambda v: cstr(v).replace("|", "\\|").replace("\n", " ")
	parts = [f"# {title}"]
	if text:
		parts.append(text)
	for sheet in sheets:
		head, body = _matrix(sheet)
		if len(sheets) > 1 or not text:
			parts.append(f"## {sheet['name']}")
		lines = ["| " + " | ".join(map(cell, head)) + " |", "|" + "---|" * len(head)]
		lines += ["| " + " | ".join(map(cell, r)) + " |" for r in body]
		parts.append("\n".join(lines))
	return "\n\n".join(parts) + "\n"


def _txt(sheets, text, title):
	parts = [title, "=" * len(title)]
	if text:
		parts.append(text)
	for sheet in sheets:
		head, body = _matrix(sheet)
		widths = [min(max([len(cstr(h))] + [len(cstr(r[i])) for r in body]), 40) for i, h in enumerate(head)]
		fmt = lambda row: "  ".join(cstr(v).replace("\n", " ")[:40].ljust(widths[i]) for i, v in enumerate(row)).rstrip()
		parts.append("\n".join([sheet["name"], fmt(head), fmt(["-" * w for w in widths]), *map(fmt, body)]))
	return "\n\n".join(parts) + "\n"


def _json(sheets, text, title, lines=False):
	if lines:
		return "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for s in sheets for r in _records(s))
	if len(sheets) == 1 and not text:
		data = _records(sheets[0])
	else:
		data = {"title": title, **({"text": text} if text else {}), "sheets": {s["name"]: _records(s) for s in sheets}}
	return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _yaml(sheets, text, title):
	import yaml

	data = json.loads(_json(sheets, text, title))
	return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def _xml(sheets, text, title):
	tag = lambda s: re.sub(r"^[^A-Za-z_]+", "_", re.sub(r"[^A-Za-z0-9_.-]", "_", cstr(s))) or "field"
	out = ['<?xml version="1.0" encoding="UTF-8"?>', f'<export title="{xml_escape(title, {chr(34): "&quot;"})}">']
	if text:
		out.append(f"  <text>{xml_escape(text)}</text>")
	for sheet in sheets:
		out.append(f'  <sheet name="{xml_escape(sheet["name"], {chr(34): "&quot;"})}">')
		for row in sheet["rows"]:
			cells = "".join(f"<{tag(c['fieldname'])}>{xml_escape(cstr(_plain(row.get(c['fieldname']))))}</{tag(c['fieldname'])}>" for c in sheet["columns"])
			out.append(f"    <row>{cells}</row>")
		out.append("  </sheet>")
	out.append("</export>")
	return "\n".join(out) + "\n"


def _sql(sheets, text, title):
	ident = lambda s: '"' + cstr(s).replace('"', '""') + '"'

	def lit(v):
		v = _plain(v)
		if v == "" or v is None:
			return "NULL"
		if isinstance(v, bool):
			return "1" if v else "0"
		if isinstance(v, (int, float)):
			return repr(v)
		return "'" + cstr(v).replace("'", "''") + "'"

	out = [f"-- {title}, exported by WALL-E"]
	for sheet in sheets:
		cols = ", ".join(ident(c["fieldname"]) for c in sheet["columns"])
		for row in sheet["rows"]:
			vals = ", ".join(lit(row.get(c["fieldname"])) for c in sheet["columns"])
			out.append(f"INSERT INTO {ident(sheet['name'])} ({cols}) VALUES ({vals});")
	return "\n".join(out) + "\n"


def _pdf(sheets, text, title):
	from frappe.utils.pdf import get_pdf

	wide = max((len(s["columns"]) for s in sheets), default=0) > 6
	return get_pdf(_html(sheets, text, title, for_print=True), {"orientation": "Landscape" if wide else "Portrait", "page-size": "A4"})


def render(fmt: str, sheets: list[Sheet], text: str, title: str) -> bytes:
	if fmt == "csv":
		body = _delimited(sheets, text, ",")
	elif fmt == "tsv":
		body = _delimited(sheets, text, "\t")
	elif fmt == "xlsx":
		return _xlsx(sheets, text, title)
	elif fmt == "pdf":
		return _pdf(sheets, text, title)
	elif fmt == "html":
		body = _html(sheets, text, title)
	elif fmt == "doc":
		# A .doc made of HTML opens in Word, LibreOffice and Google Docs, with tables kept.
		body = _html(sheets, text, title, word=True)
	elif fmt == "md":
		body = _md(sheets, text, title)
	elif fmt == "txt":
		body = _txt(sheets, text, title)
	elif fmt == "json":
		body = _json(sheets, text, title)
	elif fmt == "jsonl":
		body = _json(sheets, text, title, lines=True)
	elif fmt == "yaml":
		body = _yaml(sheets, text, title)
	elif fmt == "xml":
		body = _xml(sheets, text, title)
	elif fmt == "sql":
		body = _sql(sheets, text, title)
	else:
		raise frappe.ValidationError(f"Unsupported format: {fmt}. Use one of {', '.join(FORMATS)}.")
	return body.encode("utf-8")


# ---------- Tool ----------


def export_data(ctx, args: dict) -> dict:
	fmt = args["format"]
	sources = [k for k in ("query", "report", "record", "content") if args.get(k)]
	if len(sources) != 1:
		raise frappe.ValidationError("Pass exactly one of query, report, record or content.")
	source = sources[0]
	spec = args[source]
	sheets = {"query": _from_query, "report": _from_report, "record": _from_record, "content": _from_content}[source](spec)
	text = cstr(spec.get("text")) if source == "content" else ""
	if not sheets and not text:
		raise frappe.ValidationError("There is nothing to export.")
	# A report may write something internally. None of that is kept: only the file is saved.
	frappe.db.rollback()

	title = cstr(args.get("title") or (sheets[0]["name"] if sheets else "WALL-E export"))[:140]
	content = render(fmt, sheets, text, title)
	if len(content) > MAX_BYTES:
		raise frappe.ValidationError("The file would be larger than 25 MB. Narrow the filters or choose fewer fields.")

	slug = SLUG.sub("-", cstr(args.get("file_name") or title)).strip("-").lower()[:60] or "export"
	file_name = f"{FILE_PREFIX}{slug}-{now_datetime().strftime('%Y%m%d-%H%M%S')}.{fmt}"
	doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": file_name,
			"is_private": 1,
			"content": content,
			"attached_to_doctype": "WALL-E Conversation",
			"attached_to_name": ctx.conversation if ctx else None,
		}
	)
	doc.insert(ignore_permissions=True)
	frappe.db.commit()
	return {
		"file_name": doc.file_name,
		"url": doc.file_url,
		"format": fmt,
		"rows": sum(len(s["rows"]) for s in sheets),
		"sheets": [s["name"] for s in sheets],
		"bytes": len(content),
		"row_limit_reached": source in ("query", "report") and sum(len(s["rows"]) for s in sheets) >= min(spec.get("limit") or MAX_ROWS, MAX_ROWS),
	}
