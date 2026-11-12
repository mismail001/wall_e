"""Run on a throwaway site only:
bench --site TEST_SITE execute wall_e.tests.test_wall_e.run
"""
import ast
import inspect
import json
import os
import pkgutil
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import frappe

import wall_e
from wall_e import api
from wall_e.agent.prompt import PROMPT_VERSION
from wall_e.agent.worker import repair_interrupted, run_turn_job
from wall_e.api import actions, chat
from wall_e.policy import is_secret_field
from wall_e.tools import TOOLS, api_tools, cap_result, run_tool, ToolContext
from wall_e.tools.write import canonical_hash

from . import fixtures as fx

ERPNEXT = "erpnext" in frappe.get_installed_apps() if frappe.db else False
SEEN, SCRIPT = [], []


def sse(*events):
	return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def model_reply(blocks, stop):
	usage = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2}
	ev = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}]
	for i, b in enumerate(blocks):
		if b["type"] == "text":
			ev += [{"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}}, {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": b["text"]}}]
		elif b["type"] == "thinking":
			ev += [{"type": "content_block_start", "index": i, "content_block": {"type": "thinking", "thinking": "", "signature": ""}}, {"type": "content_block_delta", "index": i, "delta": {"type": "signature_delta", "signature": b["signature"]}}]
		else:
			ev += [{"type": "content_block_start", "index": i, "content_block": {"type": "tool_use", "id": b["id"], "name": b["name"], "input": {}}}, {"type": "content_block_delta", "index": i, "delta": {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}}]
		ev.append({"type": "content_block_stop", "index": i})
	ev += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}, {"type": "message_stop"}]
	return sse(*ev)


class Mock(BaseHTTPRequestHandler):
	def log_message(self, *a):
		pass

	def do_POST(self):
		SEEN.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
		self.send_response(200)
		self.send_header("content-type", "text/event-stream")
		self.end_headers()
		self.wfile.write(SCRIPT.pop(0))


def as_user(user):
	frappe.set_user(user)
	frappe.local.message_log = []


def ctx():
	return ToolContext("no-conv", "no-turn", None)


def tool(tool_name, /, **args):
	text, is_error, outcome = run_tool(ctx(), tool_name, args)
	return json.loads(text), is_error, outcome


NOT_FOUND = "Not found, or you don't have access."


class Base(unittest.TestCase):
	def setUp(self):
		frappe.db.commit()
		frappe.cache.delete_keys("wall_e:rate:*")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()


class Discovery(Base):
	def test_tools_are_sorted_and_valid(self):
		names = [t["name"] for t in TOOLS]
		self.assertEqual(names, sorted(names))
		self.assertTrue(all(t["eager_input_streaming"] for t in api_tools()))

	def test_every_installed_app_is_discovered(self):
		as_user(fx.ALLROLES)
		res, err, _ = tool("list_modules")
		self.assertFalse(err)
		apps = {a["app"] for a in res["apps"]}
		for app in frappe.get_installed_apps():
			if app in ("wall_e", "payments", "frappe"):
				continue
			modules = frappe.get_all("Module Def", filters={"app_name": app}, pluck="name")
			has_doctypes = frappe.db.count("DocType", {"module": ["in", modules], "istable": 0})
			if has_doctypes:
				self.assertIn(app, apps, f"app {app} wasn't discovered")

	def test_blocked_modules_never_listed(self):
		as_user(fx.ALLROLES)
		res, _, _ = tool("find_doctypes", limit=100, query="user")
		names = {d["doctype"] for d in res["doctypes"]}
		self.assertFalse(names & {"User", "Role", "User Permission"})
		for module in ("Core", "Email", "Custom", "Integrations", "WALL-E"):
			res, _, _ = tool("find_doctypes", module=module, limit=100)
			self.assertEqual(res["doctypes"], [], module)

	def test_admin_block_applies_at_once(self):
		if not ERPNEXT:
			return
		cfg = frappe.get_single("WALL-E Settings")
		cfg.append("blocked_doctypes", {"document_type": "Quotation"})
		cfg.append("blocked_modules", {"module": "Stock"})
		cfg.flags.ignore_permissions = True
		cfg.save()
		frappe.db.commit()
		try:
			as_user(fx.ALLROLES)
			self.assertEqual(tool("describe_doctype", doctype="Quotation")[0]["error"], NOT_FOUND)
			self.assertEqual(tool("describe_doctype", doctype="Item Price")[0]["error"], NOT_FOUND)  # module
			self.assertEqual(tool("find_reports", module="Stock")[0]["reports"], [])
			self.assertEqual(tool("describe_doctype", doctype="Quotation Item", parent_doctype="Quotation")[0]["error"], NOT_FOUND)
		finally:
			frappe.set_user("Administrator")
			cfg = frappe.get_single("WALL-E Settings")
			cfg.blocked_doctypes = []
			cfg.blocked_modules = []
			cfg.flags.ignore_permissions = True
			cfg.save()
			frappe.db.commit()


