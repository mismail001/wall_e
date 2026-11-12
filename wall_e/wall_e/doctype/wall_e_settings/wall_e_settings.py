import frappe
from frappe.model.document import Document
from wall_e.policy import validate_admin_lists


class WALLESettings(Document):
	def validate(self):
		validate_admin_lists(self)
