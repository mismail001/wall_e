import json

import frappe
from frappe import _
from frappe.utils import cint, get_first_day, now_datetime, nowdate

from ..access import ROLE, require_access, require_login, require_owner
from ..agent.prompt import PROMPT_VERSION
from ..agent.system_map import get_system_map
from ..agent.worker import (
	ACTION,
	CONTEXT_LIMIT,
	CONV,
	MSG,
	TURN,
	build_user_content,
	cancel_key,
	repair_interrupted,
	save_message,
	start_turn,
)
from .. import settings as app_settings
from .actions import build_card
from . import speech

MAX_TEXT = 16000
RATE_PER_MINUTE = 20


def monthly_tokens(user: str) -> int:
	row = frappe.get_all(
		TURN,
		filters={"user": user, "creation": [">=", get_first_day(nowdate())]},
		fields=["input_tokens", "cache_write_tokens", "output_tokens"],
		limit_page_length=0,
	)
	return sum((r.input_tokens or 0) + (r.cache_write_tokens or 0) + (r.output_tokens or 0) for r in row)


@frappe.whitelist()
def bootstrap() -> dict:
	"""What the page needs to explain itself. Reveals status flags only."""
	require_login()
	user = frappe.session.user
	roles = frappe.get_roles(user)
	cfg = app_settings.get()
	is_admin = "System Manager" in roles
	return {
		"user": user,
		"is_builtin_admin": user == "Administrator",
		"has_role": ROLE in roles,
		"is_system_manager": is_admin,
		"enabled": bool(cfg.enabled),
		"has_key": app_settings.has_key(cfg) if is_admin else None,
		"provider": app_settings.provider(cfg).name if is_admin else None,
		"write_mode": cfg.write_mode,
		"tokens_used": monthly_tokens(user),
		"token_cap": cint(cfg.monthly_token_cap_per_user),
		"prompt_version": PROMPT_VERSION,
		"speech": speech.available(),
		"web_search": app_settings.web_search_enabled(cfg),
		"models": [{k: m[k] for k in ("id", "label", "provider", "default")} for m in app_settings.chat_models(cfg)],
	}


@frappe.whitelist(methods=["POST"])
def create_conversation(title: str | None = None, model: str | None = None) -> dict:
	require_access()
	cfg = app_settings.get()
	provider_name, model_name = app_settings.parse_choice(cfg, model)
	runs_on = app_settings.resolve(cfg, provider_name, model_name)[0]
	doc = frappe.get_doc(
		{
			"doctype": CONV,
			"title": (title or "New chat")[:120],
			"user": frappe.session.user,
			"prompt_version": PROMPT_VERSION,
			"last_seq": 0,
			"last_activity": now_datetime(),
			# Fixed for the life of the chat, so its tool list never changes.
			"web_search": 1 if app_settings.web_search_enabled(cfg, runs_on) else 0,
			"provider": provider_name,
			"model": model_name,
		}
	).insert(ignore_permissions=True)
	return {"name": doc.name, "title": doc.title, "web_search": bool(doc.web_search), "model": _chat_model_id(cfg, doc)}


def _chat_model_id(cfg, conv) -> str | None:
	"""The id of the model this chat runs on, as listed in bootstrap's models."""
	p, model = app_settings.resolve(cfg, conv.provider, conv.model)
	return app_settings.model_id(p.name, model) if model else None


@frappe.whitelist(methods=["POST"])
def set_conversation_model(conversation: str, model: str | None = None) -> dict:
	"""Switch a chat's model. The history carries over, whatever the provider."""
	require_access()
	require_owner(conversation)
	cfg = app_settings.get()
	provider_name, model_name = app_settings.parse_choice(cfg, model)
	conv = frappe.get_doc(CONV, conversation, for_update=True)
	if conv.active_turn:
		frappe.throw(_("Wait for EVA to finish before changing the model."))
	frappe.db.set_value(CONV, conversation, {"provider": provider_name, "model": model_name}, update_modified=False)
	conv.provider, conv.model = provider_name, model_name
	return {"model": _chat_model_id(cfg, conv)}


