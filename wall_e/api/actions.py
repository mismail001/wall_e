import json
import re

import frappe
from frappe import _
from frappe.model import table_fields
from frappe.utils import get_datetime, now_datetime

from ..access import require_access
from ..agent.worker import add_action_result, enqueue_followup
from ..policy import submit_refusal, write_refusal
from ..settings import WRITE_ALL, WRITE_DRAFTS
from ..tools.write import ATTACH_KEY, MASTERS_KEY, canonical_hash

DT = "WALL-E Pending Action"
CONV = "WALL-E Conversation"


def _writes_on() -> bool:
	return frappe.db.get_single_value("WALL-E Settings", "write_mode") in (WRITE_DRAFTS, WRITE_ALL)


def build_card(action: str) -> dict:
	"""Built on the server from the sealed row. The model can't change what the card shows."""
	row = frappe.get_doc(DT, action)
	if row.action_owner != frappe.session.user:
		raise frappe.DoesNotExistError("Action not found.")
	if row.tool == "send_notification":
		return _message_card(row)
	if row.tool == "submit_record":
		return _submit_card(row)
	meta = frappe.get_meta(row.target_doctype)
	values = json.loads(row.args_json)
	masters = values.pop(MASTERS_KEY, None) or []
	files = values.pop(ATTACH_KEY, None) or chat_uploads(row)
	current = {}
	if row.tool == "update_record" and row.status == "Pending":
		# The record may have been deleted, or access lost, since the card was made.
		# confirm refuses that case, so the card only needs to keep rendering.
		if frappe.db.exists(row.target_doctype, row.target_name):
			doc = frappe.get_doc(row.target_doctype, row.target_name)
			if doc.has_permission("read"):
				current = doc
	fields, tables = [], []
	for key, value in values.items():
		df = meta.get_field(key)
		label = _(df.label) if df and df.label else key
		if df and df.fieldtype in table_fields:
			child = frappe.get_meta(df.options)
			columns = sorted({c for r in value for c in r})
			tables.append(
				{
					"label": label,
					"columns": [_(child.get_field(c).label) if child.get_field(c) else c for c in columns],
					"rows": [[r.get(c, "") for c in columns] for r in value],
				}
			)
		else:
			entry = {"label": label, "value": value}
			if current:
				entry["current"] = current.get(key)
			fields.append(entry)
	# New master records, one table per DocType, shown before the document's own tables.
	by_doctype: dict[str, list[dict]] = {}
	for m in masters:
		by_doctype.setdefault(m["doctype"], []).append(m["values"])
	master_tables = []
	for doctype, rows in by_doctype.items():
		m_meta = frappe.get_meta(doctype)
		columns = sorted({c for r in rows for c in r})
		master_tables.append(
			{
				"label": _("New {0} records, created first").format(_(doctype)),
				"columns": [_(m_meta.get_field(c).label) if m_meta.get_field(c) else c for c in columns],
				"rows": [[r.get(c, "") for c in columns] for r in rows],
			}
		)
	tables = master_tables + tables
	if files:
		fields.append({"label": _("Attach files"), "value": ", ".join(f["file_name"] for f in files)})
	return {
		"action": row.name,
		"status": row.status,
		"tool": row.tool,
		"doctype": row.target_doctype,
		"name": row.target_name,
		"is_update": row.tool == "update_record",
		"is_live": not meta.is_submittable,
		"fields": fields,
		"tables": tables,
		"note": row.note,
		"card_hash": row.card_hash,
		"result": json.loads(row.result_json) if row.result_json else None,
		"expires_at": str(row.expires_at),
	}


# Shown on a submit card when the DocType has them, besides its required, list-view and bold fields.
SUBMIT_KEY_FIELDS = (
	"posting_date", "bill_no", "bill_date", "due_date", "currency", "is_paid", "mode_of_payment", "cash_bank_account",
	"paid_amount", "credit_to", "debit_to", "total", "total_taxes_and_charges", "grand_total", "rounded_total",
	"outstanding_amount", "remarks",
)
SKIP_ON_CARD = {"naming_series", "company", "amended_from", "title", "payment_schedule"}