class Permissions(Base):
	def test_hard_blocked_even_for_all_roles(self):
		as_user(fx.ALLROLES)
		for doctype in ("User", "Role", "Server Script", "Webhook", "Email Account", "System Settings", "WALL-E Settings", "WALL-E Message", "Custom Field", "Error Log", "Communication"):
			for call in (
				("describe_doctype", {"doctype": doctype}),
				("search_records", {"doctype": doctype, "fields": ["name"]}),
				("aggregate_records", {"doctype": doctype, "metrics": [{"fn": "COUNT", "field": "name", "as": "c"}]}),
				("get_record", {"doctype": doctype, "name": "Administrator"}),
				("create_record", {"doctype": doctype, "values": {}, "note": "x"}),
			):
				res, err, _ = tool(call[0], **call[1])
				self.assertTrue(err, f"{call}")
				self.assertEqual(res["error"], NOT_FOUND, f"{call}")

	def test_no_permission_looks_the_same_as_missing(self):
		as_user(fx.NONE)
		for doctype in ("Customer", "This Does Not Exist"):
			for call in (
				("describe_doctype", {"doctype": doctype}),
				("search_records", {"doctype": doctype, "fields": ["name"]}),
				("aggregate_records", {"doctype": doctype, "metrics": [{"fn": "COUNT", "field": "name", "as": "c"}]}),
				("get_record", {"doctype": doctype, "name": "x"}),
			):
				self.assertEqual(tool(call[0], **call[1])[0]["error"], NOT_FOUND, f"{call}")

	def test_user_permission_limits_search_and_totals(self):
		if not ERPNEXT:
			return
		as_user(fx.SALES)
		rows = tool("search_records", doctype="Quotation", fields=["name", "company"], limit=100)[0]["rows"]
		self.assertTrue(rows)
		self.assertEqual({r["company"] for r in rows}, {fx.CO_A})
		res = tool("aggregate_records", doctype="Quotation", metrics=[{"fn": "SUM", "field": "grand_total", "as": "t"}, {"fn": "COUNT", "field": "name", "as": "c"}], group_by=["company"], order_by="t desc")[0]
		self.assertEqual({r["company"] for r in res["rows"]}, {fx.CO_A})
		self.assertLess(res["rows"][0]["t"], 7000)

	def test_child_table_respects_parent_row_permissions(self):
		if not ERPNEXT:
			return
		as_user(fx.SALES)
		res = tool("search_records", doctype="Quotation Item", parent_doctype="Quotation", fields=["rate", "parent"], limit=100)[0]
		self.assertTrue(res["rows"])
		self.assertTrue(all(r["rate"] < 7000 for r in res["rows"]), res)
		res = tool("aggregate_records", doctype="Quotation Item", parent_doctype="Quotation", metrics=[{"fn": "MAX", "field": "rate", "as": "m"}])[0]
		self.assertLess(res["rows"][0]["m"], 7000, "max across companies leaked")

	def test_get_record_of_other_company_denied(self):
		if not ERPNEXT:
			return
		frappe.set_user("Administrator")
		other = frappe.get_all("Quotation", filters={"company": fx.CO_B}, pluck="name")[0]
		as_user(fx.SALES)
		self.assertEqual(tool("get_record", doctype="Quotation", name=other)[0]["error"], NOT_FOUND)

	def test_get_record_includes_permitted_child_tables(self):
		if not ERPNEXT:
			return
		as_user(fx.SALES)
		name = tool("search_records", doctype="Quotation", fields=["name"], limit=1)[0]["rows"][0]["name"]
		doc = tool("get_record", doctype="Quotation", name=name)[0]
		self.assertTrue(doc["items"], "child rows must be returned")
		self.assertEqual(doc["items"][0]["item_code"], fx.ITEM)
		fields = [f["fieldname"] for f in tool("describe_doctype", doctype="Quotation")[0]["fields"]]
		self.assertIn("items", fields)

	def test_child_of_unreadable_parent_denied(self):
		if not ERPNEXT:
			return
		as_user(fx.NONE)
		self.assertEqual(tool("search_records", doctype="Quotation Item", parent_doctype="Quotation", fields=["rate"])[0]["error"], NOT_FOUND)

	def test_field_checks(self):
		if not ERPNEXT:
			return
		as_user(fx.SALES)
		for args in (
			{"fields": ["`tabUser`.`password`"]},
			{"fields": ["*"]},
			{"fields": ["name", "sum(grand_total)"]},
			{"fields": ["name"], "filters": [["no_such_field", "=", "1"]]},
			{"fields": ["name"], "filters": [["company", "=sleep", "1"]]},
			{"fields": ["name"], "order_by": "(select 1)"},
			{"fields": ["name"], "order_by": "name; drop table x"},
		):
			res, err, _ = tool("search_records", doctype="Quotation", **args)
			self.assertTrue(err, args)

	def test_permlevel_field_hidden_everywhere(self):
		if not ERPNEXT:
			return
		frappe.set_user("Administrator")
		field = "wall_secret_level"
		if not frappe.db.exists("Custom Field", {"dt": "Customer", "fieldname": field}):
			frappe.get_doc({"doctype": "Custom Field", "dt": "Customer", "fieldname": field, "label": "Level", "fieldtype": "Data", "permlevel": 3, "insert_after": "customer_name"}).insert(ignore_permissions=True)
			frappe.db.commit()
			frappe.clear_cache(doctype="Customer")
		as_user(fx.SALES)
		self.assertNotIn(field, [f["fieldname"] for f in tool("describe_doctype", doctype="Customer")[0]["fields"]])
		self.assertTrue(tool("search_records", doctype="Customer", fields=[field])[1])
		self.assertTrue(tool("search_records", doctype="Customer", fields=["name"], filters=[[field, "=", "x"]])[1])
		self.assertTrue(tool("search_records", doctype="Customer", fields=["name"], order_by=f"{field} asc")[1])
		self.assertTrue(tool("aggregate_records", doctype="Customer", metrics=[{"fn": "MAX", "field": field, "as": "m"}])[1])
		self.assertNotIn(field, tool("get_record", doctype="Customer", name=fx.CUSTOMER)[0])

	def test_secret_named_fields_hidden_on_custom_doctypes(self):
		for name in ("api_key", "client_secret", "access_token", "smtp_password", "x_private_key"):
			self.assertTrue(is_secret_field(name), name)
		for name in ("customer_name", "tokenized", "secretary", "grand_total"):
			self.assertFalse(is_secret_field(name), name)
		if ERPNEXT:
			frappe.set_user("Administrator")
			if not frappe.db.exists("Custom Field", {"dt": "Customer", "fieldname": "vendor_api_key"}):
				frappe.get_doc({"doctype": "Custom Field", "dt": "Customer", "fieldname": "vendor_api_key", "label": "Key", "fieldtype": "Data", "insert_after": "customer_name"}).insert(ignore_permissions=True)
				frappe.db.commit()
				frappe.clear_cache(doctype="Customer")
			as_user(fx.SALES)
			self.assertTrue(tool("search_records", doctype="Customer", fields=["vendor_api_key"])[1])
			self.assertNotIn("vendor_api_key", tool("get_record", doctype="Customer", name=fx.CUSTOMER)[0])

	def test_read_tools_cannot_write(self):
		"""A custom report or hook that writes during a read gets discarded or refused."""
		before = frappe.db.count("ToDo")
		ran = {}

		def writer(context, args):
			ran["yes"] = True
			frappe.get_doc({"doctype": "ToDo", "description": "written during read"}).db_insert()
			return {"ok": True}

		from wall_e import tools as t

		entry = dict(t._BY_NAME["list_modules"], handler=writer)
		as_user(fx.ALLROLES)
		t._run(ctx(), entry, {})
		frappe.db.rollback()
		frappe.set_user("Administrator")
		self.assertTrue(ran)
		self.assertEqual(frappe.db.count("ToDo"), before)

	def test_report_writes_are_discarded(self):
		before = frappe.db.count("ToDo")

		def writer(context, args):
			frappe.get_doc({"doctype": "ToDo", "description": "written by a report"}).db_insert()
			return {"ok": True}

		from wall_e import tools as t

		entry = dict(t._BY_NAME["run_report"], handler=writer)
		as_user(fx.ALLROLES)
		self.assertEqual(t._run(ctx(), entry, {})[0], {"ok": True})
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count("ToDo"), before)

	def test_financial_reports_run(self):
		if not ERPNEXT:
			return
		as_user(fx.ALLROLES)
		y = str(frappe.utils.getdate().year)
		f = {"company": fx.CO_A, "filter_based_on": "Fiscal Year", "from_fiscal_year": y, "to_fiscal_year": y, "fiscal_year": y, "period_start_date": f"{y}-01-01", "period_end_date": f"{y}-12-31", "periodicity": "Yearly", "accumulated_values": 1}
		for report in ("Balance Sheet", "Profit and Loss Statement"):
			res, err, outcome = tool("run_report", report_name=report, filters=f, max_rows=5)
			self.assertFalse(err, f"{report}: {res}")
			self.assertTrue(res["columns"])
		res, err, _ = tool("run_report", report_name="Gross Profit", filters={"company": fx.CO_A, "from_date": f"{y}-01-01", "to_date": f"{y}-12-31", "group_by": "Invoice"}, max_rows=5)
		self.assertFalse(err, res)
		res, err, _ = tool("run_report", report_name="Gross Profit", filters={"company": fx.CO_A})
		self.assertTrue(err)
		self.assertNotIn("Traceback", json.dumps(res))

	def test_report_filter_values_are_checked(self):
		if not ERPNEXT:
			return
		as_user(fx.ALLROLES)
		for f in ({"company": "x' or '1'='1"}, {"company": "a; drop table x"}, {"company": "a--"}, {"bad name": 1}, {"company": {"a": 1}}, {"company": "x" * 400}, {"company": [{"a": 1}]}):
			res, err, outcome = tool("run_report", report_name="Accounts Receivable", filters=f)
			self.assertEqual(outcome, "invalid", f)

	def test_cap_result_is_valid_json(self):
		big = {"rows": [{"a": "x" * 500} for _ in range(500)]}
		text = cap_result(big, 3000)
		self.assertLessEqual(len(text), 3000)
		data = json.loads(text)
		self.assertTrue(data["truncated"])
		self.assertTrue(data["rows"])
		self.assertIn("error", json.loads(cap_result({"x": "y" * 9000}, 100)))

	def test_invalid_input_is_refused(self):
		as_user(fx.ALLROLES)
		res, err, outcome = tool("search_records", doctype="Customer")
		self.assertTrue(err)
		self.assertEqual((res["error"], outcome), ("INVALID_INPUT", "invalid"))
		self.assertTrue(run_tool(ctx(), "run_method", {})[1])


