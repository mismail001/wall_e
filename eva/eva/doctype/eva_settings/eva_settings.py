import re

import frappe
from frappe import _
from frappe.model.document import Document
from eva.agent.providers import DEFAULT_PROVIDER, PROVIDERS
from eva.policy import validate_admin_lists


# What provider API keys look like. A model ID never does.
KEY_LIKE = re.compile(r"^(sk-|sk_|xai-|gsk_|AIza|ghp_|Bearer\s)|^[A-Za-z0-9_\-]{60,}$")


def looks_like_key(value: str | None) -> bool:
	return bool(value) and bool(KEY_LIKE.search(value.strip()))


def key_in_wrong_field():
	frappe.throw(
		_("That looks like an API key, not a model ID. Keys go in the provider's API Key field in the Model section, where they're stored encrypted. Pick the model with Choose Model."),
		title=_("API key in the wrong field"),
	)


class EVASettings(Document):
	def validate(self):
		validate_admin_lists(self)
		self.validate_provider()
		self.validate_chat_models()

	def validate_provider(self):
		self.provider = self.provider or DEFAULT_PROVIDER
		if self.provider not in PROVIDERS:
			frappe.throw(_("Unknown provider {0}.").format(self.provider))
		self.model = (self.model or "").strip()
		if looks_like_key(self.model):
			key_in_wrong_field()
		url = (self.base_url or "").strip()
		self.base_url = url
		if PROVIDERS[self.provider].custom_url:
			if url and not url.startswith(("http://", "https://")):
				frappe.throw(_("Base URL must start with http:// or https://."))
			if not url and not PROVIDERS[self.provider].base_url:
				frappe.throw(_("Enter the Base URL of the OpenAI-compatible server."))

	def validate_chat_models(self):
		seen = set()
		for row in self.get("chat_models") or []:
			row.model = (row.model or "").strip()
			row.label = (row.label or "").strip() or row.model
			if looks_like_key(row.model) or looks_like_key(row.label):
				key_in_wrong_field()
			if row.provider not in PROVIDERS:
				frappe.throw(_("Row {0}: unknown provider {1}.").format(row.idx, row.provider))
			if (row.provider, row.model) in seen:
				frappe.throw(_("Row {0}: {1} on {2} is listed twice.").format(row.idx, row.model, row.provider))
			seen.add((row.provider, row.model))
