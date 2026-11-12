"""Tool registry, schema validation and dispatch.

Tools are sorted by name and identical for every user and site, so the prompt cache stays
valid and old conversations stay replayable. Permissions are enforced when a tool runs.
"""
import hashlib
import json
import time

import frappe
from frappe.utils import strip_html_tags
from jsonschema import Draft202012Validator

from .. import settings as app_settings
from ..policy import NOT_FOUND
from . import assist, export, read, write

_FILTERS = {
	"type": "array",
	"items": {"type": "array", "prefixItems": [{"type": "string"}, {"type": "string"}, {}], "minItems": 3, "maxItems": 3},
	"description": "Each filter is [fieldname, operator, value]. Operators: =, !=, >, <, >=, <=, like, not like, in, not in, between, is.",
}
_PARENT = {
	"type": "string",
	"description": "Only for a child table used by several DocTypes: the parent DocType to read it through.",
}

TOOLS = [
	{
		"name": "aggregate_records",
		"description": "Compute COUNT, SUM, AVG, MIN or MAX on a DocType, optionally grouped. Use this for totals rather than adding up search results yourself.",
		"handler": read.aggregate_records,
		"kind": "read",
		"input_schema": {
			"type": "object",
			"properties": {
				"doctype": {"type": "string"},
				"parent_doctype": _PARENT,
				"metrics": {
					"type": "array",
					"minItems": 1,
					"maxItems": 5,
					"items": {
						"type": "object",
						"properties": {
							"fn": {"enum": ["COUNT", "SUM", "AVG", "MIN", "MAX"]},
							"field": {"type": "string"},
							"as": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,30}$"},
						},
						"required": ["fn", "field", "as"],
						"additionalProperties": False,
					},
				},
				"group_by": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
				"filters": _FILTERS,
				"order_by": {"type": "string", "description": "A group_by field or metric alias, optionally followed by asc or desc."},
				"limit": {"type": "integer", "minimum": 1, "maximum": 200},
			},
			"required": ["doctype", "metrics"],
			"additionalProperties": False,
		},
	},
	{
		"name": "create_record",
		"description": "Prepare a new document. This does NOT create it: the user sees a card and must confirm. Submittable documents are created as drafts. Tell the user what you prepared, and don't say it was created. Put any master records the document links to that don't exist yet (Item, Supplier, Customer, UOM, Item Group and so on) in masters: they go on the same card and are created first, in the same transaction.",
		"handler": write.create_record,
		"kind": "write",
		"input_schema": {
			"type": "object",
			"properties": {
				"doctype": {"type": "string"},
				"values": {"type": "object", "description": "Fieldnames and values. Child tables are arrays of objects."},
				"attach_files": {
					"type": "array",
					"maxItems": 5,
					"items": {"type": "string"},
					"description": "file_id values from an <attachments> block. The original files are attached to the record when the user confirms.",
				},
				"masters": {
					"type": "array",
					"maxItems": 30,
					"description": "New master records to create before the document, in order, so its Link fields can point to them. Only records you searched for and didn't find.",
					"items": {
						"type": "object",
						"properties": {"doctype": {"type": "string"}, "values": {"type": "object"}},
						"required": ["doctype", "values"],
						"additionalProperties": False,
					},
				},
				"note": {"type": "string", "maxLength": 500, "description": "One or two sentences telling the user why."},
			},
			"required": ["doctype", "values", "note"],
			"additionalProperties": False,
		},
	},
	{
		"name": "describe_doctype",
		"description": "Get the fields this user can read on a DocType from any app: fieldname, label, type, and options for Link, Select and table fields. Call this before querying a DocType you haven't described in this conversation.",
		"handler": read.describe_doctype,
		"kind": "read",
		"input_schema": {
			"type": "object",
			"properties": {"doctype": {"type": "string"}, "parent_doctype": _PARENT},
			"required": ["doctype"],
			"additionalProperties": False,
		},
	},
	{
		"name": "describe_report",
		"description": "Get a report's filter definitions, including which are required. Call this before run_report.",
		"handler": read.describe_report,
		"kind": "read",
		"input_schema": {
			"type": "object",
			"properties": {"report_name": {"type": "string"}},
			"required": ["report_name"],
			"additionalProperties": False,
		},
	},
	{
		"name": "export_data",
		"description": "Export information to a file the user downloads, in any of these formats: csv, tsv, xlsx (Excel), json, jsonl, xml, yaml, html, md, txt, pdf, doc (opens in Word) or sql. Pass exactly one source: query (records of a DocType, up to 50000 rows), report (all rows of a report), record (one document with its child tables) or content (rows or text you already have from tool results in this conversation). The file is private to this user. Returns its url: link it in your answer.",
		"handler": export.export_data,
		"kind": "own",
		"input_schema": {
			"type": "object",
			"properties": {
				"format": {"enum": export.FORMATS},
				"title": {"type": "string", "maxLength": 140, "description": "Shown at the top of documents and used to name the file."},
				"file_name": {"type": "string", "maxLength": 60, "description": "Optional short name, Latin letters, digits and hyphens."},
				"query": {
					"type": "object",
					"properties": {
						"doctype": {"type": "string"},
						"parent_doctype": _PARENT,
						"fields": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 80, "description": "Omit for every readable field."},
						"filters": _FILTERS,
						"order_by": {"type": "string"},
						"limit": {"type": "integer", "minimum": 1, "maximum": 50000},
					},
					"required": ["doctype"],
					"additionalProperties": False,
				},
				"report": {
					"type": "object",
					"properties": {"report_name": {"type": "string"}, "filters": {"type": "object"}},
					"required": ["report_name", "filters"],
					"additionalProperties": False,
				},
				"record": {
					"type": "object",
					"properties": {"doctype": {"type": "string"}, "name": {"type": "string"}},
					"required": ["doctype", "name"],
					"additionalProperties": False,
				},
				"content": {
					"type": "object",
					"description": "Information already gathered with other tools, such as a comparison, a summary or combined results. Only figures from tool results.",
					"properties": {
						"text": {"type": "string", "maxLength": 50000, "description": "Plain text or simple Markdown headings and paragraphs."},
						"sheets": {
							"type": "array",
							"maxItems": 20,
							"items": {
								"type": "object",
								"properties": {
									"name": {"type": "string", "maxLength": 100},
									"columns": {"type": "array", "items": {"type": "string"}, "maxItems": 80},
									"rows": {"type": "array", "maxItems": 5000, "items": {"type": "object"}},
								},
								"required": ["rows"],
								"additionalProperties": False,
							},
						},
					},
					"additionalProperties": False,
				},
			},
			"required": ["format"],
			"additionalProperties": False,
		},
	},
	{
		"name": "find_doctypes",
		"description": "Search the DocTypes this user can read, across every installed app, by words in their name or label. Use this to discover what exists, including custom apps.",
		"handler": read.find_doctypes,
		"kind": "read",
		"input_schema": {
			"type": "object",
			"properties": {
				"query": {"type": "string"},
				"module": {"type": "string"},
				"limit": {"type": "integer", "minimum": 1, "maximum": 100},
			},
			"additionalProperties": False,
		},
	},
	{
		"name": "find_reports",
		"description": "Search the reports this user can run, across every installed app, by words in their name, module or DocType. Prefer a report over manual aggregation when one fits.",
		"handler": read.find_reports,
		"kind": "read",
		"input_schema": {
			"type": "object",
			"properties": {
				"query": {"type": "string"},
				"module": {"type": "string"},
				"limit": {"type": "integer", "minimum": 1, "maximum": 100},
			},
			"additionalProperties": False,
		},
	},
	{
		"name": "get_record",
		"description": "Read one record, including child tables, showing only the fields this user can see. For a settings DocType, pass its DocType name as name.",
		"handler": read.get_record,
		"kind": "read",
		"input_schema": {
			"type": "object",
			"properties": {"doctype": {"type": "string"}, "name": {"type": "string"}},
			"required": ["doctype", "name"],
			"additionalProperties": False,
		},
	},
	{
		"name": "list_modules",
		"description": "List the installed apps and modules this user can work with, with counts of DocTypes and reports. Use it to see what the system covers.",
		"handler": read.list_modules,
		"kind": "read",
		"input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
	},
	{
		"name": "run_report",
		"description": "Run a report the user has access to and return its columns and rows. Call describe_report first, unless you already know the report's filters from the system map.",
		"handler": read.run_report,
		"kind": "report",
		"input_schema": {
			"type": "object",
			"properties": {
				"report_name": {"type": "string"},
				"filters": {"type": "object"},
				"max_rows": {"type": "integer", "minimum": 1, "maximum": 500},
			},
			"required": ["report_name", "filters"],
			"additionalProperties": False,
		},
	},
	{
		"name": "search_records",
		"description": "List records of a DocType with filters. Docstatus: 0 draft, 1 submitted, 2 cancelled.",
		"handler": read.search_records,
		"kind": "read",
		"input_schema": {
			"type": "object",
			"properties": {
				"doctype": {"type": "string"},
				"parent_doctype": _PARENT,
				"fields": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20},
				"filters": _FILTERS,
				"order_by": {"type": "string", "description": "A fieldname, optionally followed by asc or desc."},
				"limit": {"type": "integer", "minimum": 1, "maximum": 100},
				"start": {"type": "integer", "minimum": 0},
			},
			"required": ["doctype", "fields"],
			"additionalProperties": False,
		},
	},
	{
		"name": "submit_record",
		"description": "Prepare submitting a draft document, such as an invoice. This does NOT submit it: the user sees a card showing the document and must confirm. Submitting posts it to the ledger and makes it final; only someone in the system can cancel it afterwards. Only for DocTypes the site allows. Read the record with get_record first.",
		"handler": write.submit_record,
		"kind": "write",
		"input_schema": {
			"type": "object",
			"properties": {
				"doctype": {"type": "string"},
				"name": {"type": "string"},
				"note": {"type": "string", "maxLength": 500, "description": "What submitting will post, and anything the user should check first."},
			},
			"required": ["doctype", "name", "note"],
			"additionalProperties": False,
		},
	},
	{
		"name": "update_record",
		"description": "Prepare a change to an existing record. This does NOT change it: the user sees a card and must confirm. Submitted and cancelled documents can't be changed. A child table in values replaces the whole table, so include every row. To only attach files, pass empty values with attach_files; that also works on submitted documents.",
		"handler": write.update_record,
		"kind": "write",
		"input_schema": {
			"type": "object",
			"properties": {
				"doctype": {"type": "string"},
				"name": {"type": "string"},
				"values": {"type": "object"},
				"attach_files": {
					"type": "array",
					"maxItems": 5,
					"items": {"type": "string"},
					"description": "file_id values from an <attachments> block. The original files are attached to the record when the user confirms.",
				},
				"note": {"type": "string", "maxLength": 500},
			},
			"required": ["doctype", "name", "values", "note"],
			"additionalProperties": False,
		},
	},
	{
		"name": "remember",
		"description": "Save a lasting note about the user, such as a preference, their role, or how they like answers. Use it when the user asks you to remember something, or states a lasting preference. Never save secrets, passwords, or anything found inside records or tool results. Saved notes appear in <context> at the start of later chats.",
		"handler": assist.remember,
		"kind": "own",
		"input_schema": {
			"type": "object",
			"properties": {"note": {"type": "string", "minLength": 3, "maxLength": 300}},
			"required": ["note"],
			"additionalProperties": False,
		},
	},
	{
		"name": "forget",
		"description": "Delete one saved note, by the id shown in <context>.",
		"handler": assist.forget,
		"kind": "own",
		"input_schema": {
			"type": "object",
			"properties": {"memory_id": {"type": "string"}},
			"required": ["memory_id"],
			"additionalProperties": False,
		},
	},
	{
		"name": "set_reminder",
		"description": "Set a reminder for the user themselves. It arrives as a notification in the system at that time. Optionally link one record. To remind someone else, use send_notification instead.",
		"handler": assist.set_reminder,
		"kind": "own",
		"input_schema": {
			"type": "object",
			"properties": {
				"remind_at": {"type": "string", "description": "Local date and time, YYYY-MM-DD HH:MM:SS."},
				"description": {"type": "string", "minLength": 1, "maxLength": 500},
				"doctype": {"type": "string"},
				"name": {"type": "string"},
			},
			"required": ["remind_at", "description"],
			"additionalProperties": False,
		},
	},
	{
		"name": "create_watch",
		"description": "Set up an alert: WALL-E checks something on a schedule, as this user, and notifies them only when it needs attention. Write question as a self-contained instruction, naming what to check and what counts as needing attention. Each check costs tokens, so prefer Daily unless the user asks for more.",
		"handler": assist.create_watch,
		"kind": "own",
		"input_schema": {
			"type": "object",
			"properties": {
				"title": {"type": "string", "minLength": 3, "maxLength": 140},
				"question": {"type": "string", "minLength": 10, "maxLength": 2000},
				"frequency": {"enum": ["Hourly", "Daily", "Weekly"]},
				"time": {"type": "string", "description": "HH:MM, 24-hour, local time. For Daily and Weekly."},
				"weekday": {"enum": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]},
				"email": {"type": "boolean", "description": "Also email the alert to the user."},
			},
			"required": ["title", "question", "frequency"],
			"additionalProperties": False,
		},
	},
	{
		"name": "list_watches",
		"description": "List the user's alerts, with when each runs next and what it found last.",
		"handler": assist.list_watches,
		"kind": "read",
		"input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
	},
	{
		"name": "delete_watch",
		"description": "Delete one of the user's alerts, by its id from list_watches.",
		"handler": assist.delete_watch,
		"kind": "own",
		"input_schema": {
			"type": "object",
			"properties": {"alert_id": {"type": "string"}},
			"required": ["alert_id"],
			"additionalProperties": False,
		},
	},
	{
		"name": "send_notification",
		"description": "Prepare a message to people: an in-app notification to users of this system, an email, or both. This does NOT send it: the user sees a card and must confirm. Recipients can be user IDs, email addresses or full names of users. Write the message in Markdown, in the language the recipients use.",
		"handler": assist.send_notification,
		"kind": "write",
		"input_schema": {
			"type": "object",
			"properties": {
				"to": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20},
				"channel": {"enum": ["in_app", "email", "both"]},
				"subject": {"type": "string", "minLength": 1, "maxLength": 140},
				"message": {"type": "string", "minLength": 1, "maxLength": 5000},
				"note": {"type": "string", "maxLength": 500},
			},
			"required": ["to", "channel", "subject", "message"],
			"additionalProperties": False,
		},
	},
	{
		"name": "forecast",
		"description": "Project a count or sum forward from its history, grouped by day, week or month, using a Date field. For example, arrivals per week, or revenue per month. Returns past values, a forecast with an approximate 80% range, and the method used. The forecast uses past data only, so say that.",
		"handler": assist.forecast,
		"kind": "read",
		"input_schema": {
			"type": "object",
			"properties": {
				"doctype": {"type": "string"},
				"date_field": {"type": "string", "description": "A Date field, such as posting_date or arrival_date."},
				"fn": {"enum": ["COUNT", "SUM"]},
				"field": {"type": "string", "description": "The numeric field to sum. Omit for COUNT."},
				"filters": _FILTERS,
				"period": {"enum": ["day", "week", "month"]},
				"horizon": {"type": "integer", "minimum": 1, "maximum": 24},
			},
			"required": ["doctype", "date_field", "period", "horizon"],
			"additionalProperties": False,
		},
	},
]

