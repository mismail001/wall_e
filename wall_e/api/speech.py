import fcntl
import json
import os
import subprocess
import tempfile

import frappe
from frappe.utils import cint, get_bench_path

from ..access import require_access

MAX_BYTES = 10 * 1024 * 1024
MAX_RUNNING = 2
RATE_PER_MINUTE = 20
TIMEOUT_SECONDS = 90
MODEL_FOLDER = "models--Systran--faster-whisper-small"


def _root() -> str:
	return os.path.join(get_bench_path(), "wall_e_speech")


def _python() -> str:
	return os.path.join(_root(), "venv", "bin", "python")


def available() -> bool:
	"""The speech environment is optional. Without it, the page uses the browser's speech service."""
	snapshots = os.path.join(_root(), "models", MODEL_FOLDER, "snapshots")
	return os.path.exists(_python()) and os.path.isdir(snapshots) and bool(os.listdir(snapshots))


def _claim_slot():
	"""Each transcription uses several CPU cores. The lock is released even if this process dies."""
	for slot in range(MAX_RUNNING):
		handle = open(os.path.join(_root(), f".slot{slot}"), "w")
		try:
			fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
			return handle
		except BlockingIOError:
			handle.close()
	return None


def _rate_limited(user: str) -> bool:
	key = f"wall_e:speech_rate:{user}"
	count = cint(frappe.cache.get_value(key)) + 1
	frappe.cache.set_value(key, count, expires_in_sec=60)
	return count > RATE_PER_MINUTE


def _run_worker(path: str) -> dict:
	worker = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "speech_worker.py")
	threads = min(8, max(2, (os.cpu_count() or 4) // 2))
	command = [_python(), "-I", worker, "--models", os.path.join(_root(), "models"), "--threads", str(threads), "--file", path]
	env = {"PATH": os.environ.get("PATH", ""), "HOME": _root(), "HF_HUB_OFFLINE": "1"}
	done = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, env=env)
	if done.returncode:
		frappe.log_error(title="WALL-E: speech failed", message=done.stderr[-2000:])
		return {"error_code": "failed"}
	return json.loads(done.stdout.strip().splitlines()[-1])


@frappe.whitelist(methods=["POST"])
def transcribe() -> dict:
	require_access()
	if not available():
		return {"error_code": "not_available"}
	if _rate_limited(frappe.session.user):
		return {"error_code": "rate_limited"}
	upload = frappe.request.files.get("audio") if frappe.request else None
	if not upload:
		return {"error_code": "no_audio"}
	audio = upload.stream.read(MAX_BYTES + 1)
	if len(audio) > MAX_BYTES:
		return {"error_code": "too_long"}
	slot = _claim_slot()
	if not slot:
		return {"error_code": "busy"}
	try:
		# The audio exists only for this request. The file name comes from here, not the browser.
		with tempfile.NamedTemporaryFile(prefix="wall_e_", suffix=".audio") as temp:
			temp.write(audio)
			temp.flush()
			return _run_worker(temp.name)
	except subprocess.TimeoutExpired:
		return {"error_code": "timed_out"}
	finally:
		slot.close()
