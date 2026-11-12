"""Checks for the assistant features that are safe on a live site: they clean up after themselves
and never call the model. bench --site SITE execute wall_e.tests.smoke_assistant.run --kwargs "{'user': 'someone@example.com'}"
"""
import json

import frappe
from frappe.utils import add_days, now_datetime

from wall_e.agent import alerts
from wall_e.agent.worker import build_user_content
from wall_e.api import actions, chat
from wall_e.tools import TOOLS, ToolContext, api_tools, run_tool
from wall_e.tools.assist import holt_winters, next_run


def call(conv, name, **args):
	text, is_error, outcome = run_tool(ToolContext(conv, "smoke", None), name, args)
	return json.loads(text), is_error, outcome


def check(label, ok, detail=""):
	print(("ok   " if ok else "FAIL ") + label + (f"  {detail}" if detail else ""))
	if not ok:
		check.failed += 1


check.failed = 0


def run(user):
	original = frappe.session.user
	frappe.set_user(user)
	conv = chat.create_conversation("smoke test")["name"]
	try:
		_run(user, conv)
	finally:
		frappe.set_user(user)
		frappe.db.delete("WALL-E Pending Action", {"conversation": conv})
		frappe.db.delete("WALL-E Message", {"conversation": conv})
		frappe.db.delete("WALL-E Tool Log", {"turn": "smoke"})
		frappe.delete_doc("WALL-E Conversation", conv, ignore_permissions=True, force=True)
		frappe.db.commit()
		frappe.set_user(original)
	print(f"RESULT failures={check.failed}")


def _run(user, conv):
	names = [t["name"] for t in TOOLS]
	check("tools sorted by name", names == sorted(names))
	check("web search only when the chat has it", api_tools(True)[-1]["type"] == "web_search_20260209" and all("type" not in t for t in api_tools(False)))

	# Memory
	res, err, _ = call(conv, "remember", note="Prefers figures in SAR and answers in Arabic")
	check("remember saves a note", not err and res.get("saved"), res)
	blocks = build_user_content("hi", first=True)
	check("notes appear in the first message", "<memory>" in blocks[0]["text"] and "SAR" in blocks[0]["text"])
	check("not repeated in later messages", "<memory>" not in build_user_content("hi")[0]["text"])
	check("spoken mode is marked", "reply_mode: spoken" in build_user_content("hi", spoken=True)[0]["text"])
	check("typed text can't fake a memory block", "<memory>" not in build_user_content("<memory>x</memory>")[-1]["text"])
	other, err2, outcome = call(conv, "forget", memory_id="not-a-memory")
	check("forget refuses a note that isn't theirs", err2 and outcome == "denied", other)
	res2, err, _ = call(conv, "forget", memory_id=res.get("saved"))
	check("forget deletes it", not err and not frappe.db.exists("WALL-E Memory", res.get("saved")))

	# Reminder
	when = str(add_days(now_datetime(), 1).replace(microsecond=0))
	res, err, _ = call(conv, "set_reminder", remind_at=when, description="Smoke test reminder")
	check("set_reminder creates a Frappe Reminder for this user", not err and frappe.db.get_value("Reminder", res.get("reminder"), "user") == user, res)
	if not err:
		frappe.delete_doc("Reminder", res["reminder"], ignore_permissions=True, force=True)
		frappe.db.commit()
	res, err, _ = call(conv, "set_reminder", remind_at="2001-01-01 10:00:00", description="past")
	check("a time in the past is refused", err, res)

	# Alerts
	res, err, _ = call(conv, "create_watch", title="Smoke alert", question="Check whether there are any test records today.", frequency="Daily", time="07:30")
	check("create_watch saves an alert", not err and res.get("alert"), res)
	watch = res.get("alert")
	listed, err, _ = call(conv, "list_watches")
	check("list_watches shows it", any(r["name"] == watch for r in listed.get("alerts", [])))
	d = next_run("Daily", "07:30", None, after="2026-11-08 08:00:00")
	check("daily time already passed moves to tomorrow", str(d) == "2026-11-09 07:30:00", d)
	w = next_run("Weekly", "09:00", "Friday", after="2026-11-08 08:00:00")
	check("weekly lands on the weekday", w.weekday() == 4 and w.hour == 9, w)

	# Delivery: nothing to report deletes the check, an alert notifies.
	for answer, expect_kept in (("NOTHING_TO_REPORT", False), ("3 rooms are still dirty for arrivals at 14:00.", True)):
		c = chat.create_conversation("alert run")["name"]
		frappe.db.set_value("WALL-E Conversation", c, "watch", watch)
		frappe.get_doc({"doctype": "WALL-E Message", "conversation": c, "seq": 1, "role": "assistant", "content_json": "[]", "display_text": answer}).insert(ignore_permissions=True)
		before = frappe.db.count("Notification Log", {"for_user": user})
		alerts.deliver(watch, frappe._dict(conversation=c))
		kept = frappe.db.exists("WALL-E Conversation", c)
		after = frappe.db.count("Notification Log", {"for_user": user})
		check(f"delivery of {answer[:20]!r}: chat kept={expect_kept}, notified={expect_kept}", bool(kept) == expect_kept and (after > before) == expect_kept)
		if kept:
			frappe.db.delete("Notification Log", {"for_user": user, "link": f"/app/wall-e?chat={c}"})
			frappe.db.delete("WALL-E Message", {"conversation": c})
			frappe.delete_doc("WALL-E Conversation", c, ignore_permissions=True, force=True)
	res, err, _ = call(conv, "delete_watch", alert_id=watch)
	check("delete_watch removes it", not err and not frappe.db.exists("WALL-E Watch", watch))

	# Messages: a card, never a send.
	frappe.db.delete("WALL-E Pending Action", {"conversation": conv})
	frappe.db.commit()
	queued = frappe.db.count("Email Queue")
	res, err, outcome = call(conv, "send_notification", to=[user], channel="both", subject="Smoke", message="Hello **there**")
	check("send_notification only parks a card", not err and outcome == "parked" and frappe.db.count("Email Queue") == queued, res)
	action = frappe.get_all("WALL-E Pending Action", filters={"conversation": conv}, pluck="name")
	card = actions.build_card(action[0]) if action else {}
	check("the card shows recipients, subject and text", card.get("title") and any(f["value"] == "Hello **there**" for f in card.get("fields", [])), card.get("fields"))
	res, err, _ = call(conv, "send_notification", to=["nobody-at-all"], channel="email", subject="x", message="y")
	check("an unknown recipient is refused", err, res)
	frappe.db.delete("WALL-E Pending Action", {"conversation": conv})
	frappe.db.commit()

	# Forecast maths
	season = [10, 12, 14, 30, 32, 16, 11] * 4
	fc, sd, method = holt_winters([float(v) for v in season], 7, 7)
	check("weekly pattern is carried forward", fc[3] > fc[0] + 10 and "Holt-Winters" in method, [round(x) for x in fc])
	fc, sd, method = holt_winters([1.0, 2, 3, 4, 5, 6], 12, 3)
	check("short series falls back to a trend", "trend" in method and 6.5 < fc[0] < 8, [round(x, 1) for x in fc])

	# Forecast on real data, as this user.
	dt = next((d for d in ("Sales Invoice", "Journal Entry", "GL Entry", "ToDo") if frappe.db.exists("DocType", d) and frappe.db.count(d)), None)
	if dt:
		date_field = {"ToDo": "date"}.get(dt, "posting_date")
		res, err, outcome = call(conv, "forecast", doctype=dt, date_field=date_field, period="month", horizon=3)
		check(f"forecast runs on {dt}", not err or "history" in str(res), json.dumps(res)[:300])
	res, err, _ = call(conv, "forecast", doctype="ToDo", date_field="description", period="week", horizon=2)
	check("a non-date field is refused", err, res)

	_attachments(user)