def _submit_card(row) -> dict:
	"""The document as it is now, so the user sees exactly what will be posted.

	Not sealed by the hash: confirm refuses if the record changed after the card was made.
	"""
	from ..tools._fields import readable_fields

	meta = frappe.get_meta(row.target_doctype)
	fields, tables = [], []
	if frappe.db.exists(row.target_doctype, row.target_name):
		doc = frappe.get_doc(row.target_doctype, row.target_name)
		if doc.has_permission("read"):
			readable = readable_fields(row.target_doctype)
			wanted = [meta.title_field] + [
				df.fieldname
				for df in meta.fields
				if df.fieldname in SUBMIT_KEY_FIELDS or (df.fieldtype not in table_fields and (df.reqd or df.in_list_view or df.bold))
			]
			seen, shown = set(), set()
			for key in wanted:
				df = meta.get_field(key) if key else None
				if not df or key in seen or key in SKIP_ON_CARD or key not in readable or df.fieldtype in table_fields:
					continue
				seen.add(key)
				if doc.get(key) in (None, "") or (df.fieldtype == "Check" and key != "is_paid" and not doc.get(key)):
					continue
				if df.fieldtype == "Check":
					value = _("Yes") if doc.get(key) else _("No")
				else:
					value = doc.get_formatted(key)
					if df.fieldtype in ("Data", "Link", "Dynamic Link") and value in shown:
						continue  # supplier and supplier_name, for example, usually say the same thing
					shown.add(value)
				fields.append({"label": _(df.label), "value": value})
			for df in meta.get_table_fields():
				rows = doc.get(df.fieldname) or []
				if not rows or df.fieldname not in readable or df.fieldname in SKIP_ON_CARD:
					continue
				child = frappe.get_meta(df.options)
				keys = [c.fieldname for c in child.fields if c.in_list_view and c.fieldtype not in table_fields]
				keys += [k for k in ("expense_account", "income_account", "account_head", "cost_center") if child.get_field(k) and k not in keys]
				tables.append(
					{
						"label": _(df.label),
						"columns": [_(child.get_field(k).label) for k in keys],
						"rows": [[r.get_formatted(k) for k in keys] for r in rows],
					}
				)
	return {
		"action": row.name,
		"status": row.status,
		"tool": row.tool,
		"doctype": row.target_doctype,
		"name": row.target_name,
		"is_update": False,
		"is_live": True,
		"title": _("Submit {0} {1}").format(_(row.target_doctype), row.target_name),
		"warn": _("Submitting posts this document and makes it final. To undo it, someone must cancel it in the system."),
		"fields": fields,
		"tables": tables,
		"note": row.note,
		"card_hash": row.card_hash,
		"result": json.loads(row.result_json) if row.result_json else None,
		"expires_at": str(row.expires_at),
	}


def _message_card(row) -> dict:
	values = json.loads(row.args_json)
	channel = {"in_app": _("In-app notification"), "email": _("Email"), "both": _("In-app notification and email")}[values["channel"]]
	to = ", ".join(r["user"] or r["email"] for r in values["recipients"])
	return {
		"action": row.name,
		"status": row.status,
		"tool": row.tool,
		"doctype": row.target_doctype,
		"name": None,
		"is_update": False,
		"is_live": True,
		"title": _("Send a message"),
		"warn": _("Nothing is sent until you confirm. It goes out from your account."),
		"fields": [
			{"label": _("To"), "value": to},
			{"label": _("How"), "value": channel},
			{"label": _("Subject"), "value": values["subject"]},
			{"label": _("Message"), "value": values["message"]},
		],
		"tables": [],
		"note": row.note,
		"card_hash": row.card_hash,
		"result": json.loads(row.result_json) if row.result_json else None,
		"expires_at": str(row.expires_at),
	}


FILE_REF = re.compile(r"- file_id: ([A-Za-z0-9]+) \(")


def chat_uploads(row) -> list[dict]:
	"""Files the user uploaded in this chat, for a new record whose card didn't name any.

	A record entered from a photo or PDF should keep it, whether or not the model remembered to
	pass attach_files. Taken from the latest user message before the card that carried uploads,
	and only the user's own files. Shown on the card, so the user sees it before confirming.
	"""
	if row.tool != "create_record":
		return []
	messages = frappe.get_all(
		"WALL-E Message",
		filters={"conversation": row.conversation, "role": "user", "creation": ["<=", row.creation], "content_json": ["like", "%- file_id: %"]},
		fields=["content_json"],
		order_by="seq desc",
		limit=1,
	)
	out = []
	for file_id in FILE_REF.findall(messages[0].content_json) if messages else []:
		f = frappe.db.get_value("File", file_id, ["owner", "file_name", "is_folder"], as_dict=True)
		if f and not f.is_folder and f.owner == row.action_owner and file_id not in {x["file_id"] for x in out}:
			out.append({"file_id": file_id, "file_name": f.file_name})
	return out


def attach_file(file_id: str, doc) -> str:
	"""A new File row pointing at the same stored file, as the desk does when copying attachments.

	The upload stays where it is, so the same file can go on more than one record.
	"""
	src = frappe.get_doc("File", file_id)
	if src.owner != frappe.session.user:
		raise frappe.PermissionError("Attachment not found.")
	existing = frappe.db.get_value(
		"File", {"file_url": src.file_url, "attached_to_doctype": doc.doctype, "attached_to_name": doc.name}, "file_name"
	)
	if existing:
		return existing
	f = frappe.get_doc(
		{
			"doctype": "File",
			"file_url": src.file_url,
			"file_name": src.file_name,
			"is_private": src.is_private,
			"attached_to_doctype": doc.doctype,
			"attached_to_name": doc.name,
		}
	).insert()
	return f.file_name


@frappe.whitelist()
def get_card(action: str) -> dict:
	require_access()
	return build_card(action)


def _close(row, status: str, result: dict) -> dict:
	row.db_set({"status": status, "result_json": json.dumps(result)})
	add_action_result(row, status, result)
	frappe.db.commit()
	return {"status": status, **result}