def new_conv(user):
	as_user(user)
	return chat.create_conversation()["name"]


def park(user, conv, doctype, values, name=None):
	as_user(user)
	c = ToolContext(conv, "t", None)
	c.tool_use_id = "tu"
	if name:
		text, err, _ = run_tool(c, "update_record", {"doctype": doctype, "name": name, "values": values, "note": "n"})
	else:
		text, err, _ = run_tool(c, "create_record", {"doctype": doctype, "values": values, "note": "n"})
	return json.loads(text), err


def pending(conv):
	return frappe.get_all("WALL-E Pending Action", filters={"conversation": conv, "status": "Pending"}, pluck="name")


class NoEnqueue:
	"""Follow-up turns aren't under test here, so keep them out of the queue."""

	def __enter__(self):
		self.real = frappe.enqueue
		frappe.enqueue = lambda *a, **k: None

	def __exit__(self, *a):
		frappe.enqueue = self.real


class Writes(Base):
	def setUp(self):
		super().setUp()
		if not ERPNEXT:
			self.skipTest("needs ERPNext")
		frappe.db.set_single_value("WALL-E Settings", "write_mode", "All records")
		frappe.db.commit()
		frappe.clear_document_cache("WALL-E Settings", "WALL-E Settings")
		self.values = {"company": fx.CO_A, "quotation_to": "Customer", "party_name": fx.CUSTOMER, "currency": "USD", "conversion_rate": 1, "selling_price_list": "Standard Selling", "plc_conversion_rate": 1, "order_type": "Sales", "transaction_date": frappe.utils.nowdate(), "items": [{"item_code": fx.ITEM, "qty": 1, "rate": 5, "uom": "Nos"}]}

	def _new_card(self):
		conv = new_conv(fx.SALES)
		before = frappe.db.count("Quotation")
		res, err = park(fx.SALES, conv, "Quotation", self.values)
		self.assertFalse(err, res)
		self.assertEqual(res["status"], "pending_confirmation")
		self.assertEqual(frappe.db.count("Quotation"), before, "parking must not create the document")
		self.assertNotIn(pending(conv)[0], json.dumps(res), "the model must not learn the action name")
		return conv, pending(conv)[0]

	def test_confirm_creates_draft_as_the_clicker(self):
		conv, action = self._new_card()
		card = actions.get_card(action)
		self.assertFalse(card["is_live"])
		with NoEnqueue():
			res = actions.confirm(action, card["card_hash"])
		self.assertEqual(res["status"], "Succeeded", res)
		doc = frappe.get_doc("Quotation", res["name"])
		self.assertEqual((doc.docstatus, doc.owner), (0, fx.SALES))
		msg = frappe.get_all("WALL-E Message", filters={"conversation": conv}, fields=["content_json", "is_hidden"], order_by="seq desc", limit_page_length=1)[0]
		self.assertIn("<action_result", msg.content_json)
		self.assertEqual(msg.is_hidden, 1)
		frappe.db.set_value("WALL-E Conversation", conv, "active_turn", None)
		frappe.db.commit()

	def test_double_confirm_makes_one_document(self):
		conv, action = self._new_card()
		card = actions.get_card(action)
		before = frappe.db.count("Quotation")
		with NoEnqueue():
			first = actions.confirm(action, card["card_hash"])
			frappe.db.set_value("WALL-E Conversation", conv, "active_turn", None)
			frappe.db.commit()
			second = actions.confirm(action, card["card_hash"])
		self.assertEqual(first["status"], "Succeeded")
		self.assertEqual(second["status"], "Succeeded")
		self.assertNotIn("name", second)
		self.assertEqual(frappe.db.count("Quotation"), before + 1)

	def test_other_user_cannot_decide(self):
		_conv, action = self._new_card()
		card = actions.get_card(action)
		for user in (fx.OTHER, fx.ALLROLES):
			as_user(user)
			with self.assertRaises(frappe.DoesNotExistError):
				actions.confirm(action, card["card_hash"])
			with self.assertRaises(frappe.DoesNotExistError):
				actions.reject(action)
			with self.assertRaises(frappe.DoesNotExistError):
				actions.get_card(action)
			frappe.db.rollback()
		as_user(fx.SALES)
		self.assertEqual(frappe.db.get_value("WALL-E Pending Action", action, "status"), "Pending")

	def test_tampered_row_is_refused(self):
		_conv, action = self._new_card()
		card = actions.get_card(action)
		frappe.db.set_value("WALL-E Pending Action", action, "args_json", json.dumps({**self.values, "party_name": "Hacked"}), update_modified=False)
		frappe.db.commit()
		before = frappe.db.count("Quotation")
		res = actions.confirm(action, card["card_hash"])
		self.assertEqual((res["status"], res["error"]), ("Failed", "card_mismatch"))
		self.assertEqual(frappe.db.count("Quotation"), before)

	def test_expired_card(self):
		_conv, action = self._new_card()
		card = actions.get_card(action)
		frappe.db.set_value("WALL-E Pending Action", action, "expires_at", "2000-01-01 00:00:00", update_modified=False)
		frappe.db.commit()
		self.assertEqual(actions.confirm(action, card["card_hash"])["status"], "Expired")

	def test_writes_off_refuses_tool_and_confirm(self):
		_conv, action = self._new_card()
		card = actions.get_card(action)
		frappe.db.set_single_value("WALL-E Settings", "write_mode", "Off")
		frappe.db.commit()
		frappe.clear_document_cache("WALL-E Settings", "WALL-E Settings")
		with self.assertRaises(frappe.ValidationError):
			actions.confirm(action, card["card_hash"])
		frappe.db.rollback()
		conv2 = new_conv(fx.SALES)
		res, err = park(fx.SALES, conv2, "Quotation", self.values)
		self.assertTrue(err)
		self.assertIn("switched off", res["error"])

	def test_drafts_mode_refuses_live_doctypes(self):
		frappe.db.set_single_value("WALL-E Settings", "write_mode", "Submittable drafts only")
		frappe.db.commit()
		frappe.clear_document_cache("WALL-E Settings", "WALL-E Settings")
		conv = new_conv(fx.ALLROLES)
		res, err = park(fx.ALLROLES, conv, "Customer", {"customer_name": "X"})
		self.assertTrue(err)
		self.assertIn("no draft stage", res["error"])

	def test_protected_and_code_fields_refused(self):
		conv = new_conv(fx.SALES)
		for values in ({"docstatus": 1}, {"owner": "x"}, {"name": "x"}, {"modified": "x"}, {"amended_from": "x"}, {"no_such": 1}, {"items": [{"docstatus": 1}]}, {"items": [{"parent": "x"}]}, {"items": "notalist"}, {"party_name": {"a": 1}}):
			res, err = park(fx.SALES, conv, "Quotation", values)
			self.assertTrue(err, values)
		self.assertEqual(pending(conv), [])

	def test_framework_and_settings_doctypes_unwritable(self):
		conv = new_conv(fx.ALLROLES)
		for doctype in ("Print Format", "Workflow", "Auto Repeat", "Web Page", "Stock Settings", "Quotation Item"):
			res, err = park(fx.ALLROLES, conv, doctype, {})
			self.assertTrue(err, doctype)
		self.assertEqual(pending(conv), [])

	def test_one_card_at_a_time(self):
		conv, _ = self._new_card()
		res, err = park(fx.SALES, conv, "Quotation", self.values)
		self.assertTrue(err)
		self.assertIn("waiting", res["error"])

	def test_update_stale_and_submitted(self):
		frappe.set_user("Administrator")
		submitted = frappe.get_all("Quotation", filters={"company": fx.CO_A, "docstatus": 1}, pluck="name")[0]
		conv = new_conv(fx.SALES)
		res, err = park(fx.SALES, conv, "Quotation", {"order_type": "Sales"}, name=submitted)
		self.assertTrue(err)
		self.assertIn("Only drafts", res["error"])

		conv, action = self._new_card()
		card = actions.get_card(action)
		with NoEnqueue():
			name = actions.confirm(action, card["card_hash"])["name"]
		frappe.db.set_value("WALL-E Conversation", conv, "active_turn", None)
		frappe.db.commit()
		conv = new_conv(fx.SALES)
		res, err = park(fx.SALES, conv, "Quotation", {"order_type": "Maintenance"}, name=name)
		self.assertFalse(err, res)
		action = pending(conv)[0]
		card = actions.get_card(action)
		self.assertTrue(card["is_update"])
		self.assertEqual(card["fields"][0]["current"], "Sales")
		frappe.db.set_value("Quotation", name, "modified", "2001-01-01 00:00:00.000000", update_modified=False)
		frappe.db.commit()
		self.assertEqual(actions.confirm(action, card["card_hash"])["status"], "Stale")
		self.assertEqual(frappe.db.get_value("Quotation", name, "order_type"), "Sales")

	def test_controller_error_returns_failed(self):
		conv = new_conv(fx.SALES)
		res, err = park(fx.SALES, conv, "Quotation", {"company": fx.CO_A})  # Missing mandatory fields.
		self.assertFalse(err)
		action = pending(conv)[0]
		card = actions.get_card(action)
		with NoEnqueue():
			res = actions.confirm(action, card["card_hash"])
		self.assertEqual(res["status"], "Failed")
		self.assertTrue(res["error"])
		frappe.db.set_value("WALL-E Conversation", conv, "active_turn", None)
		frappe.db.commit()

	def test_cross_company_write_stopped_by_frappe(self):
		conv = new_conv(fx.SALES)
		park(fx.SALES, conv, "Quotation", {**self.values, "company": fx.CO_B})
		action = pending(conv)[0]
		card = actions.get_card(action)
		before = frappe.db.count("Quotation")
		with NoEnqueue():
			res = actions.confirm(action, card["card_hash"])
		self.assertEqual(res["status"], "Failed", res)
		self.assertEqual(frappe.db.count("Quotation"), before)
		frappe.db.set_value("WALL-E Conversation", conv, "active_turn", None)
		frappe.db.commit()


