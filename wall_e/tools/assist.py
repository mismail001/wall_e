"""Tools that make WALL-E an assistant rather than only a query tool: memory, reminders, alerts,
messages to people, and forecasts.

Memory, reminders and alerts belong to the user who asks, so they're saved straight away, the way
a person would set them in their own settings. Messages reach other people, so they only park a
card, like every other write, and nothing is sent until the user clicks Confirm.
"""
import math
import re
from datetime import timedelta

import frappe
from frappe.utils import add_days, cint, get_datetime, getdate, now_datetime, validate_email_address

from .. import settings as app_settings
from . import read

MEMORY = "WALL-E Memory"
WATCH = "WALL-E Watch"
MAX_MEMORIES = 40
MAX_MEMORY_CHARS = 300
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


# ---------- Memory ----------


def memories_for(user: str) -> list[dict]:
	return frappe.get_all(
		MEMORY, filters={"user": user}, fields=["name", "note"], order_by="creation asc", limit_page_length=MAX_MEMORIES
	)


def remember(ctx, args: dict) -> dict:
	note = " ".join(str(args["note"]).split())[:MAX_MEMORY_CHARS]
	user = frappe.session.user
	if frappe.db.count(MEMORY, {"user": user}) >= MAX_MEMORIES:
		raise frappe.ValidationError(f"The user already has {MAX_MEMORIES} memories. Ask which one to forget first.")
	doc = frappe.get_doc({"doctype": MEMORY, "user": user, "note": note, "conversation": ctx.conversation}).insert(ignore_permissions=True)
	frappe.db.commit()
	return {"saved": doc.name, "note": note}


def forget(ctx, args: dict) -> dict:
	name = args["memory_id"]
	if frappe.db.get_value(MEMORY, name, "user") != frappe.session.user:
		raise frappe.DoesNotExistError("Memory not found.")
	frappe.delete_doc(MEMORY, name, ignore_permissions=True, force=True)
	frappe.db.commit()
	return {"forgotten": name}


# ---------- Reminders ----------


def set_reminder(ctx, args: dict) -> dict:
	"""Frappe's own Reminder, so it arrives as a desk notification for this user only."""
	from frappe.automation.doctype.reminder.reminder import create_new_reminder

	remind_at = get_datetime(args["remind_at"])
	if remind_at <= now_datetime():
		raise frappe.ValidationError("That time has already passed. Check the current date and time given with the user's message.")
	doctype, docname = args.get("doctype"), args.get("name")
	if doctype or docname:
		if not (doctype and docname):
			raise frappe.ValidationError("Pass both doctype and name to link a record, or neither.")
		doc = frappe.get_doc(doctype, docname)
		if read.is_blocked(doc.doctype):
			raise frappe.DoesNotExistError("Not found.")
		doc.check_permission("read")
	reminder = create_new_reminder(str(remind_at), args["description"][:500], doctype, docname)
	frappe.db.commit()
	return {"reminder": reminder.name, "remind_at": str(reminder.remind_at)}


# ---------- Alerts (watches) ----------


def next_run(frequency: str, at: str | None, weekday: str | None, after=None):
	"""The next time a watch is due, in the site's time zone."""
	now = get_datetime(after) if after else now_datetime()
	if frequency == "Hourly":
		return now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
	hour, minute = (int(x) for x in (at or "08:00").split(":"))
	due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
	if frequency == "Daily":
		return due if due > now else due + timedelta(days=1)
	target = WEEKDAYS.index(weekday or "Monday")
	days = (target - due.weekday()) % 7
	due = due + timedelta(days=days)
	return due if due > now else due + timedelta(days=7)