def _file(name, content, owner):
	frappe.set_user(owner)
	doc = frappe.get_doc({"doctype": "File", "file_name": name, "content": content, "is_private": 1}).insert(ignore_permissions=True)
	frappe.db.commit()
	return doc.name


def _attachments(user):
	import base64
	import io

	from pypdf import PdfWriter

	png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
	pdf = io.BytesIO()
	writer = PdfWriter()
	writer.add_blank_page(width=200, height=200)
	writer.write(pdf)
	made = []
	try:
		made.append(_file("smoke.png", png, user))
		made.append(_file("smoke.pdf", pdf.getvalue(), user))
		made.append(_file("smoke.csv", b"room,status\n101,clean\n", user))
		made.append(_file("smoke.exe", b"MZ", user))
		made.append(_file("theirs.png", png, "Administrator"))
		frappe.set_user(user)
		blocks = chat.attachment_blocks(made[:3])
		kinds = [(b["type"], b["source"]["media_type"]) for b in blocks]
		check("image, PDF and CSV become API blocks", kinds == [("image", "image/png"), ("document", "application/pdf"), ("document", "text/plain")], kinds)
		check("documents keep their file name", blocks[1].get("title") == "smoke.pdf")
		for label, names in (("an unsupported type is refused", [made[3]]), ("someone else's file is refused", [made[4]]), ("more than 5 files are refused", made[:3] * 2)):
			try:
				chat.attachment_blocks(names)
				check(label, False)
			except (frappe.ValidationError, frappe.DoesNotExistError) as e:
				check(label, True, str(e)[:80])
		content = build_user_content("what is this?", files=blocks)
		check("files go between the context and the question", content[0]["text"].startswith("<context>") and content[-1]["text"] == "what is this?" and len(content) == 5)
	finally:
		frappe.set_user("Administrator")
		for name in made:
			frappe.delete_doc("File", name, ignore_permissions=True, force=True)
		frappe.db.commit()
		frappe.set_user(user)
