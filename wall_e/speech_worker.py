"""Turns one audio file into text, using WALL-E's own speech environment.

The web process starts this as a separate program, with the Python in <bench>/wall_e_speech. It
doesn't import Frappe, so Whisper's packages can't clash with the bench's, a crash can't take a web
worker down, and the model's memory is released as soon as the text is back.
"""

import argparse
import json
import sys

MODEL = "small"
MAX_SECONDS = 120

# Keeps these words intact when someone mixes Arabic and English. The silence filter below is what
# stops this list being read back as text from background noise.
TERMS = "Trial Balance, Sales Invoice, Purchase Order, Quotation, Check-in, Customer, Employee, فاتورة, حجز, عميل"


def main() -> int:
	parser = argparse.ArgumentParser()
	parser.add_argument("--models", required=True)
	parser.add_argument("--threads", type=int, default=4)
	parser.add_argument("--file")
	parser.add_argument("--download", action="store_true")
	args = parser.parse_args()

	from faster_whisper import WhisperModel

	if args.download:
		WhisperModel(MODEL, device="cpu", compute_type="int8", download_root=args.models)
		print(json.dumps({"ready": True}))
		return 0

	# Transcribing never uses the network. The audio stays on this server.
	model = WhisperModel(
		MODEL, device="cpu", compute_type="int8", cpu_threads=args.threads, download_root=args.models, local_files_only=True
	)
	segments, info = model.transcribe(args.file, beam_size=5, vad_filter=True, initial_prompt=TERMS)
	if info.duration > MAX_SECONDS:
		print(json.dumps({"error_code": "too_long"}))
		return 0
	text = " ".join(segment.text.strip() for segment in segments).strip()
	print(json.dumps({"text": text, "language": info.language}, ensure_ascii=False))
	return 0


if __name__ == "__main__":
	sys.exit(main())