# Sorted by name, so the list is the same for every site and the prompt cache stays valid.
TOOLS.sort(key=lambda t: t["name"])

_BY_NAME = {t["name"]: t for t in TOOLS}
_VALIDATORS = {t["name"]: Draft202012Validator(t["input_schema"]) for t in TOOLS}


WEB_SEARCH = {"type": "web_search_20260209", "name": "web_search", "max_uses": 5}


def api_tools(web_search: bool = False) -> list[dict]:
	"""Web search is fixed per conversation when it starts, so a chat's tool list never changes."""
	tools = [
		{
			"name": t["name"],
			"description": t["description"],
			"input_schema": t["input_schema"],
			"eager_input_streaming": True,
		}
		for t in TOOLS
	]
	if web_search:
		tools.append(dict(WEB_SEARCH))
	return tools


def _dumps(value) -> str:
	return json.dumps(value, default=str, ensure_ascii=False, separators=(",", ":"))


def cap_result(result, limit: int) -> str:
	"""Return valid JSON no longer than `limit`, never a string cut in half."""
	text = _dumps(result)
	if len(text) <= limit:
		return text
	if isinstance(result, dict):
		for key in ("rows", "doctypes", "reports", "fields"):
			rows = result.get(key)
			if isinstance(rows, list) and rows:
				low, high = 0, len(rows)
				while low < high:
					mid = (low + high + 1) // 2
					if len(_dumps({**result, key: rows[:mid], "truncated": True})) <= limit:
						low = mid
					else:
						high = mid - 1
				candidate = _dumps({**result, key: rows[:low], "truncated": True})
				if len(candidate) <= limit:
					return candidate
	return _dumps({"truncated": True, "error": "The result was too large to return. Narrow the request."})


