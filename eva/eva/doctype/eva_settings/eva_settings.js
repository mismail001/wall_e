const EVA_SETTINGS_ERRORS = {
	no_api_key: "No API key is saved for this provider. Paste it into its field in the API Keys section, save, then try again.",
	no_model: "No model is set. Click Choose Model.",
	bad_api_key: "The provider rejected the API key.",
	no_credit: "The provider account is out of credit or over its quota.",
	model_not_found: "The provider doesn't know this model, or your key can't use it. Click Choose Model.",
	model_not_allowed: "Your key isn't allowed to use this model.",
	rate_limited: "The provider is rate limiting requests. Try again shortly.",
	connection_error: "Couldn't reach the provider. Check the Base URL and the server's internet access.",
	bad_request: "The provider rejected the request. The Error Log has the details.",
	internal_error: "Something went wrong. The Error Log has the details.",
};

const EVA_KEY_LIKE = /^(sk-|sk_|xai-|gsk_|AIza|ghp_|Bearer\s)|^[A-Za-z0-9_\-]{60,}$/;

function eva_guard_key(value, clear) {
	if (!value || !EVA_KEY_LIKE.test(String(value).trim())) return;
	clear();
	frappe.msgprint({
		title: __("API key in the wrong field"),
		indicator: "red",
		message: __("That looks like an API key, not a model ID, so it was removed. Paste keys into the API Keys section, where they're stored encrypted. The model fills in by itself once the key is saved.")
			+ "<br><br>" + __("If this key was shared anywhere by mistake, revoke it with the provider and create a new one."),
	});
}

frappe.ui.form.on("EVA Chat Model", {
	async provider(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.provider) return;
		frappe.model.set_value(cdt, cdn, "model", "");
		const found = await eva_suggest(row.provider);
		if (found && locals[cdt][cdn] && locals[cdt][cdn].provider === row.provider) {
			await frappe.model.set_value(cdt, cdn, { model: found.model, label: found.label });
		}
	},
	model(frm, cdt, cdn) {
		eva_guard_key(locals[cdt][cdn].model, () => frappe.model.set_value(cdt, cdn, "model", ""));
	},
	label(frm, cdt, cdn) {
		eva_guard_key(locals[cdt][cdn].label, () => frappe.model.set_value(cdt, cdn, "label", ""));
	},
});

// Model IDs each provider uses, to spot a model left over from another provider.
const EVA_MODEL_SHAPES = {
	Anthropic: /^claude/i,
	OpenAI: /^(gpt|o\d|chatgpt)/i,
	"Google Gemini": /^(models\/)?gemini/i,
	DeepSeek: /^deepseek/i,
	Mistral: /^(mistral|codestral|magistral|ministral|pixtral|devstral|open-)/i,
	"xAI Grok": /^grok/i,
};

function eva_model_mismatch(frm) {
	const shape = EVA_MODEL_SHAPES[frm.doc.provider];
	return Boolean(frm.doc.model && shape && !shape.test(frm.doc.model));
}

/* Asks the provider for its models and returns a good one, or null with the reason shown. */
async function eva_suggest(provider, quiet) {
	const { message } = await frappe.call({
		method: "eva.api.admin.suggest_model",
		args: { provider },
		freeze: !quiet,
		freeze_message: __("Finding a {0} model...", [provider]),
	});
	if (message.ok) return message;
	if (message.error_code === "no_api_key") {
		frappe.show_alert({ message: __("Paste the {0} key in the API Keys section and save. The model then fills in by itself.", [provider]), indicator: "orange" }, 8);
	} else if (message.error_code === "no_models") {
		frappe.show_alert({ message: __("{0} listed no chat models for this key. Type a model ID instead.", [provider]), indicator: "orange" }, 8);
	} else {
		frappe.msgprint({ title: __("Couldn't get {0}'s models", [provider]), indicator: "red", message: eva_settings_error(message.error_code) });
	}
	return null;
}

async function eva_autofill(frm, save) {
	const provider = frm.doc.provider;
	const found = await eva_suggest(provider);
	if (!found || frm.doc.provider !== provider) return;
	await frm.set_value("model", found.model);
	if (save) await frm.save();
	frappe.show_alert({
		message: save
			? __("EVA now uses {0}. Choose Model shows the others.", [found.label])
			: __("Model set to {0}. Save to use it, or click Choose Model for another.", [found.label]),
		indicator: "green",
	}, 7);
}

function eva_settings_error(code) {
	return __(EVA_SETTINGS_ERRORS[code] || "The provider returned an error ({0}).", [code]);
}

