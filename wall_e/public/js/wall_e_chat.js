(() => {
const WALL_E_API = "wall_e.api.";
const WALL_E_MIC_IDLE_MS = 120000;
const WALL_E_RECOGNITION = window.SpeechRecognition || window.webkitSpeechRecognition;
// The browser's speech service needs the language up front. It follows the person's language in Frappe.
const wallESpeechLang = () => (String(frappe.boot.lang || "").startsWith("ar") ? "ar-SA" : "en-US");
// Speech services spell the name many ways, in either language. The clearest spellings work on their
// own ("Wall-E"). Ones that are also everyday words, like والي, need a greeting before them.
const WALL_E_WAKE = new RegExp(
	[
		String.raw`(?:^|[\s,.!?])(?:wall[\s-]*e|walle|wally|walli)(?=$|[\s,.!?])`,
		String.raw`(?:hello|hi|hey|helo|hallo)[\s,!.]*(?:wall[\s-]*[iy]|wali|wolly|woolly)(?=$|[\s,.!?])`,
		String.raw`(?:^|[\s،,.])(?:وول\s*-?\s*[اإ]?ي|وولي|وال\s*-\s*[اإ]?ي)(?=$|[\s،,.!؟?])`,
		String.raw`(?:هلو|هالو|هلا|هاي|مرحبا|أهلا|اهلا|يا)[\s،,]*(?:والي|وال\s*[اإ]?ي)(?=$|[\s،,.!؟?])`,
	].join("|"),
	"i"
);

/* ---------- Safe Markdown ----------
 * This renderer is a security control. Model output can be influenced by text stored in records,
 * and an image or an off-site link could carry business data out of the browser. So all input is
 * escaped first, no image syntax exists, and the only links produced are same-site /app/ paths and
 * the user's own exported files.
 */
const WallEMarkdown = {
	escape(text) {
		return String(text == null ? "" : text)
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;")
			.replace(/>/g, "&gt;")
			.replace(/"/g, "&quot;")
			.replace(/'/g, "&#39;");
	},
	safeHref(raw) {
		// Entity-decoded by the browser later, so match the escaped form strictly.
		// Record names can contain spaces, so a plain space is allowed and encoded on the way out.
		// Files WALL-E exported for this user. Same site, private, and named by the server.
		if (/^\/private\/files\/wall-e-[A-Za-z0-9_.-]+$/.test(raw) && !raw.includes("..")) return raw;
		if (!/^\/app\/[A-Za-z0-9-]+(\/[^\t\n\r\f\v?#\\]*)?$/.test(raw)) return null;
		if (raw.includes("..") || raw.includes("//") || /&#|&lt;|&gt;|&quot;/.test(raw)) return null;
		return raw.replace(/ /g, "%20");
	},
	inline(escaped) {
		const held = [];
		const hold = (html) => {
			held.push(html);
			return `\u0000${held.length - 1}\u0000`;
		};
		let s = escaped.replace(/`([^`\n]+)`/g, (_m, code) => hold(`<code>${code}</code>`));
		// An image is shown as its alt text. It is never loaded.
		s = s.replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1");
		s = s.replace(/\[([^\]\n]+)\]\(([^()\n]*(?:\([^()\n]*\)[^()\n]*)*)\)/g, (_m, label, href) => {
			const safe = WallEMarkdown.safeHref(href);
			if (safe && safe.startsWith("/private/files/")) return hold(`<a href="${safe}" download target="_blank" rel="noopener" class="wall-e-file">⬇ ${label}</a>`);
			return safe ? hold(`<a href="${safe}">${label}</a>`) : `${label} (${href})`;
		});
		s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
		s = s.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,;:!?]|$)/g, "$1<em>$2</em>");
		return s.replace(/\u0000(\d+)\u0000/g, (_m, i) => held[Number(i)]);
	},
	render(text) {
		const lines = WallEMarkdown.escape(text).split("\n");
		const out = [];
		const inline = WallEMarkdown.inline;
		const cells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
		let i = 0;
		while (i < lines.length) {
			const line = lines[i];
			if (/^```/.test(line)) {
				const isChart = /^```\s*chart\s*$/i.test(line);
				const code = [];
				i++;
				while (i < lines.length && !/^```/.test(lines[i])) code.push(lines[i++]);
				i++;
				// The JSON stays escaped in an attribute. WallEChart.draw parses and checks it.
				if (isChart) out.push(`<div class="wall-e-chart" data-chart="${code.join("\n")}"></div>`);
				else out.push(`<pre><code>${code.join("\n")}</code></pre>`);
			} else if (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1] || "") && (lines[i + 1] || "").includes("-")) {
				const head = cells(line);
				i += 2;
				const rows = [];
				while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
				out.push(
					`<div class="wall-e-tablewrap"><table dir="auto"><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>` +
						rows.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`).join("") +
						"</tbody></table></div>"
				);
			} else if (/^#{1,6}\s/.test(line)) {
				const level = Math.min(line.match(/^#+/)[0].length, 3);
				out.push(`<h${level} dir="auto">${inline(line.replace(/^#+\s*/, ""))}</h${level}>`);
				i++;
			} else if (/^\s*[-*]\s+/.test(line)) {
				const items = [];
				while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*[-*]\s+/, ""));
				out.push(`<ul dir="auto">${items.map((x) => `<li>${inline(x)}</li>`).join("")}</ul>`);
			} else if (/^\s*\d+\.\s+/.test(line)) {
				const items = [];
				while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*\d+\.\s+/, ""));
				out.push(`<ol dir="auto">${items.map((x) => `<li>${inline(x)}</li>`).join("")}</ol>`);
			} else if (!line.trim()) {
				i++;
			} else {
				const para = [];
				while (i < lines.length && lines[i].trim() && !/^(```|#{1,6}\s|\s*[-*]\s+|\s*\d+\.\s+|\s*\|.*\|\s*$)/.test(lines[i])) para.push(lines[i++]);
				if (!para.length) para.push(lines[i++]);
				out.push(`<p dir="auto">${para.map(inline).join("<br>")}</p>`);
			}
		}
		return out.join("");
	},
};
window.WallEMarkdown = WallEMarkdown;

/* Charts the model writes as a ```chart block. Only numbers and plain labels get through, so a
 * chart can't carry markup into the page, whatever text a record contained. */
const WallEChart = {
	TYPES: ["bar", "line", "pie", "percentage"],
	plain(value, max) {
		return String(value == null ? "" : value).replace(/[<>&"'`]/g, "").slice(0, max);
	},
	parse(raw) {
		let spec;
		try {
			spec = JSON.parse(raw);
		} catch (e) {
			return null;
		}
		if (!spec || !WallEChart.TYPES.includes(spec.type) || !Array.isArray(spec.labels) || !Array.isArray(spec.datasets)) return null;
		const labels = spec.labels.slice(0, 60).map((l) => WallEChart.plain(l, 40));
		const datasets = spec.datasets
			.slice(0, spec.type === "pie" || spec.type === "percentage" ? 1 : 3)
			.filter((d) => d && Array.isArray(d.values))
			.map((d) => ({ name: WallEChart.plain(d.name, 40), values: labels.map((_l, i) => (Number.isFinite(Number(d.values[i])) ? Number(d.values[i]) : 0)) }));
		if (!labels.length || !datasets.length) return null;
		return { type: spec.type, title: WallEChart.plain(spec.title, 120), labels, datasets };
	},
	draw($scope) {
		$scope.find(".wall-e-chart:not(.drawn)").each((_i, el) => {
			el.classList.add("drawn");
			const spec = WallEChart.parse(el.getAttribute("data-chart"));
			if (!spec) {
				el.textContent = __("This chart couldn't be drawn.");
				el.classList.add("wall-e-chart-bad");
				return;
			}
			if (!frappe.Chart) {
				el.textContent = spec.labels.map((l, i) => `${l}: ${spec.datasets.map((d) => d.values[i]).join(" / ")}`).join(" · ");
				return;
			}
			try {
				new frappe.Chart(el, {
					title: spec.title,
					type: spec.type,
					height: 240,
					data: { labels: spec.labels, datasets: spec.datasets },
					axisOptions: { xIsSeries: spec.type === "line" ? 1 : 0, xAxisMode: "tick" },
					lineOptions: { regionFill: 1 },
				});
			} catch (e) {
				el.textContent = __("This chart couldn't be drawn.");
			}
		});
	},
};
window.WallEChart = WallEChart;

const WALL_E_VOICE_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 5 6 9H2v6h4l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14"/></svg>`;

/* Reading replies aloud, with the browser's own voices. Nothing is sent anywhere. */
const WALL_E_HANDS_FREE_PAUSE_MS = 2000;
const WallEVoice = {
	available: Boolean(window.speechSynthesis && window.SpeechSynthesisUtterance),

	/* What to say: the reply without its markdown. A table or code is pointed at, not read out. */
	toSpeech(text) {
		let out = String(text || "")
			.replace(/```\s*chart[\s\S]*?```/gi, `\n${__("The chart is on screen.")}\n`)
			.replace(/```[\s\S]*?```/g, `\n${__("The code is on screen.")}\n`)
			.replace(/(^\|.*\|\s*$\n?)+/gm, `\n${__("The table is on screen.")}\n`)
			.replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
			.replace(/[*_`#>~]+/g, "")
			.replace(/^\s*[-•]\s+/gm, "")
			.replace(/\n{2,}/g, "\n")
			.trim();
		if (out.length > 1200) out = `${out.slice(0, out.lastIndexOf(" ", 1100))}… ${__("The rest is on screen.")}`;
		return out;
	},

	/* Arabic letters mean an Arabic voice, whatever the desk language is. */
	langOf(text) {
		return /[\u0600-\u06FF]/.test(text) ? "ar-SA" : wallESpeechLang() === "ar-SA" && !/[a-z]{3}/i.test(text) ? "ar-SA" : "en-US";
	},

	voiceFor(lang) {
		const voices = window.speechSynthesis.getVoices();
		const prefix = lang.slice(0, 2);
		return voices.find((v) => v.lang === lang) || voices.find((v) => (v.lang || "").toLowerCase().startsWith(prefix)) || null;
	},

	/* Chrome stops a long utterance after about 15 seconds, so it's said a sentence or two at a time. */
	chunks(text) {
		const parts = text.match(/[^.!?؟\n]+[.!?؟]*\s*/g) || [text];
		const out = [];
		for (const part of parts) {
			const last = out[out.length - 1];
			if (last && last.length + part.length < 180) out[out.length - 1] = last + part;
			else out.push(part);
		}
		return out.map((s) => s.trim()).filter(Boolean);
	},
};
window.WallEVoice = WallEVoice;

const WALL_E_ATTACH_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21 11-8.5 8.5a5 5 0 0 1-7-7L14 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L15 7"/></svg>`;
const WALL_E_ATTACH_TYPES = ".jpg,.jpeg,.png,.gif,.webp,.pdf,.txt,.csv,.md,.json";
const WALL_E_MAX_FILES = 5;

const WALL_E_MIC_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>`;

/* The corner robot. It's inline, not an image, so the page's CSS can change how it moves. */
const WALL_E_BOT = `<svg class="wb" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
	<defs>
		<clipPath id="wb-face"><rect x="15" y="14" width="34" height="21" rx="10.5"/></clipPath>
		<clipPath id="wb-skull"><rect x="9" y="9" width="46" height="30" rx="14"/></clipPath>
		<clipPath id="wb-belly"><rect x="16" y="37" width="32" height="18" rx="9"/></clipPath>
	</defs>
	<ellipse class="wb-shadow" cx="32" cy="58.5" rx="12" ry="2.2"/>
	<g class="wb-all">
		<path class="wb-wave wb-wave-1" d="M6 16a12 12 0 0 0 0 14M58 16a12 12 0 0 1 0 14"/>
		<path class="wb-wave wb-wave-2" d="M2 12a18 18 0 0 0 0 22M62 12a18 18 0 0 1 0 22"/>
		<circle class="wb-part wb-arm wb-arm-l" cx="12.5" cy="45" r="4"/>
		<circle class="wb-part wb-arm wb-arm-r" cx="51.5" cy="45" r="4"/>
		<rect class="wb-body" x="16" y="37" width="32" height="18" rx="9"/>
		<g clip-path="url(#wb-belly)">
			<path class="wb-grime" d="M16 50q8 3 16 1.5t16-1.5v6H16z"/>
			<path class="wb-patina" d="M15 39h9q-1 3-4 3.5T15 46zM49 47q-5-1-7 2t-1 7h9z"/>
			<path class="wb-streak" d="M23 42v6M40 44v5M43 43v3"/>
			<path class="wb-scuff" d="M26 40l5-.8M36 52l6-1"/>
			<path class="wb-dent" d="M21 50l5-3M41 41l3 2"/>
		</g>
		<rect class="wb-outline" x="16" y="37" width="32" height="18" rx="9"/>
		<circle class="wb-rivet" cx="20.5" cy="41.5" r="1"/><circle class="wb-rivet" cx="44" cy="50.5" r="1"/>
		<circle class="wb-chest" cx="32" cy="46" r="3.4"/>
		<g class="wb-head">
			<path class="wb-stalk" d="M32 9V6"/>
			<circle class="wb-light" cx="32" cy="4.5" r="2.6"/>
			<rect class="wb-part" x="9" y="9" width="46" height="30" rx="14"/>
			<g clip-path="url(#wb-skull)">
				<path class="wb-grime" d="M9 33q10 4 23 3.5T55 33v7H9z"/>
				<path class="wb-patina" d="M8 8h16q0 2.5-4 3.5T13 16t-2 9l-3 1zM56 26q-4 0-5 4t-5 5l2 5h8z"/>
				<path class="wb-streak" d="M13 27v7M51 12v5M47 10v3M18 36v2"/>
				<path class="wb-scuff" d="M28 11.5l8-.5M40 12.5l4 .8"/>
				<path class="wb-dent" d="M11 21l2-3"/>
			</g>
			<rect class="wb-outline" x="9" y="9" width="46" height="30" rx="14"/>
			<circle class="wb-rivet" cx="12" cy="27" r="1.1"/><circle class="wb-rivet" cx="52" cy="27" r="1.1"/><circle class="wb-rivet" cx="51" cy="12" r="1"/>
			<rect class="wb-visor" x="15" y="14" width="34" height="21" rx="10.5"/>
			<g class="wb-eyes">
				<circle class="wb-eye" cx="24.5" cy="25" r="6.6"/><circle class="wb-eye" cx="39.5" cy="25" r="6.6"/>
				<g class="wb-pupils">
					<circle class="wb-iris" cx="24.5" cy="25" r="4"/><circle class="wb-iris" cx="39.5" cy="25" r="4"/>
					<circle class="wb-pupil" cx="24.5" cy="25" r="2.2"/><circle class="wb-pupil" cx="39.5" cy="25" r="2.2"/>
					<circle class="wb-glint" cx="26" cy="23.4" r="1"/><circle class="wb-glint" cx="41" cy="23.4" r="1"/>
				</g>
			</g>
			<g clip-path="url(#wb-face)">
				<rect class="wb-lid wb-lid-l" x="16.5" y="14" width="16" height="18"/>
				<rect class="wb-lid wb-lid-r" x="31.5" y="14" width="16" height="18"/>
			</g>
			<path class="wb-brow wb-brow-l" d="M19.5 16.5h9"/>
			<path class="wb-brow wb-brow-r" d="M35.5 16.5h9"/>
			<path class="wb-smile" d="M18.5 27q6-8 12 0M33.5 27q6-8 12 0"/>
		</g>
	</g>
</svg>`;

/* Conveniences for this browser only, so they must survive blocked or cleared storage. */
const WallEPrefs = {
	get(key) {
		try {
			return window.localStorage.getItem(`wall_e:${key}`);
		} catch (e) {
			return null;
		}
	},
	set(key, value) {
		try {
			window.localStorage.setItem(`wall_e:${key}`, value);
		} catch (e) {
			// Only a convenience is lost.
		}
	},
	remove(key) {
		try {
			window.localStorage.removeItem(`wall_e:${key}`);
		} catch (e) {
			// Only a convenience is lost.
		}
	},
};

const WALL_E_ERRORS = {
	no_api_key: "No API key is set. An admin can add one in WALL-E Settings.",
	bad_api_key: "The API key was rejected. An admin needs to check WALL-E Settings.",
	no_credit: "The Anthropic account is out of credit. An admin needs to add credit in the Anthropic Console.",
	rate_limited: "The model provider is rate limiting requests. Try again shortly.",
	connection_error: "Couldn't reach the model provider.",
	timed_out: "That took too long and was stopped.",
	internal_error: "Something went wrong on the server. An admin can check the Error Log.",
	bad_request: "The model provider rejected the request. An admin can check the Error Log.",
	tool_input_truncated: "The reply was too long to finish. Try a narrower request.",
	wrong_user: "This request couldn't run as your user.",
};

class WallEApp {
	constructor(container, options) {
		this.onMood = options && options.onMood;
		this.$root = $('<div class="wall-e-root"></div>').appendTo(container);
		this.current = null;
		this.activeTurn = null;
		this.live = "";
		this.chips = [];
		this.ready = false;
		frappe.realtime.on("wall_e:event", (event) => this.onEvent(event));
		this.startup = this.start();
	}

	call(method, args, type) {
		return frappe.call({ method: WALL_E_API + method, args: args || {}, type: type || "POST", freeze: false });
	}

	async start() {
		const boot = (await this.call("chat.bootstrap", {}, "GET")).message;
		this.boot = boot;
		if (boot.is_builtin_admin || !boot.has_role || !boot.enabled) return this.renderSetup(boot);
		this.renderShell();
		this.ready = true;
		await this.loadConversations();
		if (this.pending) this.refresh();
	}

	refresh(conversation) {
		if (conversation) this.pending = conversation;
		if (this.ready) {
			const target = this.pending || this.current;
			this.pending = null;
			if (target) this.openConversation(target);
		} else if (this.boot) {
			this.start();
		}
	}

	/* Reopens the chat last used on this browser, if it still exists and can take messages. */
	async resume() {
		if (!this.ready) return;
		const rows = await this.loadConversations();
		const last = WallEPrefs.get(`last:${frappe.session.user}`);
		if (last && rows.some((r) => r.name === last)) {
			if (last !== this.current) await this.openConversation(last);
			if (this.$input.prop("disabled")) this.newChat();
		} else if (this.current) {
			this.newChat();
		}
	}

	renderSetup(boot) {
		const e = WallEMarkdown.escape;
		const steps = [];
		if (boot.is_builtin_admin) steps.push(__("You're signed in as Administrator. WALL-E needs a real user, because Administrator bypasses the permissions it relies on. Sign in with your own account."));
		if (!boot.has_role) steps.push(__("Your user needs the {0} role.", ["<b>WALL-E User</b>"]));
		if (!boot.enabled) steps.push(__("A System Manager needs to tick Enabled in {0}.", ['<a href="/app/wall-e-settings">WALL-E Settings</a>']));
		if (boot.is_system_manager && boot.has_key === false) steps.push(__("Add an Anthropic API key in {0}.", ['<a href="/app/wall-e-settings">WALL-E Settings</a>']));
		this.$root.html(
			`<div class="wall-e-setup" dir="auto"><h4>${e(__("WALL-E isn't ready yet"))}</h4><ul>${steps.map((s) => `<li>${s}</li>`).join("")}</ul></div>`
		);
	}

	renderShell() {
		this.$root.html(`
			<div class="wall-e">
				<div class="wall-e-side">
					<div class="wall-e-side-head"><button class="btn btn-primary btn-sm wall-e-new">${__("New chat")}</button></div>
					<div class="wall-e-list"></div>
					<div class="wall-e-usage" dir="auto"></div>
				</div>
				<div class="wall-e-main">
					<div class="wall-e-stream"></div>
					<div class="wall-e-composer">
						<div class="wall-e-caption" dir="auto" aria-live="polite" hidden></div>
						<div class="wall-e-pending-files" dir="auto"></div>
						<div class="wall-e-composer-inner">
							<button type="button" class="btn btn-default wall-e-attach" title="${__("Attach an image, PDF or text file")}" aria-label="${__("Attach an image, PDF or text file")}">${WALL_E_ATTACH_ICON}</button>
							<input type="file" class="wall-e-file-input" hidden multiple accept="${WALL_E_ATTACH_TYPES}">
							<textarea class="form-control wall-e-input" rows="1" dir="auto" maxlength="16000" placeholder="${__("Ask about anything in your system")}"></textarea>
							<button type="button" class="btn btn-default wall-e-mic" title="${__("Speak your question. Your browser's speech service may process the audio.")}" aria-label="${__("Speak your question")}" aria-pressed="false">${WALL_E_MIC_ICON}</button>
							<button type="button" class="btn btn-default wall-e-voice" aria-pressed="false">${WALL_E_VOICE_ICON}</button>
							<button class="btn btn-primary wall-e-send">${__("Send")}</button>
							<button class="btn btn-default wall-e-stop" style="display:none">${__("Stop")}</button>
						</div>
						<div class="wall-e-disclaimer" dir="auto">${__("WALL-E can be wrong, so check important figures. It only changes data after you click Confirm.")}</div>
					</div>
				</div>
			</div>`);
		this.$list = this.$root.find(".wall-e-list");
		this.$stream = this.$root.find(".wall-e-stream");
		this.$input = this.$root.find(".wall-e-input");
		this.$send = this.$root.find(".wall-e-send");
		this.$stop = this.$root.find(".wall-e-stop");
		this.$caption = this.$root.find(".wall-e-caption");
		this.$root.find(".wall-e-new").on("click", () => this.newChat());
		this.$send.on("click", () => this.send());
		this.$stop.on("click", () => this.stop());
		this.$input.on("keydown", (ev) => {
			if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
				ev.preventDefault();
				this.send();
			}
		});
		this.$input.on("input", () => {
			if (!this.dictating && this.recognition) this.abortMic(); // Typing takes over, so dictation can't overwrite it.
			const el = this.$input[0];
			el.style.height = "auto";
			el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
		});
		this.setupMic();
		this.setupAttach();
		this.renderUsage();
		this.renderEmpty();
	}

	/* ---------- Attachments ----------
	 * Uploaded as private files the user owns. The server reads them back only for that user and
	 * passes them to the model as images or documents.
	 */
	setupAttach() {
		this.files = [];
		this.$files = this.$root.find(".wall-e-pending-files");
		const $input = this.$root.find(".wall-e-file-input");
		this.$root.find(".wall-e-attach").on("click", () => $input.trigger("click"));
		$input.on("change", (ev) => {
			const picked = Array.from(ev.target.files || []);
			ev.target.value = "";
			picked.forEach((file) => this.attach(file));
		});
		// Pasting a screenshot attaches it.
		this.$input.on("paste", (ev) => {
			const items = Array.from((ev.originalEvent.clipboardData || {}).files || []);
			if (items.length) {
				ev.preventDefault();
				items.forEach((file) => this.attach(file));
			}
		});
		this.renderFiles();
	}

	async attach(file) {
		if (this.files.length >= WALL_E_MAX_FILES) return frappe.show_alert({ message: __("Attach up to {0} files at a time.", [WALL_E_MAX_FILES]), indicator: "orange" });
		const ext = (file.name.split(".").pop() || "").toLowerCase();
		if (!WALL_E_ATTACH_TYPES.split(",").includes(`.${ext}`)) {
			return frappe.show_alert({ message: __("WALL-E reads images (JPG, PNG, GIF, WebP), PDFs and text files (TXT, CSV, MD, JSON)."), indicator: "orange" }, 8);
		}
		const entry = { label: file.name, uploading: true };
		this.files.push(entry);
		this.renderFiles();
		try {
			const form = new FormData();
			form.append("file", file, file.name);
			form.append("is_private", "1");
			form.append("folder", "Home");
			const response = await fetch("/api/method/upload_file", {
				method: "POST",
				body: form,
				headers: { "X-Frappe-CSRF-Token": frappe.csrf_token, Accept: "application/json" },
			});
			const body = await response.json().catch(() => ({}));
			if (!response.ok || !body.message || !body.message.name) throw new Error("upload");
			entry.name = body.message.name;
		} catch (e) {
			this.files = this.files.filter((f) => f !== entry);
			frappe.show_alert({ message: __("{0} couldn't be uploaded. It may be too large.", [file.name]), indicator: "red" }, 8);
		}
		entry.uploading = false;
		this.renderFiles();
	}

	renderFiles() {
		const e = WallEMarkdown.escape;
		this.$files.html(
			this.files
				.map((f, i) => `<span class="wall-e-file ${f.uploading ? "uploading" : ""}">📎 ${e(f.label)}<button type="button" class="wall-e-file-del" data-i="${i}" aria-label="${__("Remove")}">×</button></span>`)
				.join("")
		);
		this.$files.toggle(this.files.length > 0);
		this.$files.find(".wall-e-file-del").on("click", (ev) => {
			this.files.splice(Number($(ev.currentTarget).data("i")), 1);
			this.renderFiles();
		});
	}

	/* ---------- Microphone ----------
	 * Speech only fills the text box. It is never sent until the person presses Send, so they can
	 * correct a misheard name or number first.
	 *
	 * The browser's speech service comes first, because it types the words as they're spoken. Whisper
	 * on this server keeps the audio here and detects the language by itself, but it takes about as
	 * long as the speech to transcribe, so it can only fill the box after the mic closes. It's the
	 * fallback for browsers without a working speech service.
	 */
	setupMic() {
		this.$mic = this.$root.find(".wall-e-mic");
		this.canRecord = Boolean(this.boot.speech && navigator.mediaDevices && window.MediaRecorder);
		const Recognition = WALL_E_RECOGNITION;
		this.Recognition = Recognition;
		this.setupVoice();
		if (!Recognition && !this.canRecord) {
			this.$mic.hide();
			return;
		}
		this.$mic.on("click", () => {
			if (this.speaking) this.stopSpeaking(); // Talking over WALL-E interrupts it, like talking over a person.
			if (this.recorder) this.recorder.stop();
			else if (this.recognition) this.stopMic();
			else if (Recognition && !this.liveFailed) this.startMic(Recognition);
			else this.startRecording();
		});
		if (!Recognition) this.useRecordingMic();
	}

	/* After "Hello WALL-E": ready to type, and listening if live typing works in this browser. */
	startTalking() {
		if (!this.ready || this.$input.prop("disabled")) return;
		this.$input.focus();
		if (!this.recognition && !this.recorder && this.Recognition && !this.liveFailed) this.startMic(this.Recognition);
	}

	/* ---------- Hands-free ----------
	 * When it's on, WALL-E reads its replies aloud. A question spoken into the mic is sent after a
	 * short pause, and once the reply has been read the mic opens again for the next question.
	 * Off, the mic only fills the text box, as before.
	 */
	handsFreeKey() {
		return `handsfree:${frappe.session.user}`;
	}

	setupVoice() {
		this.$voice = this.$root.find(".wall-e-voice");
		if (!WallEVoice.available) {
			this.$voice.hide();
			return;
		}
		this.handsFree = WallEPrefs.get(this.handsFreeKey()) === "1";
		this.$voice.on("click", () => this.toggleHandsFree());
		this.renderVoice();
		// Chrome lists its voices a moment after the page loads.
		window.speechSynthesis.getVoices();
	}

	toggleHandsFree() {
		this.handsFree = !this.handsFree;
		WallEPrefs.set(this.handsFreeKey(), this.handsFree ? "1" : "0");
		this.renderVoice();
		if (!this.handsFree) {
			this.stopSpeaking();
			clearTimeout(this.autoSendTimer);
			return;
		}
		const canListen = (this.Recognition && !this.liveFailed) || this.canRecord;
		frappe.show_alert({
			message: canListen
				? __("Hands-free is on. WALL-E reads its replies aloud, sends what you say after a short pause, and then listens again.")
				: __("WALL-E will read its replies aloud. This browser can't listen, so type your questions."),
			indicator: "blue",
		}, 8);
		this.startTalking();
	}

	renderVoice() {
		const title = this.handsFree ? __("Hands-free is on: replies are read aloud. Click to turn it off.") : __("Hands-free: hear the replies and talk back without clicking");
		this.$voice.toggleClass("active", Boolean(this.handsFree)).attr({ "aria-pressed": String(Boolean(this.handsFree)), title, "aria-label": title });
	}

	/* In hands-free, a pause after speaking sends the question. Any new words restart the wait. */
	scheduleAutoSend() {
		clearTimeout(this.autoSendTimer);
		if (!this.handsFree) return;
		this.autoSendTimer = setTimeout(() => {
			if (this.handsFree && this.$input.val().trim() && !this.activeTurn) this.send(true);
		}, WALL_E_HANDS_FREE_PAUSE_MS);
	}

	/* $bubble: the reply in the chat being read, marked while it's read. */
	speak(text, $bubble) {
		const said = WallEVoice.toSpeech(text);
		if (!WallEVoice.available || !said) return this.afterSpeaking();
		const reopen = this.reopenMic;
		this.stopSpeaking(); // Cuts off anything still being read, but keeps this reply's plan for the mic.
		this.reopenMic = reopen;
		this.$speakingBubble = $bubble && $bubble.length ? $bubble.addClass("wall-e-speaking") : null;
		const lang = WallEVoice.langOf(said);
		const voice = WallEVoice.voiceFor(lang);
		if (!voice && window.speechSynthesis.getVoices().length && !this.warnedNoVoice) {
			this.warnedNoVoice = true;
			frappe.show_alert({ message: lang === "ar-SA" ? __("This device has no Arabic voice installed, so replies may be read with the wrong accent.") : __("This device has no English voice installed."), indicator: "orange" }, 8);
		}
		const parts = WallEVoice.chunks(said);
		const run = (this.speechRun = (this.speechRun || 0) + 1);
		this.speaking = true;
		this.updateMood();
		parts.forEach((part, i) => {
			const u = new SpeechSynthesisUtterance(part);
			u.lang = lang;
			if (voice) u.voice = voice;
			u.onstart = () => this.speechRun === run && this.showCaption(part);
			if (i === parts.length - 1) {
				u.onend = u.onerror = () => {
					if (this.speechRun !== run) return;
					this.speaking = false;
					this.clearSpeechMarks();
					this.updateMood();
					this.afterSpeaking();
				};
			}
			window.speechSynthesis.speak(u);
		});
	}

	stopSpeaking() {
		this.speechRun = (this.speechRun || 0) + 1; // The cancelled utterances' end events are ignored.
		this.reopenMic = false;
		if (this.speaking && WallEVoice.available) window.speechSynthesis.cancel();
		this.speaking = false;
		this.clearSpeechMarks();
	}

	/* The sentence WALL-E is saying now, under the chat, so it can be followed when the reply is long
	 * or scrolled away. */
	showCaption(part) {
		if (!this.$caption) return;
		this.$caption.empty().append($('<span class="wall-e-caption-icon" aria-hidden="true"></span>').html(WALL_E_VOICE_ICON), $("<span></span>").text(part)).prop("hidden", false);
	}

	clearSpeechMarks() {
		if (this.$caption) this.$caption.prop("hidden", true).empty();
		if (this.$speakingBubble) this.$speakingBubble.removeClass("wall-e-speaking");
		this.$speakingBubble = null;
	}

	/* ---------- What the person is saying ----------
	 * Shown in the chat as their own bubble while they speak, so both sides of a spoken conversation
	 * read like a chat. It becomes the real message when it's sent. Until then it's also in the text
	 * box, where it can be corrected.
	 */
	showHeard(text, note) {
		this.heard = { text: String(text || "").trim(), note: note || "" };
		this.renderHeard();
	}

	clearHeard() {
		this.heard = null;
		if (!this.$stream) return;
		this.$stream.find(".wall-e-heard").remove();
		if (!this.current && !this.$stream.children().length) this.renderEmpty();
	}

	renderHeard() {
		if (!this.$stream) return;
		this.$stream.find(".wall-e-heard").remove();
		const h = this.heard;
		if (!h || (!h.text && !h.note)) return;
		const $bubble = $('<div class="wall-e-bubble" dir="auto"></div>');
		if (h.text) $bubble.append($("<span></span>").text(h.text));
		if (h.note) $bubble.append($('<span class="wall-e-heard-note"></span>').text(h.note));
		this.$stream.find(".wall-e-empty").remove();
		$('<div class="wall-e-msg user wall-e-heard"></div>').append($bubble).appendTo(this.$stream);
		this.scroll();
	}

	/* A spoken question gets the mic back once its answer has been read. A typed one doesn't. */
	afterSpeaking() {
		if (this.reopenMic && this.handsFree && !this.activeTurn) {
			this.reopenMic = false;
			if (this.Recognition && !this.liveFailed) this.startTalking();
			else if (this.canRecord) this.startRecording();
		}
		this.reopenMic = false;
	}

	useRecordingMic() {
		this.$mic.attr("title", __("Speak your question in any language. The audio stays on your server and isn't saved."));
	}

	async startRecording() {
		if (this.$input.prop("disabled") || this.transcribing || this.requestingMic) return;
		this.requestingMic = true;
		let stream;
		try {
			stream = await navigator.mediaDevices.getUserMedia({ audio: true });
		} catch (e) {
			const message = e.name === "NotFoundError" ? __("No microphone was found.") : __("The browser blocked the microphone. Allow it for this site in the browser's settings.");
			frappe.show_alert({ message, indicator: "red" });
			return;
		} finally {
			this.requestingMic = false;
		}
		const chunks = [];
		const rec = new MediaRecorder(stream);
		rec.ondataavailable = (ev) => ev.data.size && chunks.push(ev.data);
		rec.onstop = () => {
			clearTimeout(this.recordTimer);
			stream.getTracks().forEach((track) => track.stop());
			if (this.recorder === rec) {
				this.recorder = null;
				this.setListening(false);
				this.uploadSpeech(new Blob(chunks, { type: rec.mimeType }));
			}
		};
		this.recorder = rec;
		this.setListening(true);
		this.showHeard("", __("Listening..."));
		rec.start();
		this.recordTimer = setTimeout(() => rec.state === "recording" && rec.stop(), 60000);
	}

	async uploadSpeech(blob) {
		this.transcribing = true;
		this.$mic.prop("disabled", true).addClass("transcribing");
		this.showHeard("", __("Turning your speech into text..."));
		this.updateMood();
		const messages = {
			no_audio: __("No audio was recorded. Try again."),
			too_long: __("That recording was too long. Try a shorter one."),
			busy: __("WALL-E is busy with other recordings. Try again shortly."),
			rate_limited: __("Too many recordings. Wait a minute and try again."),
		};
		let problem = null;
		try {
			const form = new FormData();
			form.append("audio", blob, "speech");
			const response = await fetch(`/api/method/${WALL_E_API}speech.transcribe`, {
				method: "POST",
				body: form,
				headers: { "X-Frappe-CSRF-Token": frappe.csrf_token, Accept: "application/json" },
			});
			const result = response.ok ? (await response.json()).message : { error_code: "failed" };
			if (result.error_code) {
				problem = messages[result.error_code] || __("Your speech couldn't be turned into text. Try again, or type your question.");
			} else if (!result.text) {
				problem = __("WALL-E didn't catch that. Try again.");
			} else {
				const current = this.$input.val();
				this.setDictated(current + (current && !/\s$/.test(current) ? " " : "") + result.text);
				this.$input.focus();
				if (this.handsFree) this.send(true);
				else this.clearHeard(); // It's in the text box, to check and send.
			}
		} catch (e) {
			problem = __("Your speech couldn't be turned into text. Try again, or type your question.");
		} finally {
			this.transcribing = false;
			this.$mic.prop("disabled", false).removeClass("transcribing");
			this.updateMood();
		}
		if (problem) {
			this.clearHeard();
			frappe.show_alert({ message: problem, indicator: "orange" });
		}
	}

	setListening(on) {
		this.$mic.toggleClass("listening", on).attr("aria-pressed", String(on));
		this.updateMood();
	}

	/* What the corner robot shows. Listening and working last as long as they're true. */
	updateMood() {
		if (this.onMood) this.onMood(this.recognition || this.recorder ? "listening" : this.activeTurn || this.transcribing ? "working" : this.speaking ? "happy" : this.flash || "idle");
	}

	flashMood(mood) {
		clearTimeout(this.flashTimer);
		this.flash = mood;
		this.updateMood();
		this.flashTimer = setTimeout(() => {
			this.flash = null;
			this.updateMood();
		}, 3000);
	}

	/* From the database, so the reaction also happens if socket events were missed. */
	reactToFinish(turn) {
		if (!turn) return;
		if (turn.status === "Failed" || ["refusal", "max_tokens", "iteration_limit"].includes(turn.stop)) this.flashMood("sad");
		else if (turn.status === "Completed") this.flashMood("happy");
	}

	setDictated(text) {
		this.dictating = true;
		this.$input.val(text).trigger("input");
		this.dictating = false;
	}

	startMic(Recognition) {
		if (this.$input.prop("disabled")) return;
		if (!window.isSecureContext) {
			frappe.msgprint(__("The browser only allows the microphone on HTTPS or localhost. Ask an admin to enable HTTPS for this site."));
			return;
		}
		const rec = new Recognition();
		rec.lang = wallESpeechLang();
		rec.continuous = true;
		rec.interimResults = true;
		const base = this.$input.val();
		const gap = base && !/\s$/.test(base) ? " " : "";
		let spoken = "";
		let interim = "";
		let fatal = false;
		let switchToRecording = false;
		let everStarted = false;
		let startedAt = 0;
		let quickEnds = 0;
		const begin = () => {
			startedAt = Date.now();
			rec.start();
		};
		rec.onstart = () => {
			everStarted = true;
		};
		rec.onresult = (ev) => {
			if (this.recognition !== rec) return;
			interim = "";
			for (let i = ev.resultIndex; i < ev.results.length; i++) {
				if (ev.results[i].isFinal) spoken += ev.results[i][0].transcript;
				else interim += ev.results[i][0].transcript;
			}
			quickEnds = 0;
			this.keepMicOpen();
			this.setDictated(base + gap + spoken + interim);
			this.showHeard(base + gap + spoken + interim);
			this.scheduleAutoSend();
		};
		rec.onerror = (ev) => {
			// Silence is normal here: the browser ends the session and onend opens a new one.
			if (ev.error === "no-speech" || ev.error === "aborted") return;
			fatal = true;
			if ((ev.error === "network" || ev.error === "service-not-allowed") && this.canRecord) {
				switchToRecording = true; // Done in onend, once this session has let go of the microphone.
				return;
			}
			const messages = {
				"not-allowed": __("The browser blocked the microphone. Allow it for this site in the browser's settings."),
				"service-not-allowed": __("The browser blocked the microphone. Allow it for this site in the browser's settings."),
				"audio-capture": __("No microphone was found."),
				network: __("The browser's speech service couldn't be reached. Check the internet connection."),
				"language-not-supported": __("This browser can't recognise that language."),
			};
			if (messages[ev.error]) frappe.show_alert({ message: messages[ev.error], indicator: "red" });
		};
		rec.onend = () => {
			if (this.recognition !== rec) return;
			// Some browsers offer speech recognition but have no service behind it: the session ends at
			// once, without starting or giving an error. Treat that like a service that can't be reached.
			if (!everStarted && !fatal && this.canRecord) switchToRecording = true;
			else if (!everStarted && !fatal) {
				fatal = true;
				frappe.show_alert({ message: __("The browser's speech service isn't working, so the microphone can't be used here. Type your question instead."), indicator: "red" });
			}
			if (switchToRecording) fatal = true;
			// Words still in progress when the session ended would otherwise be lost.
			spoken += interim;
			interim = "";
			quickEnds = Date.now() - startedAt < 1000 ? quickEnds + 1 : 0;
			// The browser closes the session after a silence, but the person hasn't finished until they press the mic.
			if (this.micWanted && !fatal && quickEnds < 3) {
				if (spoken && !/\s$/.test(spoken)) spoken += " ";
				try {
					return begin();
				} catch (e) {
					// Falls through and closes the mic.
				}
			}
			this.recognition = null;
			this.micWanted = false;
			clearTimeout(this.micIdleTimer);
			this.setListening(false);
			if (!this.sendingSpeech) this.clearHeard(); // Not sent: the words wait in the text box.
			this.$input.focus();
			if (switchToRecording) {
				// Whisper on this server takes over, and keeps recording until the mic is pressed again.
				this.liveFailed = true;
				this.useRecordingMic();
				frappe.show_alert({ message: __("Live typing isn't working in this browser, so WALL-E is recording instead. Press the mic when you finish, and your words will appear."), indicator: "orange" }, 8);
				this.startRecording();
			}
		};
		this.recognition = rec;
		this.micWanted = true;
		this.keepMicOpen();
		this.setListening(true);
		if (!base) this.showHeard("", __("Listening..."));
		try {
			begin();
		} catch (e) {
			this.recognition = null;
			this.micWanted = false;
			clearTimeout(this.micIdleTimer);
			this.setListening(false);
			frappe.show_alert({ message: __("The microphone couldn't start. Try again."), indicator: "red" });
		}
	}

	/* The audio goes to the browser's speech service, so a forgotten mic mustn't stay open for good. */
	keepMicOpen() {
		clearTimeout(this.micIdleTimer);
		this.micIdleTimer = setTimeout(() => this.stopMic(), WALL_E_MIC_IDLE_MS);
	}

	stopMic() {
		clearTimeout(this.micIdleTimer);
		this.micWanted = false;
		if (this.recognition) this.recognition.stop();
	}

	abortMic() {
		if (!this.sendingSpeech) this.clearHeard();
		if (this.recorder) {
			const recording = this.recorder;
			this.recorder = null; // Its stop handler sees this and throws the audio away.
			this.setListening(false);
			recording.stop();
		}
		const rec = this.recognition;
		if (!rec) return;
		this.recognition = null;
		this.micWanted = false;
		clearTimeout(this.micIdleTimer);
		this.setListening(false);
		rec.abort();
	}

	renderUsage() {
		const { tokens_used: used, token_cap: cap } = this.boot;
		const fmt = (n) => Number(n || 0).toLocaleString();
		this.$root.find(".wall-e-usage").text(cap ? __("{0} of {1} tokens this month", [fmt(used), fmt(cap)]) : __("{0} tokens this month", [fmt(used)]));
	}

	renderEmpty() {
		this.$stream.html(`<div class="wall-e-empty" dir="auto"><h4>${__("What would you like to know?")}</h4><p>${__("WALL-E works with every app installed here, including your custom apps, and sees only what you can see.")}</p></div>`);
	}

	async loadConversations() {
		const rows = (await this.call("chat.list_conversations", {}, "GET")).message || [];
		const e = WallEMarkdown.escape;
		this.$list.html(
			rows
				.map(
					(r) => `<div class="wall-e-conv ${r.name === this.current ? "active" : ""}" data-name="${e(r.name)}">
						<span class="wall-e-conv-title" dir="auto">${e(r.title || __("New chat"))}</span>
						<button class="wall-e-conv-del" title="${__("Delete")}" aria-label="${__("Delete")}">×</button>
					</div>`
				)
				.join("")
		);
		this.$list.find(".wall-e-conv").on("click", (ev) => this.openConversation($(ev.currentTarget).data("name")));
		this.$list.find(".wall-e-conv-del").on("click", (ev) => {
			ev.stopPropagation();
			this.deleteChat($(ev.currentTarget).closest(".wall-e-conv").data("name"));
		});
		return rows;
	}

	newChat() {
		this.abortMic();
		this.clearHeard();
		this.stopSpeaking();
		clearTimeout(this.autoSendTimer);
		this.current = null;
		WallEPrefs.remove(`last:${frappe.session.user}`);
		this.$cards = null;
		this.$liveArea = null;
		this.setBusy(null);
		this.renderEmpty();
		this.$list.find(".active").removeClass("active");
		this.$input.prop("disabled", false).attr("placeholder", __("Ask about anything in your system")).focus();
	}

	deleteChat(name) {
		frappe.confirm(__("Delete this chat?"), async () => {
			await this.call("chat.delete_conversation", { conversation: name });
			if (this.current === name) this.newChat();
			this.loadConversations();
		});
	}

	async openConversation(name) {
		this.current = name;
		WallEPrefs.set(`last:${frappe.session.user}`, name);
		this.$list.find(".wall-e-conv").each((_i, el) => $(el).toggleClass("active", $(el).data("name") === name));
		const data = (await this.call("chat.get_messages", { conversation: name }, "GET")).message;
		if (this.current !== name) return;
		this.renderMessages(data);
	}

	renderMessages(data) {
		const e = WallEMarkdown.escape;
		const html = [];
		const pendingToolChips = [];
		for (const m of data.messages) {
			if (m.role === "user") {
				const files = (m.files || []).length ? `<div class="wall-e-files">${m.files.map((f) => `<span class="wall-e-file">📎 ${e(f)}</span>`).join("")}</div>` : "";
				html.push(`<div class="wall-e-msg user"><div class="wall-e-bubble" dir="auto">${files}${e(m.text)}</div></div>`);
			} else {
				pendingToolChips.push(...(m.tools || []));
				if (m.text) {
					const chips = pendingToolChips.length
						? `<div class="wall-e-chips">${[...new Set(pendingToolChips)].map((t) => `<span class="wall-e-chip">${e(t)}</span>`).join("")}</div>`
						: "";
					pendingToolChips.length = 0;
					html.push(`<div class="wall-e-msg assistant">${chips}<div class="wall-e-bubble">${WallEMarkdown.render(m.text)}</div></div>`);
				}
			}
		}
		this.$stream.html(html.join(""));
		WallEChart.draw(this.$stream);
		this.$cards = $('<div class="wall-e-cards"></div>').appendTo(this.$stream);
		this.$liveArea = $('<div class="wall-e-live"></div>').appendTo(this.$stream);
		this.cards = data.cards || [];
		const justFinished = this.activeTurn && !data.active_turn && this.busyFor === this.current;
		this.setBusy(data.active_turn);
		if (justFinished) {
			this.reactToFinish(data.last_turn);
			// The corner panel and the full page can show the same chat. Only the one on screen speaks.
			if (this.handsFree && this.$root.is(":visible")) this.speakLastReply(data);
		}
		this.renderCards();
		if (data.read_only || data.full) {
			const reason = data.read_only ? __("WALL-E was upgraded, so this chat is read-only. Start a new chat.") : __("This chat has reached its size limit. Start a new chat.");
			this.abortMic();
			this.$input.prop("disabled", true).attr("placeholder", reason);
			this.$send.prop("disabled", true);
		} else {
			this.$input.prop("disabled", false).attr("placeholder", __("Ask about anything in your system"));
		}
		this.showLastTurnProblem(data.last_turn);
		this.renderHeard();
		this.scroll();
	}

	/* The reply just finished: the assistant text after the last question, or what went wrong. */
	speakLastReply(data) {
		const msgs = data.messages || [];
		const lastUser = msgs.map((m) => m.role).lastIndexOf("user");
		const text = msgs.slice(lastUser + 1).filter((m) => m.role !== "user" && m.text).map((m) => m.text).join("\n");
		const turn = data.last_turn;
		const cards = (this.cards || []).filter((c) => c.status === "Pending").length;
		let said = text;
		if (!said && turn && turn.status === "Failed") said = __("Sorry, that request failed.");
		if (cards) said += `\n${__("Please check the card on screen and confirm it.")}`;
		if (said) this.speak(said, this.$stream && this.$stream.find(".wall-e-msg.assistant:not(.wall-e-heard)").last());
		else this.afterSpeaking();
	}

	/* Comes from the database, so it still shows if socket events were missed. */
	showLastTurnProblem(turn) {
		if (!turn || this.activeTurn) return;
		if (turn.status === "Failed") {
			this.showError(__(WALL_E_ERRORS[turn.error_code] || "That request failed.") + ` (${turn.error_code})`);
		} else if (turn.stop === "refusal") {
			this.showError(__("WALL-E declined to answer that."));
		} else if (turn.stop === "max_tokens") {
			this.showError(__("The reply hit its length limit and was cut off."));
		} else if (turn.stop === "iteration_limit") {
			this.showError(__("WALL-E stopped after too many steps. Try a narrower question."));
		}
	}

	renderCards() {
		const e = WallEMarkdown.escape;
		const busy = !!this.activeTurn;
		const value = (v) => e(v === null || v === undefined ? "" : v);
		this.$cards.html(
			(this.cards || [])
				.map((c) => {
					const title = c.title ? e(c.title) : c.is_update ? __("Change {0} {1}", [e(c.doctype), e(c.name)]) : __("Create {0}", [e(c.doctype)]);
					const warn = c.warn
						? `<div class="wall-e-card-warn">${e(c.warn)}</div>`
						: c.is_live
						? `<div class="wall-e-card-warn">${__("This DocType has no draft stage, so the change goes live when you confirm.")}</div>`
						: `<div class="wall-e-card-warn">${__("This is saved as a draft. It won't be submitted.")}</div>`;
					const head = c.is_update ? `<tr><th>${__("Field")}</th><th>${__("Current")}</th><th>${__("New")}</th></tr>` : `<tr><th>${__("Field")}</th><th>${__("Value")}</th></tr>`;
					const rows = c.fields
						.map((f) => (c.is_update ? `<tr><td>${e(f.label)}</td><td>${value(f.current)}</td><td>${value(f.value)}</td></tr>` : `<tr><td>${e(f.label)}</td><td>${value(f.value)}</td></tr>`))
						.join("");
					const tables = c.tables
						.map(
							(t) =>
								`<div><b>${e(t.label)}</b></div><table><tr>${t.columns.map((x) => `<th>${e(x)}</th>`).join("")}</tr>${t.rows
									.map((r) => `<tr>${r.map((x) => `<td>${value(x)}</td>`).join("")}</tr>`)
									.join("")}</table>`
						)
						.join("");
					let footer;
					if (c.status === "Pending") {
						footer = `<div class="wall-e-card-actions">
							<button class="btn btn-primary btn-sm wall-e-confirm" data-action="${e(c.action)}" ${busy ? "disabled" : ""}>${__("Confirm")}</button>
							<button class="btn btn-default btn-sm wall-e-reject" data-action="${e(c.action)}" ${busy ? "disabled" : ""}>${__("Reject")}</button></div>`;
					} else {
						const error = c.result && c.result.error ? `: ${e(c.result.error)}` : "";
						footer = `<div class="wall-e-card-note"><b>${__(c.status)}</b>${error}</div>`;
					}
					return `<div class="wall-e-card">
						<div class="wall-e-card-title">${title}</div>${warn}
						<table>${head}${rows}</table>${tables}
						<div class="wall-e-card-note">${__("Assistant's note")}: ${e(c.note)}</div>${footer}</div>`;
				})
				.join("")
		);
		this.$cards.find(".wall-e-confirm").on("click", (ev) => this.decide(ev, "confirm"));
		this.$cards.find(".wall-e-reject").on("click", (ev) => this.decide(ev, "reject"));
	}

	async decide(ev, what) {
		const name = $(ev.currentTarget).data("action");
		this.$cards.find(`button[data-action="${name}"]`).prop("disabled", true);
		const card = this.cards.find((c) => c.action === name);
		const args = what === "confirm" ? { action: name, card_hash: card.card_hash } : { action: name };
		try {
			const res = (await this.call(`actions.${what}`, args)).message;
			if (res.retry) frappe.show_alert({ message: __("WALL-E is still working. Try again in a moment."), indicator: "orange" });
		} finally {
			await this.openConversation(this.current);
		}
	}

	setBusy(turn) {
		this.activeTurn = turn || null;
		if (turn) this.busyFor = this.current;
		this.updateMood();
		this.$send.toggle(!turn).prop("disabled", false);
		this.$stop.toggle(!!turn);
		if (this.$cards) this.$cards.find("button").prop("disabled", !!turn);
		this.watchTurn(!!turn);
		if (!turn) {
			this.live = "";
			this.chips = [];
			if (this.$liveArea) this.$liveArea.empty();
		} else {
			this.renderLive();
		}
	}

	/* Socket events only make the page feel live. If they don't arrive, polling still finishes the turn. */
	watchTurn(on) {
		clearInterval(this.poll);
		this.poll = null;
		if (!on) return;
		this.poll = setInterval(async () => {
			if (!this.current) return;
			const data = (await this.call("chat.get_messages", { conversation: this.current }, "GET")).message;
			if (!data.active_turn && this.activeTurn) {
				this.renderMessages(data);
				this.loadConversations();
				this.refreshUsage();
			}
		}, frappe.realtime.socket && frappe.realtime.socket.connected ? 4000 : 1500); // Without live updates, this is what finishes the reply.
	}

	renderLive() {
		if (!this.$liveArea) return;
		const e = WallEMarkdown.escape;
		const chips = this.chips.length
			? `<div class="wall-e-chips">${this.chips.map((c) => `<span class="wall-e-chip ${c.bad ? "bad" : ""}">${e(c.label)}</span>`).join("")}</div>`
			: "";
		const body = this.live ? `<div class="wall-e-bubble">${WallEMarkdown.render(this.live)}</div>` : `<div class="wall-e-status">${__("Working...")}</div>`;
		this.$liveArea.html(`<div class="wall-e-msg assistant">${chips}${body}</div>`);
		this.scroll();
	}

	scroll() {
		const el = this.$stream[0];
		el.scrollTop = el.scrollHeight;
	}

	onEvent(ev) {
		if (!ev || ev.conversation !== this.current) return;
		switch (ev.kind) {
			case "turn_started":
				this.activeTurn = ev.turn;
				this.setBusy(ev.turn);
				break;
			case "text_delta":
				this.live += ev.text;
				this.renderLive();
				break;
			case "text_reset":
				this.live = "";
				this.renderLive();
				break;
			case "tool_started":
				// Text written alongside a tool call is a working note. It isn't shown again.
				this.live = "";
				this.chips.push({ label: ev.subject ? `${ev.tool}: ${ev.subject}` : ev.tool, tool: ev.tool });
				this.renderLive();
				break;
			case "tool_finished": {
				if (!["ok", "parked"].includes(ev.outcome)) {
					const chip = [...this.chips].reverse().find((c) => c.tool === ev.tool);
					if (chip) chip.bad = true;
				}
				this.renderLive();
				break;
			}
			case "action_pending":
				break; // Shown when the turn finishes, when it can be decided.
			case "turn_finished":
				this.openConversation(this.current);
				this.loadConversations();
				this.refreshUsage();
				break;
			case "turn_failed":
				this.openConversation(this.current);
				break;
		}
	}

	async refreshUsage() {
		this.boot = (await this.call("chat.bootstrap", {}, "GET")).message;
		this.renderUsage();
	}

	showError(text) {
		$(`<div class="wall-e-error" dir="auto"></div>`).text(text).appendTo(this.$stream);
		this.scroll();
	}

	/* viaVoice: sent by a pause in hands-free, so the mic opens again after the reply is read. */
	async send(viaVoice) {
		const text = this.$input.val().trim();
		clearTimeout(this.autoSendTimer);
		const files = (this.files || []).filter((f) => f.name);
		if ((!text && !files.length) || this.activeTurn) return;
		if ((this.files || []).some((f) => f.uploading)) return frappe.show_alert({ message: __("Wait for the files to finish uploading."), indicator: "orange" });
		this.sendingSpeech = true;
		this.abortMic();
		this.sendingSpeech = false;
		this.stopSpeaking();
		this.reopenMic = viaVoice === true;
		this.$send.prop("disabled", true);
		this.showHeard(text, files.length ? `📎 ${files.length}` : "");
		this.$stream.find(".wall-e-heard").addClass("sending");
		try {
			if (!this.current) {
				const conv = (await this.call("chat.create_conversation", {})).message;
				this.current = conv.name;
				await this.openConversation(conv.name);
			}
			const requestId = frappe.utils.get_random(16);
			const res = (
				await this.call("chat.send_message", {
					conversation: this.current,
					text,
					client_request_id: requestId,
					// Hands-free replies are read aloud, so WALL-E keeps them short and speakable.
					spoken: this.handsFree ? 1 : 0,
					files: JSON.stringify(files.map((f) => f.name)),
				})
			).message;
			this.$input.val("").trigger("input");
			this.files = [];
			this.renderFiles();
			this.heard = null; // The saved message takes its place.
			await this.openConversation(this.current);
			if (res.turn) this.setBusy(res.turn);
			this.loadConversations();
		} finally {
			this.$send.prop("disabled", false);
			if (this.heard) this.clearHeard(); // Not sent: the text is still in the box.
		}
	}

	async stop() {
		if (this.activeTurn) await this.call("chat.cancel_turn", { turn: this.activeTurn });
	}
}
window.WallEApp = WallEApp;

/* ---------- Corner button and chat panel ----------
 * Loaded on every Desk page. It only shows for people who can use WALL-E, and the panel floats
 * over the page, so they can read a record while they ask about it.
 */
const WallELauncher = {
	init() {
		const user = frappe.session && frappe.session.user;
		// Shown to everyone signed in. Someone who can't chat, such as Administrator, sees the reason in the panel.
		if (this.$button || !user || user === "Guest") return;
		const label = __("Open WALL-E");
		this.$button = $(`<button type="button" class="wall-e-launcher" title="${label}" aria-label="${label}" data-mood="idle">${WALL_E_BOT}</button>`).appendTo("body");
		this.$button.on("click", () => this.toggle());
		frappe.router.on("change", () => this.syncRoute());
		document.addEventListener("visibilitychange", () => this.syncWake());
		frappe.realtime.on("wall_e:alert", (ev) => this.onAlert(ev));
		frappe.realtime.on("wall_e:wake", (ev) => this.onWake(ev));
		this.syncRoute();
	},

	/* An alert found something. Every open tab shows it; only the one on screen reads it aloud. */
	onAlert(ev) {
		if (!ev || !ev.conversation) return;
		const e = WallEMarkdown.escape;
		const text = String(ev.text || "").replace(/```[\s\S]*?```/g, "").replace(/[*_#`|]/g, "").slice(0, 280);
		const href = `/app/wall-e?chat=${encodeURIComponent(ev.conversation)}`;
		frappe.show_alert({ message: `<b>WALL-E: ${e(ev.title)}</b><br>${e(text)}<br><a href="${e(href)}">${__("Open")}</a>`, indicator: "orange" }, 20);
		this.setMood("happy");
		const handsFree = WallEPrefs.get(`handsfree:${frappe.session.user}`) === "1";
		const onPage = this.onChatPage();
		const app = onPage ? window.wall_e_app : this.app;
		const busy = app && (app.speaking || app.recognition || app.recorder || app.activeTurn || app.transcribing);
		if (!handsFree || !WallEVoice.available || document.visibilityState !== "visible" || busy) return;
		// Read aloud in the chat itself, so the words are on screen and it can be answered by voice.
		const show = async (target) => {
			if (!target) return;
			await target.startup;
			if (!target.ready) return;
			await target.openConversation(ev.conversation);
			target.speak(`${ev.title}. ${ev.text}`, target.$stream.find(".wall-e-msg.assistant").last());
		};
		if (onPage) show(app);
		else this.open().then(() => show(this.app));
	},

	/* The desktop app heard "Hello WALL-E". A tab that's on screen answers, so the app doesn't
	 * open another one. Woken by voice, the chat carries on by voice. */
	onWake(ev) {
		if (!ev || !ev.token || document.visibilityState !== "visible") return;
		frappe.call({ method: `${WALL_E_API}chat.wake_ack`, args: { token: ev.token }, type: "POST", freeze: false });
		// Already talking: the desktop app may have heard WALL-E's own voice say its name.
		const busy = (app) => app && (app.speaking || app.recognition || app.recorder);
		if (busy(this.onChatPage() ? window.wall_e_app : this.isOpen && this.app)) return;
		const talk = (app) => {
			if (!app) return;
			if (WallEVoice.available && !app.handsFree) {
				app.handsFree = true; // For this visit only. The button still shows the saved choice next time.
				if (app.$voice) app.renderVoice();
			}
			app.startTalking();
		};
		if (this.onChatPage()) talk(window.wall_e_app);
		else this.open().then(() => talk(this.app));
	},

	/* ---------- "Hello WALL-E" ----------
	 * Off until the person switches it on, because while it's on the browser's speech service hears
	 * what's said near the computer. It listens only in the tab on screen and only while the panel
	 * is closed, since a browser runs one speech session at a time and the chat's mic needs it.
	 */
	wakeKey() {
		return `wake:${frappe.session.user}`;
	},

	wakeOn() {
		return WallEPrefs.get(this.wakeKey()) === "1";
	},

	syncWake() {
		const want =
			this.wakeOn() && !this.wakeFailed && WALL_E_RECOGNITION && window.isSecureContext && !this.isOpen && !this.onChatPage() && document.visibilityState === "visible";
		this.$button.toggleClass("wake", Boolean(want));
		if (want && !this.wakeRec) this.startWake();
		else if (!want && this.wakeRec) {
			const rec = this.wakeRec;
			this.wakeRec = null;
			rec.abort();
		}
	},

	startWake() {
		const rec = new WALL_E_RECOGNITION();
		rec.lang = wallESpeechLang();
		rec.continuous = true;
		rec.interimResults = true;
		let woke = false;
		let everStarted = false;
		const startedAt = Date.now();
		rec.onstart = () => {
			everStarted = true;
		};
		rec.onresult = (ev) => {
			if (this.wakeRec !== rec || woke) return;
			let heard = "";
			for (let i = ev.resultIndex; i < ev.results.length; i++) heard += ev.results[i][0].transcript;
			if (WALL_E_WAKE.test(heard)) {
				woke = true;
				rec.abort(); // The chat's mic can only start once this session has ended.
			}
		};
		rec.onerror = (ev) => {
			if (ev.error === "no-speech" || ev.error === "aborted") return;
			this.wakeFailed = true;
			const messages = {
				"not-allowed": __("\"Hello WALL-E\" needs the microphone. Allow it for this site in the browser's settings."),
				"service-not-allowed": __("\"Hello WALL-E\" needs the microphone. Allow it for this site in the browser's settings."),
				"audio-capture": __("No microphone was found, so \"Hello WALL-E\" is paused."),
				network: __("The browser's speech service couldn't be reached, so \"Hello WALL-E\" is paused."),
			};
			frappe.show_alert({ message: messages[ev.error] || __("\"Hello WALL-E\" stopped listening."), indicator: "orange" });
		};
		rec.onend = () => {
			if (this.wakeRec !== rec) return;
			this.wakeRec = null;
			if (woke) {
				this.open().then(() => this.app.startTalking());
				return;
			}
			// Sessions end after a silence, so start another, unless they keep ending straight away.
			this.wakeQuickEnds = Date.now() - startedAt < 1000 ? (this.wakeQuickEnds || 0) + 1 : 0;
			// A session that never started means the browser has no working speech service.
			if (!this.wakeFailed && (!everStarted || this.wakeQuickEnds >= 3)) {
				this.wakeFailed = true;
				frappe.show_alert({ message: __("\"Hello WALL-E\" can't listen in this browser, because its speech service isn't responding. You can still click the robot."), indicator: "orange" }, 8);
			}
			this.syncWake();
		};
		this.wakeRec = rec;
		try {
			rec.start();
		} catch (e) {
			this.wakeRec = null;
			this.wakeFailed = true;
			this.$button.removeClass("wake");
		}
	},

	/* Why "Hello WALL-E" can't work here, or null if it can. The button always shows, so people
	 * on a phone or another browser learn why instead of wondering where it went. */
	wakeUnavailable() {
		if (!WALL_E_RECOGNITION) return __("\"Hello WALL-E\" needs speech recognition, which this browser doesn't have. Use Chrome, Edge or Safari.");
		if (!window.isSecureContext) return __("\"Hello WALL-E\" needs the microphone, which browsers only allow on HTTPS. Ask an admin to open this site over HTTPS.");
		return null;
	},

	toggleWake() {
		const reason = this.wakeUnavailable();
		if (reason) return frappe.show_alert({ message: reason, indicator: "orange" }, 8);
		const on = !this.wakeOn();
		WallEPrefs.set(this.wakeKey(), on ? "1" : "0");
		this.wakeFailed = false;
		this.wakeQuickEnds = 0;
		this.renderWake();
		if (on)
			frappe.show_alert({
				message: __("Say \"Hello WALL-E\" to open the chat. While this is on and the chat is closed, the browser's speech service hears what's said near this computer."),
				indicator: "blue",
			}, 10);
		this.syncWake();
	},

	renderWake() {
		const reason = this.wakeUnavailable();
		const on = !reason && this.wakeOn();
		this.$panel
			.find(".wall-e-panel-wake")
			.toggleClass("active", on)
			.toggleClass("unavailable", Boolean(reason))
			.attr({
				"aria-pressed": String(on),
				"aria-disabled": String(Boolean(reason)),
				title: reason || (on ? __("\"Hello WALL-E\" is on. Click to turn it off.") : __("Turn on \"Hello WALL-E\" to open the chat by voice")),
			});
	},

	onChatPage() {
		return (frappe.get_route() || [])[0] === "wall-e";
	},

	/* The button stays on every page. The full chat page is already the chat, so there the panel
	 * closes, the button shows that page's mood, and clicking it goes to that page's text box. */
	syncRoute() {
		const page = window.wall_e_app;
		if (this.onChatPage()) {
			this.close();
			if (page) {
				page.onMood = (mood) => this.onChatPage() && this.setMood(mood);
				page.updateMood();
			}
		} else {
			this.setMood(this.app ? this.app.flash || (this.app.activeTurn ? "working" : "idle") : "idle");
		}
		this.syncWake();
	},

	build() {
		this.$panel = $(`<div class="wall-e-panel" role="dialog" aria-label="WALL-E">
			<div class="wall-e-panel-head">
				<img src="/assets/wall_e/wall-e.svg?v=1.0.12" alt=""><b>WALL-E</b><span class="wall-e-panel-gap"></span>
				<button type="button" class="btn btn-default btn-xs wall-e-panel-wake">${__("Hello WALL-E")}</button>
				<button type="button" class="btn btn-default btn-xs wall-e-panel-new">${__("New chat")}</button>
				<button type="button" class="btn btn-default btn-xs wall-e-panel-full" title="${__("Open the full page")}" aria-label="${__("Open the full page")}">⤢</button>
				<button type="button" class="btn btn-default btn-xs wall-e-panel-close" title="${__("Close")}" aria-label="${__("Close")}">×</button>
			</div>
			<div class="wall-e-panel-body"></div>
		</div>`).appendTo("body");
		this.app = new WallEApp(this.$panel.find(".wall-e-panel-body"), { onMood: (mood) => this.setMood(mood) });
		this.$panel.find(".wall-e-panel-close").on("click", () => this.close());
		this.$panel.find(".wall-e-panel-wake").on("click", () => this.toggleWake());
		this.renderWake();
		this.$panel.find(".wall-e-panel-new").on("click", () => this.app.ready && this.app.newChat());
		this.$panel.find(".wall-e-panel-full").on("click", () => {
			window.WallEHandoff = this.app.current;
			this.close();
			frappe.set_route("wall-e");
		});
	},

	setMood(mood) {
		const titles = {
			working: __("WALL-E is working"),
			listening: __("WALL-E is listening"),
			happy: __("WALL-E has replied"),
			sad: __("WALL-E hit a problem"),
		};
		const title = titles[mood] || __("Open WALL-E");
		this.$button.attr({ "data-mood": mood, title, "aria-label": title });
	},

	toggle() {
		if (this.onChatPage()) {
			const page = window.wall_e_app;
			if (page && page.$input) page.$input.focus();
			return;
		}
		if (this.isOpen) this.close();
		else this.open();
	},

	open() {
		const first = !this.$panel;
		if (first) this.build();
		this.$panel.addClass("open");
		this.$button.addClass("open");
		this.isOpen = true;
		this.syncWake();
		return (first ? this.app.startup : Promise.resolve()).then(() => this.app.resume());
	},

	close() {
		if (!this.$panel) return;
		this.$panel.removeClass("open");
		this.$button.removeClass("open");
		this.isOpen = false;
		this.app.abortMic();
		this.app.stopSpeaking();
		this.syncWake();
	},
};

window.WallELauncher = WallELauncher;
$(document).on("app_ready", () => WallELauncher.init());
})();
