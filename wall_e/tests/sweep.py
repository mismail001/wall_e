"""Calls every DocType and report on the site through the real tool layer. Throwaway sites only.
bench --site TEST_SITE execute wall_e.tests.sweep.run
"""
import json
from collections import Counter

import frappe
from frappe.utils import add_months, getdate, nowdate

from wall_e.policy import app_of_module, is_blocked
from wall_e.tools import ToolContext, run_tool
from wall_e.tools.read import child_parents

from . import fixtures as fx


def call(tool_name, /, **args):
	text, is_error, outcome = run_tool(ToolContext("sweep", "sweep", None), tool_name, args)
	return json.loads(text), outcome


def run(user=fx.ALLROLES):
	fx.setup("erpnext" in frappe.get_installed_apps())
	all_dt = frappe.get_all("DocType", fields=["name", "module", "istable", "issingle", "is_virtual"], limit_page_length=0)
	frappe.set_user(user)
	per_app = {}
	problems = []
	refusals = Counter()

	def note(app, key, outcome, what, res):
		bucket = per_app.setdefault(app or "?", Counter())
		bucket[f"{key}:{outcome}"] += 1
		if outcome == "error":
			problems.append(f"{key} {what}: {res.get('error')}")
		elif outcome == "invalid":
			refusals[str(res.get("error"))[:70]] += 1
			if "read only" in str(res.get("error")):
				problems.append(f"READONLY {key} {what}")

	for d in all_dt:
		frappe.set_user("Administrator")
		app = app_of_module(d.module)
		blocked = is_blocked(d.name, d.module)
		parents = child_parents(d.name) if d.istable else []
		frappe.set_user(user)
		if blocked:
			per_app.setdefault(app or "?", Counter())["blocked"] += 1
			res, outcome = call("describe_doctype", doctype=d.name)
			if outcome != "denied":
				problems.append(f"LEAK blocked doctype answered: {d.name} -> {outcome}")
			continue
		if d.istable:
			usable = [p for p in parents if not is_blocked(p)]
			if not usable:
				per_app.setdefault(app or "?", Counter())["child_no_parent"] += 1
				continue
			parent = usable[0]
			res, outcome = call("describe_doctype", doctype=d.name, parent_doctype=parent)
			note(app, "describe", outcome, d.name, res)
			res, outcome = call("search_records", doctype=d.name, parent_doctype=parent, fields=["name", "parent"], limit=1)
			note(app, "search", outcome, d.name, res)
			res, outcome = call("aggregate_records", doctype=d.name, parent_doctype=parent, metrics=[{"fn": "COUNT", "field": "name", "as": "c"}])
			note(app, "aggregate", outcome, d.name, res)
			continue
		res, outcome = call("describe_doctype", doctype=d.name)
		note(app, "describe", outcome, d.name, res)
		if d.issingle:
			res, outcome = call("get_record", doctype=d.name, name=d.name)
			note(app, "get_single", outcome, d.name, res)
			continue
		res, outcome = call("search_records", doctype=d.name, fields=["name"], limit=1)
		note(app, "search", outcome, d.name, res)
		if outcome == "ok" and res.get("rows"):
			res2, outcome2 = call("get_record", doctype=d.name, name=str(res["rows"][0]["name"]))
			note(app, "get_record", outcome2, d.name, res2)
		res, outcome = call("aggregate_records", doctype=d.name, metrics=[{"fn": "COUNT", "field": "name", "as": "c"}])
		note(app, "aggregate", outcome, d.name, res)

	frappe.set_user("Administrator")
	company = fx.CO_A if frappe.db.exists("DocType", "Company") else None
	frappe.set_user(user)
	today = getdate(nowdate())
	common = {"company": company, "from_date": str(add_months(today, -12)), "to_date": str(today), "report_date": str(today), "period_start_date": str(add_months(today, -12)), "period_end_date": str(today), "fiscal_year": str(today.year), "from_fiscal_year": str(today.year), "to_fiscal_year": str(today.year), "periodicity": "Monthly", "filter_based_on": "Date Range", "range": "Monthly", "ageing_based_on": "Due Date", "range1": 30, "range2": 60, "range3": 90, "range4": 120}
	listed, _ = call("find_reports", limit=100)
	total = listed["total_matches"]
	names = []
	from wall_e.tools.read import _visible_reports

	rep = _visible_reports()
	counts = {}
	for name, row in sorted(rep.items()):
		frappe.set_user("Administrator")
		app = app_of_module(row.get("module"))
		frappe.set_user(user)
		desc, outcome = call("describe_report", report_name=name)
		note(app, "describe_report", outcome, name, desc)
		res, outcome = call("run_report", report_name=name, filters=common, max_rows=5)
		key = "run_report"
		if outcome == "ok" and res.get("prepared_report"):
			outcome = "prepared"
		note(app, key, outcome, name, res)
		names.append(name)
	# Custom apps: drive a real create card through Confirm for every DocType. Most stop at their
	# own validation because the values are empty, which still exercises the whole path.
	frappe.set_user("Administrator")
	cfg = frappe.get_single("WALL-E Settings")
	cfg.write_mode = "All records"
	cfg.flags.ignore_permissions = True
	cfg.save()
	frappe.db.commit()
	frappe.clear_document_cache("WALL-E Settings", "WALL-E Settings")
	standard = {"frappe", "erpnext", "hrms", "payments", "wall_e", "india_compliance"}
	real_enqueue = frappe.enqueue
	frappe.enqueue = lambda *a, **k: None
	write_stats = Counter()
	from wall_e.api import actions, chat

	try:
		for d in all_dt:
			frappe.set_user("Administrator")
			app = app_of_module(d.module)
			if app in standard or d.istable or d.issingle or is_blocked(d.name, d.module):
				continue
			frappe.set_user(user)
			conv = chat.create_conversation()["name"]
			ctx = ToolContext(conv, "sweep", None)
			ctx.tool_use_id = "w"
			text, is_error, outcome = run_tool(ctx, "create_record", {"doctype": d.name, "values": {}, "note": "sweep"})
			if is_error:
				write_stats[f"{app}:refused"] += 1
				continue
			action = frappe.get_all("WALL-E Pending Action", filters={"conversation": conv}, pluck="name")[0]
			card = actions.get_card(action)
			res = actions.confirm(action, card["card_hash"])
			frappe.db.set_value("WALL-E Conversation", conv, "active_turn", None)
			frappe.db.commit()
			write_stats[f"{app}:{res['status']}"] += 1
	finally:
		frappe.enqueue = real_enqueue
	print("CUSTOM_APP_WRITES", dict(sorted(write_stats.items())))
	frappe.set_user("Administrator")
	totals = Counter()
	for c in per_app.values():
		totals.update(c)
	print("VERSION", frappe.__version__, "APPS", frappe.get_installed_apps())
	print("DOCTYPES_TOTAL", len(all_dt), "REPORTS_VISIBLE", len(names))
	for app, c in sorted(per_app.items()):
		print("APP", app, dict(sorted(c.items())))
	print("TOTALS", dict(sorted(totals.items())))
	for message, n in refusals.most_common(60):
		print("REFUSAL", n, message)
	print("PROBLEM_COUNT", len(problems))
	for p in problems[:80]:
		print("PROBLEM", p[:260])