@frappe.whitelist(methods=["POST"])
def confirm(action: str, card_hash: str) -> dict:
	require_access()

	# 1. Lock the row so a double click or a second tab cannot pass this point twice.
	row = frappe.get_doc(DT, action, for_update=True)
	if row.action_owner != frappe.session.user:
		raise frappe.DoesNotExistError("Action not found.")
	if row.status != "Pending":
		return {"status": row.status}
	if frappe.db.get_value(CONV, row.conversation, "active_turn"):
		# A running turn is still appending to the history. Adding the result now could land
		# between a tool call and its tool result, which the API rejects.
		return {"status": "Pending", "retry": True}
	is_message = row.tool == "send_notification"
	if is_message:
		if not frappe.db.get_single_value("WALL-E Settings", "allow_messages"):
			raise frappe.ValidationError("Sending messages is switched off on this site.")
	elif not _writes_on():
		raise frappe.ValidationError("Writing is switched off on this site.")

	values = json.loads(row.args_json)

	# 2. The stored call must match the card the person actually saw.
	expected = canonical_hash(row.tool, row.target_doctype, row.target_name, values)
	if card_hash != expected or row.card_hash != expected:
		return _close(row, "Failed", {"error": "card_mismatch"})

	# 3. Refuse an expired card, a target that's no longer allowed, or a record that changed.
	if get_datetime(row.expires_at) < now_datetime():
		return _close(row, "Expired", {})
	masters = values.pop(MASTERS_KEY, None) or []
	files = values.pop(ATTACH_KEY, None) or chat_uploads(row)
	if is_message:
		refusal = None
	elif row.tool == "submit_record":
		refusal = submit_refusal(row.target_doctype)
	else:
		refusal = write_refusal(row.target_doctype, is_update=row.tool == "update_record")
	for m in masters:
		refusal = refusal or write_refusal(m["doctype"])
	if refusal:
		return _close(row, "Failed", {"error": refusal})
	if row.tool in ("update_record", "submit_record"):
		current = frappe.db.get_value(row.target_doctype, row.target_name, ["modified", "docstatus"], as_dict=True)
		if (
			not current
			or (frappe.get_meta(row.target_doctype).is_submittable and current.docstatus != 0 and (values or not files))
			or get_datetime(current.modified) != get_datetime(row.target_modified)
		):
			return _close(row, "Stale", {"error": "record_changed"})

	# 4. Claim and commit BEFORE writing. A crash after this point leaves the row in Executing,
	#    and the janitor marks it Failed. It is never run a second time.
	row.db_set({"status": "Executing", "decided_at": now_datetime()}, commit=True)

	# 5. Write as the person who clicked. No ignore_permissions and no ignore_mandatory.
	if is_message:
		from ..tools.assist import deliver_message

		try:
			sent = deliver_message(values)
			frappe.db.commit()
		except Exception as e:
			frappe.db.rollback()
			message = frappe.utils.strip_html_tags(str(e))[:1000]
			frappe.clear_messages()
			result = _close(row, "Failed", {"error": message})
			enqueue_followup(row)
			return result
		result = _close(row, "Succeeded", {"name": "", "sent": sent})
		enqueue_followup(row)
		return result

	created = []
	try:
		if row.tool == "create_record":
			# Masters first, as the same user and in the same transaction, so a failure anywhere
			# leaves nothing behind.
			for m in masters:
				created.append({"doctype": m["doctype"], "name": frappe.get_doc({"doctype": m["doctype"], **m["values"]}).insert().name})
			doc = frappe.get_doc({"doctype": row.target_doctype, **values}).insert()
		elif row.tool == "submit_record":
			doc = frappe.get_doc(row.target_doctype, row.target_name)
			doc.submit()  # Frappe checks the submit permission and runs all validation, as in the desk.
		else:
			doc = frappe.get_doc(row.target_doctype, row.target_name)
			doc.check_permission("write")
			if values:
				doc.update(values)
				doc.save()
		attached = [attach_file(f["file_id"], doc) for f in files]
		frappe.db.commit()
	except Exception as e:
		frappe.db.rollback()
		message = frappe.utils.strip_html_tags(str(e))[:1000]
		frappe.clear_messages()
		result = _close(row, "Failed", {"error": message})
		enqueue_followup(row)
		return result

	row.db_set("target_name", doc.name)
	result = _close(
		row,
		"Succeeded",
		{"name": doc.name, **({"masters": created} if created else {}), **({"attached": attached} if attached else {})},
	)
	enqueue_followup(row)
	return result


@frappe.whitelist(methods=["POST"])
def reject(action: str) -> dict:
	require_access()
	row = frappe.get_doc(DT, action, for_update=True)
	if row.action_owner != frappe.session.user:
		raise frappe.DoesNotExistError("Action not found.")
	if row.status != "Pending":
		return {"status": row.status}
	if frappe.db.get_value(CONV, row.conversation, "active_turn"):
		return {"status": "Pending", "retry": True}
	return _close(row, "Rejected", {})