@frappe.whitelist()
def list_conversations(start: int = 0, page_length: int = 50) -> list:
	require_access()
	return frappe.get_all(
		CONV,
		filters={"user": frappe.session.user},
		fields=["name", "title", "last_activity"],
		order_by="last_activity desc",
		limit_start=cint(start),
		limit_page_length=min(cint(page_length) or 50, 100),
	)


@frappe.whitelist()
def get_messages(conversation: str, after_seq: int = 0) -> dict:
	require_access()
	require_owner(conversation)
	rows = frappe.get_all(
		MSG,
		filters={"conversation": conversation, "seq": [">", cint(after_seq)]},
		fields=["seq", "role", "content_json", "display_text", "is_hidden"],
		order_by="seq asc",
		limit_page_length=0,
	)
	messages = []
	for row in rows:
		if row.is_hidden:
			continue
		if row.role == "user":
			blocks = json.loads(row.content_json)
			text = blocks[-1].get("text", "") if blocks else ""
			files = [b.get("title") or ("image" if b["type"] == "image" else "document") for b in blocks if b.get("type") in ("image", "document")]
			messages.append({"seq": row.seq, "role": "user", "text": text, "files": files})
		else:
			tools = [b["name"] for b in json.loads(row.content_json) if b.get("type") in ("tool_use", "server_tool_use")]
			if row.display_text or tools:
				messages.append({"seq": row.seq, "role": "assistant", "text": row.display_text or "", "tools": tools})
	conv = frappe.db.get_value(CONV, conversation, ["active_turn", "prompt_version", "context_tokens", "last_seq", "provider", "model"], as_dict=True)
	actions = frappe.get_all(
		ACTION,
		filters={"conversation": conversation, "action_owner": frappe.session.user},
		pluck="name",
		order_by="creation desc",
		limit_page_length=20,
	)
	cards = []
	for action in reversed(actions):
		try:
			cards.append(build_card(action))
		except Exception:
			# One bad card, for example from an uninstalled app, mustn't break the whole chat.
			frappe.clear_messages()
			frappe.log_error(title="EVA: card failed to render", message=frappe.get_traceback())
	last_turn = frappe.get_all(
		TURN, filters={"conversation": conversation}, fields=["status", "stop", "error_code"], order_by="creation desc", limit_page_length=1
	)
	return {
		"messages": messages,
		"last_turn": last_turn[0] if last_turn else None,
		"last_seq": conv.last_seq or 0,
		"active_turn": conv.active_turn,
		"read_only": conv.prompt_version != PROMPT_VERSION,
		"full": (conv.context_tokens or 0) >= CONTEXT_LIMIT,
		"cards": cards,
		"model": _chat_model_id(app_settings.get(), conv),
	}


def _rate_limited(user: str) -> bool:
	key = f"eva:rate:{user}"
	count = cint(frappe.cache.get_value(key)) + 1
	frappe.cache.set_value(key, count, expires_in_sec=60)
	return count > RATE_PER_MINUTE