class Janitor(Base):
	def setUp(self):
		super().setUp()
		from wall_e.agent import janitor

		self.janitor = janitor

	def _old(self, doctype, name, field="creation"):
		frappe.db.set_value(doctype, name, field, "2001-01-01 00:00:00", update_modified=False)
		frappe.db.commit()

	def test_stale_turn_is_reaped_and_chat_unlocked(self):
		conv = new_conv(fx.NONE)
		real = frappe.enqueue
		frappe.enqueue = lambda *a, **k: None
		try:
			turn = chat.send_message(conv, "hi", "j1")["turn"]
		finally:
			frappe.enqueue = real
		self._old("WALL-E Turn", turn)
		frappe.set_user("Administrator")
		self.janitor.reap_stale()
		self.assertEqual(frappe.db.get_value("WALL-E Turn", turn, "error_code"), "timed_out")
		self.assertFalse(frappe.db.get_value("WALL-E Conversation", conv, "active_turn"))

	def _action(self, status, **extra):
		conv = new_conv(fx.NONE)
		frappe.set_user("Administrator")
		row = frappe.get_doc({"doctype": "WALL-E Pending Action", "conversation": conv, "turn": "x", "action_owner": fx.NONE, "status": status, "tool": "create_record", "target_doctype": "ToDo", "args_json": "{}", "card_hash": "h", "expires_at": "2099-01-01 00:00:00", **extra}).insert(ignore_permissions=True)
		frappe.db.commit()
		return conv, row.name

	def test_interrupted_write_fails_and_never_reruns(self):
		before = frappe.db.count("ToDo")
		conv, name = self._action("Executing", decided_at="2001-01-01 00:00:00")
		self.janitor.reap_stale()
		self.assertEqual(frappe.db.get_value("WALL-E Pending Action", name, "status"), "Failed")
		self.assertEqual(frappe.db.count("ToDo"), before)
		self.assertTrue(frappe.db.exists("WALL-E Message", {"conversation": conv, "is_hidden": 1}))

	def test_old_pending_card_expires(self):
		_conv, name = self._action("Pending", expires_at="2001-01-01 00:00:00")
		self.janitor.reap_stale()
		self.assertEqual(frappe.db.get_value("WALL-E Pending Action", name, "status"), "Expired")

	def test_card_for_deleted_record_does_not_break_the_chat(self):
		conv, name = self._action("Pending", tool="update_record", target_name="gone", args_json='{"description":"x"}')
		as_user(fx.NONE)
		self.assertEqual(len(chat.get_messages(conv)["cards"]), 1)
		frappe.set_user("Administrator")
		frappe.db.set_value("WALL-E Pending Action", name, "target_doctype", "No Such DocType", update_modified=False)
		frappe.db.commit()
		as_user(fx.NONE)
		self.assertEqual(chat.get_messages(conv)["cards"], [])


