"""Write tools only park a sealed card. No document is touched and no controller code runs.

The one place a write happens is api.actions.confirm, reached only by the user's browser POST.
"""
import hashlib
import json

import frappe
from frappe.utils import add_to_date, now_datetime

from .. import settings as app_settings
from ..policy import NOT_FOUND, submit_refusal, write_refusal
from ._fields import clean_write_values


def canonical_hash(tool: str, doctype: str, name: str | None, values: dict) -> str:
	body = json.dumps(
		{"tool": tool, "doctype": doctype, "name": name, "values": values},
		sort_keys=True,
		separators=(",", ":"),
		default=str,
	)
	return hashlib.sha256(body.encode()).hexdigest()


MASTERS_KEY = "__masters__"  # Sealed into args_json beside the document's values, so the card hash covers it.
ATTACH_KEY = "__attach__"  # Files to attach to the saved record, sealed the same way.
MAX_ATTACH = 5
MESSAGE_TARGET = "Notification Log"  # A card needs a DocType. Messages use this one for their label only.


def _park(ctx, tool: str, doctype: str, name: str | None, values: dict, note: str, clean: dict | None = None) -> dict:
	if frappe.db.exists(
		"WALL-E Pending Action",
		{"conversation": ctx.conversation, "status": ["in", ["Pending", "Executing"]]},
	):
		raise frappe.ValidationError("Another action is waiting for the user. Wait for that decision.")

	if clean is None:
		clean = clean_write_values(doctype, values)
	row = frappe.get_doc(
		{
			"doctype": "WALL-E Pending Action",
			"conversation": ctx.conversation,
			"turn": ctx.turn,
			"tool_use_id": ctx.tool_use_id,
			"action_owner": frappe.session.user,
			"status": "Pending",
			"tool": tool,
			"target_doctype": doctype,
			"target_name": name,
			"target_modified": frappe.db.get_value(doctype, name, "modified") if name else None,
			"args_json": json.dumps(clean, sort_keys=True, default=str, ensure_ascii=False),
			"card_hash": canonical_hash(tool, doctype, name, clean),
			"note": note,
			"expires_at": add_to_date(now_datetime(), hours=app_settings.get().action_expiry_hours or 24),
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	ctx.publish("action_pending", {"action": row.name})
	# The model gets no token or row name it could use to approve this.
	return {
		"status": "pending_confirmation",
		"summary": f"{tool} on {doctype} is waiting for the user. Nothing has changed yet.",
	}


def park_message(ctx, values: dict, note: str) -> dict:
	"""Recipients, subject and text are sealed into the card, exactly as the user will see them."""
	_park(ctx, "send_notification", MESSAGE_TARGET, None, values, note, clean=values)
	return {"status": "pending_confirmation", "summary": "The message is waiting for the user to confirm. Nothing has been sent yet."}


def _check_create(doctype: str) -> None:
	if not frappe.db.exists("DocType", doctype):
		raise frappe.DoesNotExistError(NOT_FOUND)
	refusal = write_refusal(doctype)
	if refusal:
		raise (frappe.PermissionError if refusal == NOT_FOUND else frappe.ValidationError)(refusal)
	if not frappe.has_permission(doctype, "create"):
		raise frappe.PermissionError(NOT_FOUND)


def _existing_name(doctype: str, values: dict) -> str | None:
	"""The name a new master would take, when that can be known before insert and is already used."""
	meta = frappe.get_meta(doctype)
	autoname = (meta.autoname or "").strip()
	key = autoname[len("field:") :].strip() if autoname.startswith("field:") else ("item_code" if doctype == "Item" else None)
	if key and values.get(key) and frappe.db.exists(doctype, values[key]):
		return values[key]
	# A record with the same title (supplier_name, customer_name, item_name...) is almost always the same one.
	for field in {meta.title_field, frappe.scrub(doctype) + "_name"}:
		if field and values.get(field) and meta.get_field(field):
			found = frappe.db.get_value(doctype, {field: values[field]}, "name")
			if found:
				return found
	return None


def clean_masters(masters: list) -> list[dict]:
	out = []
	for m in masters:
		doctype = m["doctype"]
		_check_create(doctype)
		meta = frappe.get_meta(doctype)
		if meta.istable or meta.issingle or meta.is_submittable:
			raise frappe.ValidationError(f"{doctype} can't go in masters. Only plain master records can.")
		values = clean_write_values(doctype, m["values"])
		existing = _existing_name(doctype, values)
		if existing:
			raise frappe.ValidationError(f"{doctype} {existing!r} already exists. Link to it instead of creating it.")
		out.append({"doctype": doctype, "values": values})
	return out


def clean_attachments(ctx, file_ids: list) -> list[dict]:
	"""Only files this user uploaded into this conversation, so a file_id can't reach anyone else's upload."""
	if len(file_ids) > MAX_ATTACH:
		raise frappe.ValidationError(f"Attach up to {MAX_ATTACH} files.")
	out, seen = [], set()
	for file_id in file_ids:
		file_id = str(file_id)
		if file_id in seen:
			continue
		seen.add(file_id)
		row = frappe.db.get_value("File", file_id, ["owner", "file_name", "is_folder"], as_dict=True)
		in_chat = frappe.db.exists(
			"WALL-E Message", {"conversation": ctx.conversation, "role": "user", "content_json": ["like", f"%file_id: {file_id} %"]}
		)
		if not row or row.is_folder or row.owner != frappe.session.user or not in_chat:
			raise frappe.ValidationError(f"Unknown file_id {file_id!r}. Use a file_id from an <attachments> block in this chat.")
		out.append({"file_id": file_id, "file_name": row.file_name})
	return out


def create_record(ctx, args: dict) -> dict:
	doctype = args["doctype"]
	_check_create(doctype)
	clean = clean_write_values(doctype, args["values"])
	if args.get("masters"):
		clean[MASTERS_KEY] = clean_masters(args["masters"])
	if args.get("attach_files"):
		clean[ATTACH_KEY] = clean_attachments(ctx, args["attach_files"])
	return _park(ctx, "create_record", doctype, None, args["values"], args["note"], clean=clean)


def submit_record(ctx, args: dict) -> dict:
	doctype, name = args["doctype"], args["name"]
	if not frappe.db.exists("DocType", doctype):
		raise frappe.DoesNotExistError(NOT_FOUND)
	refusal = submit_refusal(doctype)
	if refusal:
		raise (frappe.PermissionError if refusal == NOT_FOUND else frappe.ValidationError)(refusal)
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	if not frappe.has_permission(doctype, "submit", doc=doc):
		raise frappe.ValidationError("The user doesn't have permission to submit this document.")
	if doc.docstatus != 0:
		raise frappe.ValidationError("Only a draft can be submitted. This one is already submitted or cancelled.")
	return _park(ctx, "submit_record", doctype, doc.name, {}, args["note"], clean={})


def update_record(ctx, args: dict) -> dict:
	doctype, name = args["doctype"], args["name"]
	if not frappe.db.exists("DocType", doctype):
		raise frappe.DoesNotExistError(NOT_FOUND)
	refusal = write_refusal(doctype, is_update=True)
	if refusal:
		raise (frappe.PermissionError if refusal == NOT_FOUND else frappe.ValidationError)(refusal)
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("write")
	files = clean_attachments(ctx, args["attach_files"]) if args.get("attach_files") else []
	# Attaching a file to a submitted record is allowed, as in the desk. Changing its values isn't.
	if frappe.get_meta(doctype).is_submittable and doc.docstatus != 0 and (args["values"] or not files):
		raise frappe.ValidationError("Only drafts can be changed. This document is submitted or cancelled. Files can still be attached with empty values.")
	clean = clean_write_values(doctype, args["values"])
	if files:
		clean[ATTACH_KEY] = files
	return _park(ctx, "update_record", doctype, doc.name, args["values"], args["note"], clean=clean)