@frappe.whitelist(methods=["POST"])
def send_message(conversation: str, text: str, client_request_id: str | None = None, spoken: int = 0, files: str | list | None = None) -> dict:
	require_access()
	require_owner(conversation)
	text = (text or "").strip()
	file_names = json.loads(files) if isinstance(files, str) and files else (files or [])
	if not text and file_names:
		text = "Look at the attached file." if len(file_names) == 1 else "Look at the attached files."
	if not text:
		raise frappe.ValidationError("Type a message first.")
	if len(text) > MAX_TEXT:
		raise frappe.ValidationError(f"That message is too long. The limit is {MAX_TEXT} characters.")

	# Built before the row is locked, so a slow build can't hold the chat up.
	if not frappe.db.get_value(CONV, conversation, "last_seq"):
		get_system_map()

	conv = frappe.get_doc(CONV, conversation, for_update=True)
	if client_request_id:
		if frappe.db.exists(MSG, {"conversation": conversation, "client_request_id": client_request_id}):
			return {"turn": conv.active_turn, "duplicate": True}
	if conv.prompt_version != PROMPT_VERSION:
		raise frappe.ValidationError("EVA was upgraded, so this chat is read-only. Start a new chat.")
	if (conv.context_tokens or 0) >= CONTEXT_LIMIT:
		raise frappe.ValidationError("This chat has reached its size limit. Start a new chat.")
	if conv.active_turn:
		raise frappe.ValidationError("EVA is still working on your last message.")
	if frappe.db.exists(ACTION, {"conversation": conversation, "status": "Executing"}):
		raise frappe.ValidationError("A confirmed change is being saved. Try again in a moment.")

	cfg = app_settings.get()
	user = frappe.session.user
	if _rate_limited(user):
		raise frappe.ValidationError("Too many messages. Wait a minute and try again.")
	cap = cint(cfg.monthly_token_cap_per_user)
	if cap and monthly_tokens(user) >= cap:
		raise frappe.ValidationError("You've reached your monthly EVA limit. Ask an admin to raise it.")
	busy = frappe.db.count(TURN, {"status": ["in", ["Queued", "Running"]]})
	if busy >= (cint(cfg.max_concurrent_turns) or 4):
		raise frappe.ValidationError("EVA is busy with other requests. Try again shortly.")

	repair_interrupted(conversation)  # Commits, so take the lock again and re-check.
	conv = frappe.get_doc(CONV, conversation, for_update=True)
	if conv.active_turn:
		raise frappe.ValidationError("EVA is still working on your last message.")
	if not conv.last_seq and conv.title == "New chat":
		frappe.db.set_value(CONV, conversation, "title", text[:80], update_modified=False)
	attachments = attachment_blocks(file_names)
	file_refs = [{"file_id": str(n), "file_name": frappe.db.get_value("File", str(n), "file_name") or "file"} for n in file_names]
	save_message(
		conversation,
		None,
		"user",
		build_user_content(text, first=not conv.last_seq, spoken=bool(cint(spoken)), files=attachments, file_refs=file_refs),
		display_text=text,
		client_request_id=client_request_id,
		commit=False,
	)
	# The message and the active turn commit together, so a second tab can't slip in between.
	turn = start_turn(conversation)
	frappe.db.commit()
	return {"turn": turn}


@frappe.whitelist(methods=["POST"])
def cancel_turn(turn: str) -> dict:
	require_access()
	row = frappe.db.get_value(TURN, turn, ["user", "status", "conversation"], as_dict=True)
	if not row or row.user != frappe.session.user:
		raise frappe.DoesNotExistError("Turn not found.")
	if row.status == "Queued":
		frappe.db.set_value(TURN, turn, {"status": "Cancelled", "stop": "cancelled", "finished_at": now_datetime()}, update_modified=False)
		frappe.db.set_value(CONV, row.conversation, "active_turn", None, update_modified=False)
		frappe.db.commit()
	elif row.status == "Running":
		frappe.cache.set_value(cancel_key(turn), 1, expires_in_sec=1800)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def delete_conversation(conversation: str) -> dict:
	require_access()
	require_owner(conversation)
	conv = frappe.db.get_value(CONV, conversation, ["active_turn"], as_dict=True)
	if conv.active_turn:
		raise frappe.ValidationError("EVA is still working in this chat.")
	if frappe.db.exists(ACTION, {"conversation": conversation, "status": ["in", ["Pending", "Executing"]]}):
		raise frappe.ValidationError("This chat has a card waiting for a decision.")
	frappe.db.delete(MSG, {"conversation": conversation})
	frappe.db.delete(ACTION, {"conversation": conversation})
	frappe.delete_doc(CONV, conversation, ignore_permissions=True, force=True)
	frappe.db.commit()
	return {"ok": True}