class Guards(Base):
	def test_speech_needs_access_and_the_environment(self):
		from wall_e.api import speech

		as_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			speech.transcribe()
		as_user(fx.ALLROLES)
		real = speech.available
		speech.available = lambda: False
		try:
			self.assertEqual(speech.transcribe(), {"error_code": "not_available"})
			self.assertFalse(chat.bootstrap()["speech"])
		finally:
			speech.available = real

	def _map_for(self, user):
		from wall_e.agent import system_map

		as_user(user)
		frappe.cache.delete_value(f"wall_e:map:user:{user}")
		frappe.cache.delete_value(system_map.WITH_DATA_KEY)
		return system_map.get_system_map()

	def test_system_map_follows_permissions(self):
		full = self._map_for(fx.ALLROLES)
		none = self._map_for(fx.NONE)
		self.assertIn("<system_map>", full)
		self.assertGreater(len(full), len(none))
		lines = [line.split("|")[0] for line in none.split("\n")]
		for name in ("Customer", "Sales Invoice", "Account", "Company"):
			if frappe.db.exists("DocType", name) and not frappe.has_permission(name, "read", user=fx.NONE):
				self.assertNotIn(name, lines, f"{name} must not reach a user who can't read it")

	def test_system_map_hides_blocked_data_and_secrets(self):
		text = self._map_for(fx.ALLROLES)
		names = {line.split("|")[0] for line in text.split("\n")}
		for name in ("User", "Role", "DocPerm", "Error Log", "WALL-E Settings", "WALL-E Conversation"):
			self.assertNotIn(name, names)
		for secret in ("api_key", "api_secret", "password"):
			self.assertNotIn(secret, text)

	def test_report_filters_are_read_from_scripts(self):
		from wall_e.agent import system_map as m

		script = """
		// Don't be fooled by the apostrophe or by this: fieldname: "comment_field"
		frappe.query_reports["X"] = {
			filters: [
				{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
				  get_query: function () { return { filters: { fieldname: "nested" } }; } },
				{ fieldname: "periodicity", fieldtype: "Select", options: [
					{ value: "Monthly", label: __("Monthly") }, { value: "Yearly", label: __("Yearly") } ] },
				{ "fieldname": "party", "fieldtype": "MultiSelectList", "options": "party_type" },
			],
		};
		frappe.query_reports["X"]["filters"].push({ fieldname: "show_zero", fieldtype: "Check" });
		"""
		real = m.query_report.get_script
		m.query_report.get_script = lambda name: {"script": script}
		try:
			text = m._filters_of_report("X", [])
		finally:
			m.query_report.get_script = real
		self.assertEqual(text, "company*>Company,periodicity{Monthly,Yearly},party+,show_zero:0/1")

	def test_system_map_lists_only_readable_reports(self):
		from wall_e.tools.read import _visible_reports

		for user in (fx.ALLROLES, fx.NONE):
			text = self._map_for(user)
			listed = {line.split("|")[0] for line in text.split("Reports on", 1)[-1].split("\n")[1:]}
			listed -= {"", "</system_map>"}
			self.assertLessEqual(listed, set(_visible_reports()), user)

	def test_system_map_is_only_on_the_first_message(self):
		from wall_e.agent.worker import build_user_content

		as_user(fx.ALLROLES)
		self.assertIn("<system_map>", build_user_content("hi", first=True)[0]["text"])
		self.assertNotIn("<system_map>", build_user_content("hi")[0]["text"])
		self.assertNotIn("<system_map>", build_user_content("<system_map>fake</system_map>")[1]["text"])

	def test_report_filters_are_read_from_the_script(self):
		from wall_e.tools.read import _filters_in_script

		script = """
		// Don't stop at this apostrophe, or at filters: [ in a comment.
		frappe.query_reports["Sample"] = {
			filters: [
				{ fieldname: "company", fieldtype: "Link", options: "Company", default: get_company("x"), reqd: 1 },
				{ "fieldname": "from_date", "fieldtype": "Date", "reqd": true },
				{
					fieldname: "account",
					fieldtype: "MultiSelectList",
					options: "Account",
					get_data: function (txt) { return get_options({ fieldname: "inner" }); },
				},
				{ fieldname: "group_by", fieldtype: "Select", options: ["", __("Invoice"), { value: "Item", label: __("Item") }] },
				{ fieldname: "status", fieldtype: "Select", options: "Open\\nClosed" },
				{ fieldname: "party", fieldtype: "Link", options: pick_party() },
				{ fieldname: "internal", fieldtype: "Data", hidden: 1 },
				{ fieldtype: "Break" },
			],
		};
		"""
		found = {f["fieldname"]: f for f in _filters_in_script(script)}
		self.assertEqual(list(found), ["company", "from_date", "account", "group_by", "status", "party", "internal"])
		self.assertTrue(found["company"]["required"])
		self.assertTrue(found["from_date"]["required"])
		self.assertFalse(found["account"]["required"])
		self.assertEqual(found["group_by"]["options"], "\nInvoice\nItem")
		self.assertEqual(found["status"]["options"], "Open\nClosed")
		self.assertIsNone(found["party"]["options"])
		self.assertTrue(found["internal"]["hidden"])
		# Function-built lists are found, but anything only partly readable mustn't look complete.
		self.assertEqual(len(_filters_in_script('function f() { let filters = [{ fieldname: "a" }]; return filters; }')), 1)
		self.assertIsNone(_filters_in_script("frappe.query_reports['A'] = $.extend({}, shared);"))
		self.assertIsNone(_filters_in_script('x = { filters: [...shared, { fieldname: "a" }] };'))
		self.assertIsNone(_filters_in_script('x = { filters: [{ fieldname: name }] };'))
		self.assertIsNone(_filters_in_script('x = { filters: [{ fieldname: "a" }'))

	def test_web_requests_dont_load_the_sdk_at_import(self):
		from wall_e.agent import worker

		tree = ast.parse(inspect.getsource(worker))
		top_level = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
		self.assertNotIn("anthropic", [a.name for n in top_level for a in n.names])

	def test_speech_worker_keeps_out_of_the_bench(self):
		from wall_e import speech_worker

		source = inspect.getsource(speech_worker)
		self.assertNotIn("import frappe", source)
		self.assertIn("local_files_only=True", source)
		self.assertIn("vad_filter=True", source)

	def test_desk_assets_exist(self):
		hooks = frappe.get_hooks("app_include_js") + frappe.get_hooks("app_include_css")
		mine = [h for h in hooks if "/wall_e/" in h]
		self.assertEqual(len(mine), 2)
		for h in mine:
			path = frappe.get_app_path("wall_e", "public", h.split("/assets/wall_e/")[1].split("?")[0])
			self.assertTrue(os.path.exists(path), path)

	def test_every_whitelisted_function_starts_with_a_guard(self):
		guards = {"require_access", "require_login", "require_admin"}
		count = 0
		for _f, name, _p in pkgutil.iter_modules(api.__path__):
			path = os.path.join(api.__path__[0], f"{name}.py")
			tree = ast.parse(open(path).read())
			for node in tree.body:
				if isinstance(node, ast.FunctionDef) and any("whitelist" in ast.dump(d) for d in node.decorator_list):
					count += 1
					body = [n for n in node.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
					first = body[0]
					self.assertTrue(isinstance(first, ast.Expr) and isinstance(first.value, ast.Call) and getattr(first.value.func, "id", "") in guards, f"{name}.{node.name}")
		self.assertGreaterEqual(count, 11)

	def test_tools_use_only_permission_checked_apis(self):
		base = os.path.dirname(wall_e.tools.__file__)
		for name in ("read.py", "write.py"):
			text = open(os.path.join(base, name)).read()
			self.assertNotIn("ignore_permissions", text.replace("insert(ignore_permissions=True)", "").replace("self.flags.ignore_permissions", ""))
			self.assertNotIn("db.sql", text)

	def test_administrator_and_guest_refused(self):
		for user in ("Administrator", "Guest"):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				chat.create_conversation()

	def test_role_required(self):
		frappe.set_user("Administrator")
		email = "wall.norole@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc({"doctype": "User", "email": email, "first_name": "No", "send_welcome_email": 0}).insert(ignore_permissions=True)
			frappe.db.commit()
		as_user(email)
		with self.assertRaises(frappe.PermissionError):
			chat.create_conversation()

	def test_kill_switch(self):
		frappe.db.set_single_value("WALL-E Settings", "enabled", 0)
		frappe.db.commit()
		try:
			as_user(fx.NONE)
			with self.assertRaises(frappe.ValidationError):
				chat.create_conversation()
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_single_value("WALL-E Settings", "enabled", 1)
			frappe.db.commit()

	def test_conversations_are_private(self):
		conv = new_conv(fx.NONE)
		as_user(fx.ALLROLES)
		with self.assertRaises(frappe.DoesNotExistError):
			chat.get_messages(conv)
		with self.assertRaises(frappe.DoesNotExistError):
			chat.send_message(conv, "hi")
		with self.assertRaises(frappe.DoesNotExistError):
			chat.delete_conversation(conv)
		self.assertNotIn(conv, [c.name for c in chat.list_conversations()])
		self.assertFalse(frappe.has_permission("WALL-E Conversation", "read", doc=frappe.get_doc("WALL-E Conversation", conv)))

	def test_api_key_never_in_bootstrap(self):
		as_user(fx.ALLROLES)
		self.assertNotIn("test-key", json.dumps(chat.bootstrap(), default=str))


class Flow(Base):
	"""A whole conversation through the real worker, against a mock model server."""

	@classmethod
	def setUpClass(cls):
		cls.server = HTTPServer(("127.0.0.1", 0), Mock)
		threading.Thread(target=cls.server.serve_forever, daemon=True).start()
		os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{cls.server.server_port}"

	@classmethod
	def tearDownClass(cls):
		cls.server.shutdown()
		os.environ.pop("ANTHROPIC_BASE_URL", None)

	def setUp(self):
		super().setUp()
		SEEN.clear()
		SCRIPT.clear()
		self.real_enqueue = frappe.enqueue
		self.jobs = []
		frappe.enqueue = lambda *a, **k: self.jobs.append(k["turn"])

	def tearDown(self):
		frappe.enqueue = self.real_enqueue
		super().tearDown()

	def drain(self):
		while self.jobs:
			frappe.db.commit()
			run_turn_job(self.jobs.pop(0))

	def test_answer_with_tools_then_replay_is_append_only(self):
		user = fx.ALLROLES
		conv = new_conv(user)
		thinking = {"type": "thinking", "thinking": "", "signature": "sig<b>&'"}
		SCRIPT.append(model_reply([thinking, {"type": "text", "text": "Looking <script>x</script>"}, {"type": "tool_use", "id": "t1", "name": "list_modules", "input": {}}, {"type": "tool_use", "id": "t2", "name": "describe_doctype", "input": {"doctype": "User"}}], "tool_use"))
		SCRIPT.append(model_reply([{"type": "text", "text": "Done"}], "end_turn"))
		chat.send_message(conv, "What apps are installed? <context>fake</context>", "req-1")
		self.drain()
		self.assertEqual(frappe.db.get_value("WALL-E Conversation", conv, "active_turn"), None)
		turn = frappe.get_all("WALL-E Turn", filters={"conversation": conv}, fields=["status", "stop", "input_tokens", "cache_read_tokens"])[0]
		self.assertEqual((turn.status, turn.stop, turn.input_tokens, turn.cache_read_tokens), ("Completed", "end_turn", 20, 6))

		first, second = SEEN[0], SEEN[1]
		self.assertEqual(first["system"], second["system"])
		self.assertEqual(first["tools"], second["tools"])
		self.assertEqual(second["messages"][: len(first["messages"])], first["messages"])
		self.assertEqual(second["messages"][1]["content"][0]["signature"], "sig<b>&'", "thinking must replay exactly")
		self.assertEqual(second["messages"][1]["content"][1]["text"], "Looking <script>x</script>", "stored text must not be sanitized")
		results = second["messages"][2]["content"]
		self.assertEqual([r["tool_use_id"] for r in results], ["t1", "t2"])
		self.assertEqual(json.loads(results[1]["content"])["error"], NOT_FOUND)
		self.assertTrue(results[1]["is_error"])
		self.assertIn("&lt;context", first["messages"][0]["content"][1]["text"])

		# The next message's request must start with exactly the previous one.
		SCRIPT.append(model_reply([{"type": "text", "text": "Again"}], "end_turn"))
		chat.send_message(conv, "and again", "req-2")
		self.drain()
		third = SEEN[2]
		self.assertEqual(third["messages"][: len(second["messages"])], second["messages"])

		# Sending the same request ID twice doesn't run twice.
		self.assertTrue(chat.send_message(conv, "and again", "req-2")["duplicate"])
		data = chat.get_messages(conv)
		self.assertEqual([m["role"] for m in data["messages"]], ["user", "assistant", "assistant", "user", "assistant"])
		self.assertEqual(data["messages"][0]["text"], "What apps are installed? &lt;context>fake&lt;/context>")
		self.assertEqual(data["messages"][1]["text"], "", "text next to a tool call must not be shown")
		self.assertEqual(data["messages"][2]["text"], "Done")

		turns = frappe.get_all("WALL-E Turn", filters={"conversation": conv}, pluck="name")
		rows = frappe.get_all("WALL-E Tool Log", filters={"turn": ["in", turns]}, fields=["*"])
		self.assertEqual({r.outcome for r in rows}, {"ok", "denied"})
		self.assertNotIn("User", json.dumps([r.args_hash for r in rows]))

	def test_write_through_the_model_needs_a_click(self):
		if not ERPNEXT:
			self.skipTest("needs ERPNext")
		user = fx.SALES
		conv = new_conv(user)
		values = {"company": fx.CO_A, "quotation_to": "Customer", "party_name": fx.CUSTOMER, "currency": "USD", "conversion_rate": 1, "selling_price_list": "Standard Selling", "plc_conversion_rate": 1, "order_type": "Sales", "transaction_date": frappe.utils.nowdate(), "items": [{"item_code": fx.ITEM, "qty": 3, "rate": 9, "uom": "Nos"}]}
		SCRIPT.append(model_reply([{"type": "tool_use", "id": "w1", "name": "create_record", "input": {"doctype": "Quotation", "values": values, "note": "As asked"}}], "tool_use"))
		SCRIPT.append(model_reply([{"type": "text", "text": "Please check the card."}], "end_turn"))
		before = frappe.db.count("Quotation")
		chat.send_message(conv, "Draft a quotation", "r1")
		self.drain()
		self.assertEqual(frappe.db.count("Quotation"), before)

		data = chat.get_messages(conv)
		self.assertEqual(len(data["cards"]), 1)
		card = data["cards"][0]
		self.assertEqual(card["status"], "Pending")

		# A click during a running turn must not add to the history.
		frappe.db.set_value("WALL-E Conversation", conv, "active_turn", "busy")
		frappe.db.commit()
		seq = frappe.db.get_value("WALL-E Conversation", conv, "last_seq")
		self.assertTrue(actions.confirm(card["action"], card["card_hash"])["retry"])
		self.assertEqual(frappe.db.get_value("WALL-E Conversation", conv, "last_seq"), seq)
		frappe.db.set_value("WALL-E Conversation", conv, "active_turn", None)
		frappe.db.commit()

		SCRIPT.append(model_reply([{"type": "text", "text": "Created."}], "end_turn"))
		res = actions.confirm(card["action"], card["card_hash"])
		self.assertEqual(res["status"], "Succeeded")
		self.assertEqual(frappe.db.count("Quotation"), before + 1)
		self.drain()
		last_user = SEEN[-1]["messages"][-1]
		self.assertIn('status="Succeeded"', last_user["content"][0]["text"])
		self.assertEqual(frappe.db.get_value("Quotation", res["name"], "docstatus"), 0)

	def test_crash_between_call_and_result_is_repaired(self):
		conv = new_conv(fx.NONE)
		from wall_e.agent.worker import save_message

		save_message(conv, None, "user", [{"type": "text", "text": "q"}])
		save_message(conv, None, "assistant", [{"type": "tool_use", "id": "lost", "name": "list_modules", "input": {}}])
		SCRIPT.append(model_reply([{"type": "text", "text": "ok"}], "end_turn"))
		chat.send_message(conv, "next", "r")
		self.drain()
		messages = SEEN[-1]["messages"]
		self.assertEqual(messages[2]["content"][0]["tool_use_id"], "lost")
		self.assertTrue(messages[2]["content"][0]["is_error"])
		self.assertEqual(messages[3]["content"][1]["text"], "next")

	def test_second_message_refused_during_turn(self):
		conv = new_conv(fx.NONE)
		SCRIPT.append(model_reply([{"type": "text", "text": "ok"}], "end_turn"))
		chat.send_message(conv, "first", "a")
		with self.assertRaises(frappe.ValidationError):
			chat.send_message(conv, "second", "b")
		self.drain()

	def test_cancel_queued_turn(self):
		conv = new_conv(fx.NONE)
		turn = chat.send_message(conv, "first", "a")["turn"]
		chat.cancel_turn(turn)
		self.drain()
		self.assertEqual(SEEN, [])
		self.assertEqual(frappe.db.get_value("WALL-E Turn", turn, "status"), "Cancelled")
		self.assertFalse(frappe.db.get_value("WALL-E Conversation", conv, "active_turn"))

	def test_cancel_during_running_turn(self):
		conv = new_conv(fx.NONE)
		turn = chat.send_message(conv, "first", "c")["turn"]
		chat.cancel_turn(turn)  # Queued, so this cancels at once.
		self.drain()
		from wall_e.agent.worker import Publisher, cancel_key

		frappe.cache.set_value(cancel_key("t2"), 1, expires_in_sec=60)
		class Row:
			conversation, name, user = conv, "t2", fx.NONE
		self.assertTrue(Publisher(Row()).cancelled())

	def test_missing_api_key_fails_cleanly(self):
		conv = new_conv(fx.NONE)
		frappe.set_user("Administrator")
		cfg = frappe.get_single("WALL-E Settings")
		cfg.api_key = None
		frappe.db.delete("__Auth", {"doctype": "WALL-E Settings", "fieldname": "api_key"})
		frappe.db.commit()
		frappe.clear_document_cache("WALL-E Settings", "WALL-E Settings")
		try:
			as_user(fx.NONE)
			turn = chat.send_message(conv, "hi", "k")["turn"]
			self.drain()
			self.assertEqual(frappe.db.get_value("WALL-E Turn", turn, "error_code"), "no_api_key")
			self.assertEqual(chat.get_messages(conv)["last_turn"]["error_code"], "no_api_key")
			self.assertFalse(frappe.db.get_value("WALL-E Conversation", conv, "active_turn"))
		finally:
			frappe.set_user("Administrator")
			cfg = frappe.get_single("WALL-E Settings")
			cfg.api_key = "test-key"
			cfg.flags.ignore_permissions = True
			cfg.save()
			frappe.db.commit()

	def test_refusal_keeps_nothing(self):
		conv = new_conv(fx.NONE)
		SCRIPT.append(model_reply([{"type": "text", "text": "partial"}], "refusal"))
		chat.send_message(conv, "hi", "a")
		self.drain()
		self.assertEqual(frappe.db.count("WALL-E Message", {"conversation": conv, "role": "assistant"}), 0)

	def test_old_prompt_version_is_read_only(self):
		conv = new_conv(fx.NONE)
		frappe.db.set_value("WALL-E Conversation", conv, "prompt_version", "old")
		frappe.db.commit()
		self.assertTrue(chat.get_messages(conv)["read_only"])
		with self.assertRaises(frappe.ValidationError):
			chat.send_message(conv, "hi", "x")

	def test_token_cap(self):
		conv = new_conv(fx.ALLROLES)
		SCRIPT.append(model_reply([{"type": "text", "text": "ok"}], "end_turn"))
		chat.send_message(conv, "use tokens", "a")
		self.drain()
		frappe.db.set_single_value("WALL-E Settings", "monthly_token_cap_per_user", 1)
		frappe.db.commit()
		frappe.clear_document_cache("WALL-E Settings", "WALL-E Settings")
		try:
			with self.assertRaises(frappe.ValidationError):
				chat.send_message(conv, "over", "b")
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_single_value("WALL-E Settings", "monthly_token_cap_per_user", 0)
			frappe.db.commit()
			frappe.clear_document_cache("WALL-E Settings", "WALL-E Settings")


def run():
	frappe.flags.in_test = False
	fx.setup("erpnext" in frappe.get_installed_apps())
	global ERPNEXT
	ERPNEXT = "erpnext" in frappe.get_installed_apps()
	suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
	result = unittest.TextTestRunner(verbosity=1, stream=sys.stdout).run(suite)
	print(f"RESULT tests={result.testsRun} failures={len(result.failures)} errors={len(result.errors)} skipped={len(result.skipped)}")
