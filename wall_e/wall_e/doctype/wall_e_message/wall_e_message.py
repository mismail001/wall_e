import frappe
from frappe.model.document import Document


class WALLEMessage(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique("WALL-E Message", ["conversation", "seq"], constraint_name="unique_conversation_seq")
	frappe.db.add_unique("WALL-E Message", ["conversation", "client_request_id"], constraint_name="unique_conversation_request")