# ---------- Attachments ----------
# Read from the File the user uploaded, and sent to the model as image or document blocks.
# Only the uploader's own files, so a file name can't be used to read someone else's upload.

MAX_FILES = 5
IMAGE_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_TEXT_BYTES = 400 * 1024
TEXT_TYPES = {"txt", "csv", "md", "json"}


def attachment_blocks(names: list) -> list[dict]:
	import base64

	if not names:
		return []
	if len(names) > MAX_FILES:
		raise frappe.ValidationError(f"Attach up to {MAX_FILES} files at a time.")
	blocks = []
	for name in names:
		row = frappe.db.get_value("File", str(name), ["owner", "file_name", "file_url", "is_folder"], as_dict=True)
		if not row or row.owner != frappe.session.user or row.is_folder:
			raise frappe.DoesNotExistError("Attachment not found.")
		ext = (row.file_name or "").rsplit(".", 1)[-1].lower()
		content = frappe.get_doc("File", str(name)).get_content()
		if isinstance(content, str):
			content = content.encode()
		title = (row.file_name or "file")[:200]
		if ext in IMAGE_TYPES:
			if len(content) > MAX_IMAGE_BYTES:
				raise frappe.ValidationError(f"{title} is larger than 5 MB. Use a smaller image.")
			blocks.append({"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[ext], "data": base64.b64encode(content).decode()}})
		elif ext == "pdf":
			if len(content) > MAX_PDF_BYTES:
				raise frappe.ValidationError(f"{title} is larger than 20 MB.")
			_check_pdf_pages(content, title)
			blocks.append({"type": "document", "title": title, "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(content).decode()}})
		elif ext in TEXT_TYPES:
			if len(content) > MAX_TEXT_BYTES:
				raise frappe.ValidationError(f"{title} is too large. Text files can be up to 400 KB.")
			blocks.append({"type": "document", "title": title, "source": {"type": "text", "media_type": "text/plain", "data": content.decode("utf-8", "replace")}})
		else:
			raise frappe.ValidationError(f"{title}: EVA reads images (JPG, PNG, GIF, WebP), PDFs and text files (TXT, CSV, MD, JSON).")
	return blocks


def _check_pdf_pages(content: bytes, title: str) -> None:
	import io

	try:
		from pypdf import PdfReader

		pages = len(PdfReader(io.BytesIO(content)).pages)
	except Exception:
		raise frappe.ValidationError(f"{title} couldn't be opened as a PDF.") from None
	if pages > MAX_PDF_PAGES:
		raise frappe.ValidationError(f"{title} has {pages} pages. EVA reads up to {MAX_PDF_PAGES}.")


# ---------- Desktop listener ----------
# The desktop app hears "Hello EVA" and calls wake. A EVA tab that's on screen answers with
# wake_ack. If none does within a few seconds, the app opens EVA in the browser instead.

WAKE_EVENT = "eva:wake"


@frappe.whitelist(methods=["POST"])
def wake() -> dict:
	require_access()
	token = frappe.generate_hash(length=16)
	frappe.cache.set_value(f"eva:wake:{token}", frappe.session.user, expires_in_sec=60)
	frappe.publish_realtime(WAKE_EVENT, {"token": token}, user=frappe.session.user)
	return {"token": token, "open_url": frappe.utils.get_url("/app/eva?listen=1")}


@frappe.whitelist(methods=["POST"])
def wake_ack(token: str) -> dict:
	require_access()
	key = f"eva:wake:{token}"
	if frappe.cache.get_value(key, expires=True) == frappe.session.user:
		frappe.cache.set_value(f"{key}:ack", 1, expires_in_sec=60)
	return {"ok": True}


@frappe.whitelist()
def wake_status(token: str) -> dict:
	require_access()
	key = f"eva:wake:{token}"
	if frappe.cache.get_value(key, expires=True) != frappe.session.user:
		return {"answered": False}
	return {"answered": bool(frappe.cache.get_value(f"{key}:ack", expires=True))}
