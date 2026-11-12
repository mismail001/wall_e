import frappe

DT = "WALL-E Settings"
WRITE_OFF = "Off"
WRITE_DRAFTS = "Submittable drafts only"
WRITE_ALL = "All records"


def get():
	return frappe.get_cached_doc(DT)
