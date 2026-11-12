#!/usr/bin/env python3
"""WALL-E desktop listener: say "Hello WALL-E" from anywhere, even with the browser in the background.

It listens on this computer's microphone with Vosk, an offline speech recogniser, so the audio
never leaves the computer. When it hears the wake phrase it tells your WALL-E site. A WALL-E tab
that's on screen opens the chat and starts listening. If none is, the browser opens WALL-E.

Setup and use: see README.md in this folder.
"""
import argparse
import json
import os
import queue
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from pathlib import Path

APP_DIR = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "wall-e"
CONFIG = APP_DIR / "config.json"
MODELS = APP_DIR / "models"
MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
MODEL_NAME = "vosk-model-small-en-us-0.15"
SAMPLE_RATE = 16000
COOLDOWN = 15  # seconds; WALL-E's own reply may say its name

# What the small English model writes when someone says "WALL-E" or "Hello WALL-E", in English
# or with an Arabic accent. Kept loose on purpose and checked against the words heard.
WAKE = re.compile(r"\b(hello|hey|hi|hallo|hala|yellow)?\s*(wall[\s-]?e|wally|walli|wali|wall ?ee|well ?e|wolly)\b")


def heard_wake(text: str) -> bool:
	return bool(WAKE.search(text.lower()))


def load_config() -> dict:
	if not CONFIG.exists():
		sys.exit(f"No settings yet. Run: {sys.argv[0]} --setup")
	return json.loads(CONFIG.read_text())


def setup() -> None:
	print("WALL-E desktop listener setup\n")
	print("1. In WALL-E's site, open your user (top-right menu > My Settings).")
	print("2. Under API Access, click Generate Keys, and copy the API Key and API Secret.\n")
	site = input("Site address, for example https://hotel.example.com: ").strip().rstrip("/")
	key = input("API Key: ").strip()
	secret = input("API Secret: ").strip()
	APP_DIR.mkdir(parents=True, exist_ok=True)
	CONFIG.write_text(json.dumps({"site": site, "api_key": key, "api_secret": secret}, indent=1))
	try:
		os.chmod(CONFIG, 0o600)  # It holds a key that acts as you.
	except OSError:
		pass
	cfg = load_config()
	try:
		call(cfg, "GET", "wall_e.api.chat.bootstrap")
		print(f"\nConnected. Settings saved in {CONFIG}")
	except Exception as e:
		print(f"\nSaved, but the site didn't accept them: {e}")


def call(cfg: dict, method: str, path: str, data: dict | None = None) -> dict:
	url = f"{cfg['site']}/api/method/{path}"
	body = None
	if method == "GET" and data:
		url += "?" + urllib.parse.urlencode(data)
	elif data is not None:
		body = urllib.parse.urlencode(data).encode()
	req = urllib.request.Request(url, data=body, method=method)
	req.add_header("Authorization", f"token {cfg['api_key']}:{cfg['api_secret']}")
	req.add_header("Accept", "application/json")
	with urllib.request.urlopen(req, timeout=10) as res:
		return json.loads(res.read().decode()).get("message") or {}


def wake(cfg: dict) -> str:
	"""Tell the site. Returns 'tab' if an open WALL-E tab answered, or 'browser' if it opened one."""
	res = call(cfg, "POST", "wall_e.api.chat.wake", {})
	for _ in range(8):
		time.sleep(0.4)
		if call(cfg, "GET", "wall_e.api.chat.wake_status", {"token": res["token"]}).get("answered"):
			return "tab"
	webbrowser.open(res["open_url"])
	return "browser"


def ensure_model() -> Path:
	path = MODELS / MODEL_NAME
	if path.exists():
		return path
	MODELS.mkdir(parents=True, exist_ok=True)
	archive = MODELS / f"{MODEL_NAME}.zip"
	print(f"Downloading the speech model (about 40 MB) from {MODEL_URL} ...")
	urllib.request.urlretrieve(MODEL_URL, archive)
	with zipfile.ZipFile(archive) as z:
		z.extractall(MODELS)
	archive.unlink()
	return path


def listen(cfg: dict) -> None:
	try:
		import sounddevice as sd
		from vosk import KaldiRecognizer, Model, SetLogLevel
	except ImportError:
		sys.exit("Install the listener's packages first: pip install vosk sounddevice")
	SetLogLevel(-1)
	model = Model(str(ensure_model()))
	# Full vocabulary, not a short word list: a word list forces every sound onto the wake words.
	rec = KaldiRecognizer(model, SAMPLE_RATE)
	audio = queue.Queue()

	def on_audio(data, frames, when, status):
		audio.put(bytes(data))

	last = 0.0
	print('Listening for "Hello WALL-E". Press Ctrl+C to stop.')
	with sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=4000, dtype="int16", channels=1, callback=on_audio):
		while True:
			data = audio.get()
			final = rec.AcceptWaveform(data)
			text = json.loads(rec.Result() if final else rec.PartialResult()).get("text" if final else "partial", "")
			if text and heard_wake(text) and time.time() - last > COOLDOWN:
				last = time.time()
				rec.Reset()
				try:
					print(f"Heard {text!r}: {'opened the chat in your WALL-E tab' if wake(cfg) == 'tab' else 'opened WALL-E in the browser'}.")
				except urllib.error.HTTPError as e:
					print(f"The site refused the wake call ({e.code}). Check your API key with --setup.")
				except Exception as e:
					print(f"Couldn't reach the site: {e}")


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--setup", action="store_true", help="Connect to your WALL-E site.")
	parser.add_argument("--test", action="store_true", help="Wake WALL-E once, without the microphone.")
	args = parser.parse_args()
	if args.setup:
		return setup()
	cfg = load_config()
	if args.test:
		print("Open WALL-E's tab in your browser to see it react.")
		print("A WALL-E tab answered." if wake(cfg) == "tab" else "No WALL-E tab was on screen, so the browser opened one.")
		return
	listen(cfg)


if __name__ == "__main__":
	main()