frappe.ui.form.on("EVA Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Choose Model"), () => eva_choose_model(frm));
		frm.add_custom_button(__("Test Connection"), async () => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Save first, so the test uses these settings."));
				return;
			}
			const { message } = await frappe.call({
				method: "eva.api.admin.test_connection",
				freeze: true,
				freeze_message: __("Calling the model..."),
			});
			if (message.ok) {
				frappe.show_alert({ message: __("Connected to {0} on {1}.", [message.model, message.provider]), indicator: "green" });
			} else {
				frappe.msgprint({ title: __("Connection failed"), indicator: "red", message: eva_settings_error(message.error_code) });
			}
		});
		if (eva_model_mismatch(frm) && !frm.is_dirty()) {
			frm.dashboard.set_headline_alert(
				`<div class="d-flex align-items-center justify-content-between" style="gap: 10px;">
					<span>${__("The model {0} isn't a {1} model, so chats will fail.", [`<b>${frappe.utils.escape_html(frm.doc.model)}</b>`, frappe.utils.escape_html(frm.doc.provider)])}</span>
					<button class="btn btn-xs btn-primary eva-fix-model">${__("Fill in a {0} model", [frappe.utils.escape_html(frm.doc.provider)])}</button>
				</div>`,
				"red"
			);
			frm.dashboard.$wrapper.find(".eva-fix-model").on("click", () => eva_autofill(frm, true));
		} else {
			frm.dashboard.clear_headline();
		}
	},

	provider(frm) {
		// A model ID belongs to one provider. Fill in one that belongs to the new provider instead.
		if (frm.doc.provider === frm.__eva_saved_provider && frm.doc.model) return;
		frm.set_value("model", "");
		eva_autofill(frm, false);
	},

	model(frm) {
		eva_guard_key(frm.doc.model, () => frm.set_value("model", ""));
	},

	onload_post_render(frm) {
		frm.__eva_saved_provider = frm.doc.provider;
	},

	after_save(frm) {
		frm.__eva_saved_provider = frm.doc.provider;
		// A key was just saved for a provider with no model yet: fill one in now.
		if (!frm.doc.model) eva_autofill(frm, true);
	},
});

async function eva_choose_model(frm) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save first, so the list uses the saved keys."));
		return;
	}
	const providers = frappe.meta.get_docfield("EVA Settings", "provider").options.split("\n").filter(Boolean);
	const dialog = new frappe.ui.Dialog({
		title: __("Choose Model"),
		fields: [
			{ fieldname: "provider", fieldtype: "Select", label: __("Provider"), options: providers, default: frm.doc.provider,
				description: __("Its API key must be saved in these settings.") },
			{ fieldname: "search", fieldtype: "Data", label: __("Filter") },
			{ fieldname: "list", fieldtype: "HTML" },
		],
	});
	const $list = $('<div class="eva-model-list" style="max-height: 360px; overflow-y: auto; margin-top: 4px;"></div>');
	dialog.fields_dict.list.$wrapper.append($list);
	let models = [];
	let provider = frm.doc.provider;

	const inChatList = (id) => (frm.doc.chat_models || []).some((r) => r.provider === provider && r.model === id);
	const isDefault = (id) => frm.doc.provider === provider && frm.doc.model === id;

	const render = () => {
		const term = (dialog.get_value("search") || "").toLowerCase();
		const shown = models.filter((m) => !term || m.id.toLowerCase().includes(term) || m.label.toLowerCase().includes(term));
		$list.empty();
		for (const m of shown) {
			const $row = $('<div style="display: flex; align-items: center; gap: 6px; padding: 5px 0; border-bottom: 1px solid var(--border-color);"></div>');
			const $name = $('<div style="flex: 1; min-width: 0; overflow-wrap: anywhere;"></div>').text(m.label);
			if (m.label !== m.id) $name.append($('<div class="text-muted small"></div>').text(m.id));
			$row.append($name);
			const $def = $('<button type="button" class="btn btn-xs"></button>');
			if (isDefault(m.id)) $def.addClass("btn-primary").text(__("Default")).prop("disabled", true);
			else $def.addClass("btn-default").text(__("Use as default"));
			$def.on("click", async () => {
				dialog.hide();
				frm.__eva_saved_provider = provider; // so the provider handler doesn't clear the model being set
				await frm.set_value({ provider, model: m.id });
				await frm.save();
				frappe.show_alert({ message: __("{0} is now the default. Click Test Connection to check it.", [m.id]), indicator: "green" }, 6);
			});
			const $add = $('<button type="button" class="btn btn-default btn-xs"></button>');
			if (inChatList(m.id) || isDefault(m.id)) $add.text(__("In chat list")).prop("disabled", true);
			else $add.text(__("Add to chat list"));
			$add.on("click", async () => {
				frm.add_child("chat_models", { label: m.label, provider, model: m.id });
				frm.refresh_field("chat_models");
				await frm.save();
				frappe.show_alert({ message: __("Users can now pick {0} for their chats.", [m.label]), indicator: "green" }, 5);
				render();
			});
			$row.append($def, $add);
			$list.append($row);
		}
		if (!models.length) $list.append($('<p class="text-muted"></p>').text(__("No models. You can still type a model ID in the Model field, or add a row to the chat list by hand.")));
		else if (!shown.length) $list.append($('<p class="text-muted"></p>').text(__("No model matches.")));
	};

	const load = async () => {
		provider = dialog.get_value("provider");
		models = [];
		$list.html(`<p class="text-muted">${__("Asking {0} for its models...", [frappe.utils.escape_html(provider)])}</p>`);
		const { message } = await frappe.call({ method: "eva.api.admin.list_models", args: { provider } });
		if (provider !== dialog.get_value("provider")) return; // changed while loading
		if (!message.ok) {
			$list.html($('<p class="text-danger"></p>').text(eva_settings_error(message.error_code)));
			return;
		}
		models = message.models || [];
		render();
	};

	dialog.fields_dict.provider.$input.on("change", load);
	dialog.fields_dict.search.$input.on("input", render);
	dialog.show();
	load();
	setTimeout(() => dialog.fields_dict.search.$input.trigger("focus"), 200);
}