def create_watch(ctx, args: dict) -> dict:
	cfg = app_settings.get()
	if not cfg.alerts_enabled:
		raise frappe.ValidationError("Alerts are switched off in WALL-E Settings. An admin can turn them on.")
	user = frappe.session.user
	limit = cint(cfg.max_watches_per_user) or 5
	if frappe.db.count(WATCH, {"user": user}) >= limit:
		raise frappe.ValidationError(f"The user already has {limit} alerts. Ask which one to remove first.")
	frequency = args["frequency"]
	at = args.get("time") or "08:00"
	if not TIME_RE.match(at):
		raise frappe.ValidationError("time must be HH:MM, 24-hour.")
	weekday = args.get("weekday") or "Monday"
	doc = frappe.get_doc(
		{
			"doctype": WATCH,
			"user": user,
			"title": args["title"][:140],
			"question": args["question"][:2000],
			"frequency": frequency,
			"run_at": at,
			"weekday": weekday,
			"send_email": 1 if args.get("email") else 0,
			"enabled": 1,
			"next_run": next_run(frequency, at, weekday),
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	return {"alert": doc.name, "first_check": str(doc.next_run)}


def list_watches(ctx, args: dict) -> dict:
	rows = frappe.get_all(
		WATCH,
		filters={"user": frappe.session.user},
		fields=["name", "title", "question", "frequency", "run_at", "weekday", "send_email", "enabled", "next_run", "last_run", "last_status"],
		order_by="creation asc",
	)
	return {"alerts": rows}


def delete_watch(ctx, args: dict) -> dict:
	name = args["alert_id"]
	if frappe.db.get_value(WATCH, name, "user") != frappe.session.user:
		raise frappe.DoesNotExistError("Alert not found.")
	frappe.delete_doc(WATCH, name, ignore_permissions=True, force=True)
	frappe.db.commit()
	return {"deleted": name}


# ---------- Messages to people (confirmed by the user) ----------


def resolve_recipients(to: list[str], channel: str) -> list[dict]:
	"""Each recipient as {user, email}. In-app needs a system user; email takes any address."""
	out, seen = [], set()
	for raw in to:
		value = str(raw).strip()
		if not value or value.lower() in seen:
			continue
		seen.add(value.lower())
		user = frappe.db.get_value("User", {"name": value, "enabled": 1}, ["name", "email"], as_dict=True) or frappe.db.get_value(
			"User", {"email": value, "enabled": 1}, ["name", "email"], as_dict=True
		)
		if not user:
			# Matching a full name is the common way people refer to colleagues.
			matches = frappe.get_all("User", filters={"full_name": value, "enabled": 1, "user_type": "System User"}, fields=["name", "email"], limit=2)
			user = matches[0] if len(matches) == 1 else None
		if user and user.name not in ("Guest", "Administrator"):
			out.append({"user": user.name, "email": user.email})
		elif channel != "in_app" and validate_email_address(value):
			out.append({"user": None, "email": value})
		else:
			raise frappe.ValidationError(f"No active user or valid email address matches {value!r}.")
	if channel == "in_app" and any(not r["user"] for r in out):
		raise frappe.ValidationError("In-app messages only reach users of this system.")
	return out


def send_notification(ctx, args: dict) -> dict:
	from .write import park_message

	if not app_settings.get().allow_messages:
		raise frappe.ValidationError("Sending messages is switched off in WALL-E Settings.")
	channel = args.get("channel") or "both"
	recipients = resolve_recipients(args["to"], channel)
	values = {
		"channel": channel,
		"recipients": recipients,
		"subject": args["subject"][:140],
		"message": args["message"][:5000],
	}
	return park_message(ctx, values, args.get("note") or "")


def deliver_message(values: dict) -> dict:
	"""Runs only from api.actions.confirm, as the user who clicked."""
	sender = frappe.session.user
	sent_app, sent_email = [], []
	channel = values["channel"]
	for r in values["recipients"]:
		if r["user"] and channel in ("in_app", "both"):
			frappe.get_doc(
				{
					"doctype": "Notification Log",
					"for_user": r["user"],
					"from_user": sender,
					"type": "Alert",
					"subject": values["subject"],
					"email_content": frappe.utils.markdown(values["message"]),
				}
			).insert(ignore_permissions=True)
			sent_app.append(r["user"])
	emails = [r["email"] for r in values["recipients"] if r["email"] and channel in ("email", "both")]
	if emails:
		frappe.sendmail(
			recipients=emails,
			subject=values["subject"],
			message=frappe.utils.markdown(values["message"]),
			reply_to=frappe.db.get_value("User", sender, "email"),
			now=False,
		)
		sent_email = emails
	return {"in_app": sent_app, "email": sent_email}


# ---------- Forecasts ----------

PERIODS = {"day": 7, "week": 52, "month": 12}  # season length for each period


def _bucket(day, period: str):
	day = getdate(day)
	if period == "day":
		return day
	if period == "week":
		return add_days(day, -day.weekday())
	return day.replace(day=1)


def _next_bucket(start, period: str):
	if period == "day":
		return add_days(start, 1)
	if period == "week":
		return add_days(start, 7)
	return (start.replace(day=28) + timedelta(days=4)).replace(day=1)


def holt_winters(values: list[float], season: int, horizon: int) -> tuple[list[float], float, str]:
	"""Additive Holt-Winters when there are two full seasons, Holt's trend otherwise.

	Returns (forecast, residual standard deviation, method). Small and dependency-free on purpose:
	hotel series are short, and a plain method that's easy to explain beats a fragile clever one.
	"""
	n = len(values)
	alpha, beta, gamma = 0.4, 0.1, 0.3
	if n >= 2 * season and season > 1:
		level = sum(values[:season]) / season
		trend = (sum(values[season : 2 * season]) - sum(values[:season])) / (season * season)
		seasonal = [values[i] - level for i in range(season)]
		errors = []
		for i in range(n):
			s = seasonal[i % season]
			predicted = level + trend + s
			if i >= season:
				errors.append(values[i] - predicted)
			last_level = level
			level = alpha * (values[i] - s) + (1 - alpha) * (level + trend)
			trend = beta * (level - last_level) + (1 - beta) * trend
			seasonal[i % season] = gamma * (values[i] - level) + (1 - gamma) * s
		forecast = [level + (h + 1) * trend + seasonal[(n + h) % season] for h in range(horizon)]
		method = f"Holt-Winters with a {season}-period season"
	else:
		level, trend = values[0], (values[1] - values[0]) if n > 1 else 0.0
		errors = []
		for i in range(1, n):
			predicted = level + trend
			errors.append(values[i] - predicted)
			last_level = level
			level = alpha * values[i] + (1 - alpha) * (level + trend)
			trend = beta * (level - last_level) + (1 - beta) * trend
		forecast = [level + (h + 1) * trend for h in range(horizon)]
		method = "Holt's linear trend (too little history for seasonality)"
	sd = math.sqrt(sum(e * e for e in errors) / len(errors)) if errors else 0.0
	return forecast, sd, method


def forecast(ctx, args: dict) -> dict:
	"""History comes from aggregate_records, so every permission and block-list check applies."""
	period = args["period"]
	horizon = args["horizon"]
	date_field = args["date_field"]
	meta = frappe.get_meta(args["doctype"]) if frappe.db.exists("DocType", args["doctype"]) else None
	df = meta.get_field(date_field) if meta else None
	if meta and (not df or df.fieldtype != "Date"):
		raise frappe.ValidationError(f"date_field must be a Date field of {args['doctype']}. Use describe_doctype to find one.")
	fn = args.get("fn") or "COUNT"
	field = args.get("field") or "name"
	history_days = {"day": 120, "week": 7 * 160, "month": 31 * 48}[period]
	since = add_days(getdate(), -history_days)
	filters = list(args.get("filters") or []) + [[date_field, ">=", str(since)], [date_field, "<=", str(getdate())]]
	result = read.aggregate_records(
		ctx,
		{"doctype": args["doctype"], "metrics": [{"fn": fn, "field": field, "as": "v"}], "group_by": [date_field], "filters": filters, "limit": 200 if period == "day" else 2000},
	)
	totals = {}
	for row in result["rows"]:
		if row.get(date_field):
			key = _bucket(row[date_field], period)
			totals[key] = totals.get(key, 0.0) + float(row.get("v") or 0)
	if not totals:
		return {"error": "No history in that range to forecast from."}
	current = _bucket(getdate(), period)
	start = min(totals)
	series, cursor = [], start
	while cursor < current:  # The current period isn't finished, so it isn't used to fit.
		series.append((cursor, totals.get(cursor, 0.0)))
		cursor = _next_bucket(cursor, period)
	if len(series) < 4:
		return {"error": "Fewer than 4 finished periods of history. Use a shorter period or wait for more data."}
	values = [v for _, v in series]
	predicted, sd, method = holt_winters(values, PERIODS[period], horizon)
	out, cursor = [], current
	floor = 0.0 if min(values) >= 0 else None
	for i, value in enumerate(predicted):
		spread = 1.28 * sd * math.sqrt(i + 1)  # About an 80% range, widening with distance.
		low, high = value - spread, value + spread
		if floor is not None:
			value, low = max(value, floor), max(low, floor)
		out.append({"period": str(cursor), "forecast": round(value, 2), "low": round(low, 2), "high": round(high, 2)})
		cursor = _next_bucket(cursor, period)
	return {
		"method": method,
		"history": [{"period": str(p), "value": round(v, 2)} for p, v in series[-36:]],
		"current_period_so_far": {"period": str(current), "value": round(totals.get(current, 0.0), 2)},
		"forecast": out,
		"note": "low and high give roughly an 80% range. This is a statistical projection from past data only. It doesn't know about bookings already made, events or prices.",
		"truncated": bool(result.get("has_more")),
	}
