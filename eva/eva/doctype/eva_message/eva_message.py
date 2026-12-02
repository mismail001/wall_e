import frappe
from frappe.model.document import Document


class EVAMessage(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique("EVA Message", ["conversation", "seq"], constraint_name="unique_conversation_seq")
	frappe.db.add_unique("EVA Message", ["conversation", "client_request_id"], constraint_name="unique_conversation_request")
