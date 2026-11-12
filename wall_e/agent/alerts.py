"""Alerts: WALL-E checks something on a schedule and speaks up only when it needs attention.

Each check is an ordinary chat turn, run as the user who set the alert up, so it sees exactly
what they see and goes through the same permission and block-list checks. A check that finds
nothing is deleted. One that finds something stays as a chat the user can open and continue.
"""
import frappe
from frappe.utils import cint, get_datetime, now_datetime

from .. import settings as app_settings
from ..access import ROLE
from ..tools.assist import WATCH, next_run

CONV = "WALL-E Conversation"
MSG = "WALL-E Message"
NOTHING = "NOTHING_TO_REPORT"
ALERT_EVENT = "wall_e:alert"
MAX_PER_RUN = 20


def run_due() -> None:
	"""Scheduler, every 5 minutes. Starts each due alert as its owner."""
	cfg = app_settings.get()
	if not cfg.enabled or not cfg.alerts_enabled:
		return
	due = frappe.get_all(
		WATCH,
		filters={"enabled": 1, "next_run": ["<=", now_datetime()]},
		fields=["name"],
		order_by="next_run asc",
		limit_page_length=MAX_PER_RUN,
	)
	original = frappe.session.user
	for row in due:
		try:
			_start(row.name)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="WALL-E: alert couldn't start", message=frappe.get_traceback())
		finally:
			frappe.set_user(original)


def _skip(watch, status: str) -> None:
	watch.db_set({"next_run": next_run(watch.frequency, watch.run_at, watch.weekday), "last_status": status}, commit=True)


def _start(name: str) -> None:
	from ..api.chat import monthly_tokens
	from ..agent.prompt import PROMPT_VERSION
	from .worker import build_user_content, save_message, start_turn

	watch = frappe.get_doc(WATCH, name, for_update=True)
	if not watch.enabled or get_datetime(watch.next_run) > now_datetime():
		return
	user = watch.user
	enabled = frappe.db.get_value("User", user, "enabled")
	if not enabled or ROLE not in frappe.get_roles(user):
		watch.db_set({"enabled": 0, "last_status": "Paused: the user can no longer use WALL-E"}, commit=True)
		return
	cap = cint(app_settings.get().monthly_token_cap_per_user)
	if cap and monthly_tokens(user) >= cap:
		return _skip(watch, "Skipped: monthly limit reached")
	if watch.last_conversation and frappe.db.get_value(CONV, watch.last_conversation, "active_turn"):
		return _skip(watch, "Skipped: the last check is still running")

	# The job is enqueued as the current user, and the worker refuses to run a turn as anyone else.
	frappe.set_user(user)
	conv = frappe.get_doc(
		{
			"doctype": CONV,
			"title": f"⏰ {watch.title}"[:120],
			"user": user,
			"prompt_version": PROMPT_VERSION,
			"last_seq": 0,
			"last_activity": now_datetime(),
			"web_search": 1 if app_settings.get().allow_web_search else 0,
			"watch": watch.name,
		}
	).insert(ignore_permissions=True)
	save_message(conv.name, None, "user", build_user_content(watch.question, first=True, watch=watch.name), display_text=watch.question, commit=False)
	start_turn(conv.name)
	watch.db_set(
		{
			"last_run": now_datetime(),
			"next_run": next_run(watch.frequency, watch.run_at, watch.weekday),
			"last_status": "Checking",
			"last_conversation": conv.name,
		}
	)
	frappe.db.commit()


def _answer(conversation: str) -> str:
	rows = frappe.get_all(
		MSG,
		filters={"conversation": conversation, "role": "assistant", "display_text": ["is", "set"]},
		fields=["display_text"],
		order_by="seq desc",
		limit_page_length=1,
	)
	return (rows[0].display_text if rows else "").strip()


def deliver(watch_name: str, turn_row) -> None:
	"""Runs in the turn's job, as the user, once the check has finished."""
	if not frappe.db.exists(WATCH, watch_name):
		return
	watch = frappe.get_doc(WATCH, watch_name)
	conversation = turn_row.conversation
	text = _answer(conversation)
	if not text or text.startswith(NOTHING) or text == NOTHING:
		# Nothing to say, so nothing to keep. The turn row stays, for usage totals.
		frappe.db.delete(MSG, {"conversation": conversation})
		frappe.delete_doc(CONV, conversation, ignore_permissions=True, force=True)
		watch.db_set({"last_status": "Nothing to report", "last_conversation": None}, commit=True)
		return
	link = f"/app/wall-e?chat={conversation}"
	frappe.get_doc(
		{
			"doctype": "Notification Log",
			"for_user": watch.user,
			"type": "Alert",
			"subject": f"WALL-E: {watch.title}",
			"email_content": frappe.utils.markdown(text[:4000]),
			"link": link,
		}
	).insert(ignore_permissions=True)
	if watch.send_email:
		email = frappe.db.get_value("User", watch.user, "email")
		if email:
			body = frappe.utils.markdown(text[:8000]) + f'<p><a href="{frappe.utils.get_url(link)}">Open in WALL-E</a></p>'
			frappe.sendmail(recipients=[email], subject=f"WALL-E: {watch.title}", message=body, now=False)
	watch.db_set({"last_status": "Alerted"})
	frappe.db.commit()
	# An open desk tab shows it at once, and reads it aloud in hands-free mode.
	frappe.publish_realtime(
		ALERT_EVENT, {"title": watch.title, "text": text[:2000], "conversation": conversation}, user=watch.user
	)


def record_failure(watch_name: str, code: str) -> None:
	if frappe.db.exists(WATCH, watch_name):
		frappe.db.set_value(WATCH, watch_name, "last_status", f"Failed: {code}"[:140], update_modified=False)
		frappe.db.commit()
