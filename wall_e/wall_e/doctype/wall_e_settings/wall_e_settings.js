frappe.ui.form.on("WALL-E Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Test Connection"), async () => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Save first, so the test uses these settings."));
				return;
			}
			const { message } = await frappe.call({
				method: "wall_e.api.admin.test_connection",
				freeze: true,
				freeze_message: __("Calling the model..."),
			});
			if (message.ok) {
				frappe.show_alert({ message: __("Connected to the model."), indicator: "green" });
			} else {
				frappe.msgprint({ title: __("Connection failed"), indicator: "red", message: frappe.utils.escape_html(message.error_code) });
			}
		});
	},
});
