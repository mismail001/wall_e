import frappe
from frappe.model.document import Document


class WALLEWatch(Document):
	def validate(self):
		from wall_e.tools.assist import TIME_RE, next_run

		if self.is_new() and not self.user:
			self.user = frappe.session.user
		self.run_at = (self.run_at or "08:00").strip()
		if not TIME_RE.match(self.run_at):
			frappe.throw("Time must be HH:MM, 24-hour, for example 08:30.")
		before = self.get_doc_before_save()
		schedule = ("frequency", "run_at", "weekday", "enabled")
		if not self.next_run or not before or any(before.get(f) != self.get(f) for f in schedule):
			self.next_run = next_run(self.frequency, self.run_at, self.weekday)
