import frappe
from frappe.utils import add_to_date, now_datetime

from .worker import ACTION, CONV, TURN, add_action_result

TURN_LIMIT_MINUTES = 25  # Longer than the 20-minute job timeout.
EXECUTING_LIMIT_MINUTES = 5
TOOL_LOG_DAYS = 90


def reap_stale() -> None:
	cutoff = add_to_date(now_datetime(), minutes=-TURN_LIMIT_MINUTES)
	for turn in frappe.get_all(TURN, filters={"status": ["in", ["Queued", "Running"]], "creation": ["<", cutoff]}, fields=["name", "conversation"]):
		frappe.db.set_value(TURN, turn.name, {"status": "Failed", "error_code": "timed_out", "finished_at": now_datetime()}, update_modified=False)
		if frappe.db.get_value(CONV, turn.conversation, "active_turn") == turn.name:
			frappe.db.set_value(CONV, turn.conversation, "active_turn", None, update_modified=False)
		frappe.db.commit()

	# A write that was claimed but never reported is NEVER re-run. It may have finished just
	# before the crash, so the message tells the user to check.
	cutoff = add_to_date(now_datetime(), minutes=-EXECUTING_LIMIT_MINUTES)
	for name in frappe.get_all(ACTION, filters={"status": "Executing", "decided_at": ["<", cutoff]}, pluck="name"):
		_close(name, "Failed", {"error": "The save was interrupted. Check whether the record exists before trying again."})

	for name in frappe.get_all(ACTION, filters={"status": "Pending", "expires_at": ["<", now_datetime()]}, pluck="name"):
		_close(name, "Expired", {})


def _close(name: str, status: str, result: dict) -> None:
	row = frappe.get_doc(ACTION, name, for_update=True)
	if frappe.db.get_value(CONV, row.conversation, "active_turn"):
		frappe.db.rollback()
		return  # A running turn is appending to the history. The next pass will handle this.
	row.db_set({"status": status, "result_json": frappe.as_json(result)})
	add_action_result(row, status, result)
	frappe.db.commit()


def purge_old_logs() -> None:
	frappe.db.delete("WALL-E Tool Log", {"creation": ["<", add_to_date(now_datetime(), days=-TOOL_LOG_DAYS)]})
	frappe.db.commit()