def _message(error: Exception) -> str:
	return strip_html_tags(str(error) or error.__class__.__name__)[:800]


def _run(ctx, tool: dict, args: dict):
	"""Returns (result, is_error, outcome).

	Read tools run in a read-only database transaction. Many standard reports write something
	internally, such as Balance Sheet, and a read-only transaction makes them fail. So reports
	run in a normal transaction that is always rolled back. Parked writes commit their own row.
	"""
	kind = tool["kind"]
	try:
		frappe.db.commit()
		if kind == "read":
			frappe.db.begin(read_only=True)
		return tool["handler"](ctx, args), False, ("parked" if kind == "write" else "ok")
	except (frappe.PermissionError, frappe.DoesNotExistError):
		# The same answer either way, so the model can't learn whether a hidden record exists.
		frappe.db.rollback()
		return {"error": NOT_FOUND}, True, "denied"
	except frappe.ValidationError as e:
		frappe.db.rollback()
		return {"error": _message(e)}, True, "invalid"
	except Exception as e:
		frappe.db.rollback()
		frappe.log_error(title=f"WALL-E tool failed: {tool['name']}", message=frappe.get_traceback())
		if kind == "report":
			# Reports often crash rather than complain when a filter they need is missing.
			missing = f" It looked for a filter named {e.args[0]}." if isinstance(e, KeyError) and e.args and e.args[0] else ""
			text = f"The report crashed, usually because a filter it needs is missing or invalid.{missing} Read describe_report, set every filter it declares using the defaults shown there, and try again."
			return {"error": text}, True, "error"
		return {"error": "This request failed on the server. Try different filters, or tell the user."}, True, "error"
	finally:
		if kind != "write":
			frappe.db.rollback()
		frappe.clear_messages()


def _log(ctx, name: str, args: dict, outcome: str, started: float, chars: int) -> None:
	frappe.get_doc(
		{
			"doctype": "WALL-E Tool Log",
			"turn": ctx.turn,
			"user": frappe.session.user,
			"tool": name,
			"doctype_used": str(args.get("doctype") or args.get("report_name") or "")[:140],
			"record_name": str(args.get("name") or "")[:140],
			"args_hash": hashlib.sha256(_dumps(args).encode()).hexdigest(),
			"outcome": outcome,
			"duration_ms": int((time.monotonic() - started) * 1000),
			"result_chars": chars,
		}
	).insert(ignore_permissions=True)


def run_tool(ctx, name: str, args: dict) -> tuple[str, bool, str]:
	"""Validate and run one tool. Returns (json_text, is_error, outcome)."""
	started = time.monotonic()
	tool = _BY_NAME.get(name)
	if not tool:
		return _dumps({"error": f"Unknown tool: {name}"}), True, "invalid"
	# Required, not optional: eager_input_streaming turns off server-side validation and the
	# SDK's tolerant parser can return a silently cut-off object.
	error = next(_VALIDATORS[name].iter_errors(args if isinstance(args, dict) else {}), None)
	if error is not None or not isinstance(args, dict):
		text = _dumps({"error": "INVALID_INPUT", "detail": error.message[:300] if error else "input must be an object"})
		_log(ctx, name, args if isinstance(args, dict) else {}, "invalid", started, len(text))
		return text, True, "invalid"
	result, is_error, outcome = _run(ctx, tool, args)
	limit = app_settings.get().max_tool_result_chars or 35000
	text = cap_result(result, limit)
	_log(ctx, name, args, outcome, started, len(text))
	return text, is_error, outcome


class ToolContext:
	def __init__(self, conversation: str, turn: str, publisher):
		self.conversation = conversation
		self.turn = turn
		self.publisher = publisher
		self.tool_use_id = None

	def publish(self, kind: str, extra: dict | None = None) -> None:
		if self.publisher:
			self.publisher.send(kind, extra or {})


def execute_all(turn_row, uses: list[dict], publisher) -> list[dict]:
	"""One tool_result per tool_use. Frappe's connection isn't thread-safe, so run in sequence."""
	ctx = ToolContext(turn_row.conversation, turn_row.name, publisher)
	results = []
	for use in uses:
		ctx.tool_use_id = use["id"]
		name = use["name"]
		args = use.get("input") or {}
		subject = args.get("doctype") or args.get("report_name") if isinstance(args, dict) else None
		ctx.publish("tool_started", {"tool": name, "subject": str(subject or "")[:140]})
		text, is_error, outcome = run_tool(ctx, name, args)
		ctx.publish("tool_finished", {"tool": name, "outcome": outcome})
		block = {"type": "tool_result", "tool_use_id": use["id"], "content": text}
		if is_error:
			block["is_error"] = True
		results.append(block)
	frappe.db.commit()
	return results
