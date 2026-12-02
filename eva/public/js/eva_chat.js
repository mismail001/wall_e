(() => {
const EVA_API = "eva.api.";
const EVA_MIC_IDLE_MS = 120000;
const EVA_RECOGNITION = window.SpeechRecognition || window.webkitSpeechRecognition;
// The browser's speech service needs the language up front. It follows the person's language in Frappe.
const evaSpeechLang = () => (String(frappe.boot.lang || "").startsWith("ar") ? "ar-SA" : "en-US");
// Speech services spell the name many ways, in either language. The clearest spellings work on their
// own ("Eva", "إيفا"). Ones that are also everyday words, like "ever", need a greeting before them.
const EVA_WAKE = new RegExp(
	[
		String.raw`(?:^|[\s,.!?])(?:eva|evah|eeva|ee[\s-]*va)(?=$|[\s,.!?])`,
		String.raw`(?:hello|hi|hey|helo|hallo)[\s,!.]*(?:ever|iva|ava|eve[\s-]*a|eve|evva)(?=$|[\s,.!?])`,
		String.raw`(?:^|[\s،,.])(?:[اإأ]يفا|[اإأ]يڤا|[اإأ]يفة|[اإأ]يفه)(?=$|[\s،,.!؟?])`,
		String.raw`(?:هلو|هالو|هلا|هاي|مرحبا|أهلا|اهلا|يا)[\s،,]*(?:[اإأ]يفا|[اإأ]يڤا|ايفى|ايفي|افا)(?=$|[\s،,.!؟?])`,
	].join("|"),
	"i"
);

/* ---------- Safe Markdown ----------
 * This renderer is a security control. Model output can be influenced by text stored in records,
 * and an image or an off-site link could carry business data out of the browser. So all input is
 * escaped first, no image syntax exists, and the only links produced are same-site /app/ paths and
 * the user's own exported files.
 */
const EvaMarkdown = {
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
		// Files EVA exported for this user. Same site, private, and named by the server.
		if (/^\/private\/files\/eva-[A-Za-z0-9_.-]+$/.test(raw) && !raw.includes("..")) return raw;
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
			const safe = EvaMarkdown.safeHref(href);
			if (safe && safe.startsWith("/private/files/")) return hold(`<a href="${safe}" download target="_blank" rel="noopener" class="eva-file">⬇ ${label}</a>`);
			return safe ? hold(`<a href="${safe}">${label}</a>`) : `${label} (${href})`;
		});
		s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
		s = s.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,;:!?]|$)/g, "$1<em>$2</em>");
		return s.replace(/\u0000(\d+)\u0000/g, (_m, i) => held[Number(i)]);
	},
	render(text) {
		const lines = EvaMarkdown.escape(text).split("\n");
		const out = [];
		const inline = EvaMarkdown.inline;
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
				// The JSON stays escaped in an attribute. EvaChart.draw parses and checks it.
				if (isChart) out.push(`<div class="eva-chart" data-chart="${code.join("\n")}"></div>`);
				else out.push(`<pre><code>${code.join("\n")}</code></pre>`);
			} else if (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1] || "") && (lines[i + 1] || "").includes("-")) {
				const head = cells(line);
				i += 2;
				const rows = [];
				while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
				out.push(
					`<div class="eva-tablewrap"><table dir="auto"><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>` +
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
window.EvaMarkdown = EvaMarkdown;

/* Charts the model writes as a ```chart block. Only numbers and plain labels get through, so a
 * chart can't carry markup into the page, whatever text a record contained. */
const EvaChart = {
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
		if (!spec || !EvaChart.TYPES.includes(spec.type) || !Array.isArray(spec.labels) || !Array.isArray(spec.datasets)) return null;
		const labels = spec.labels.slice(0, 60).map((l) => EvaChart.plain(l, 40));
		const datasets = spec.datasets
			.slice(0, spec.type === "pie" || spec.type === "percentage" ? 1 : 3)
			.filter((d) => d && Array.isArray(d.values))
			.map((d) => ({ name: EvaChart.plain(d.name, 40), values: labels.map((_l, i) => (Number.isFinite(Number(d.values[i])) ? Number(d.values[i]) : 0)) }));
		if (!labels.length || !datasets.length) return null;
		return { type: spec.type, title: EvaChart.plain(spec.title, 120), labels, datasets };
	},
	draw($scope) {
		$scope.find(".eva-chart:not(.drawn)").each((_i, el) => {
			el.classList.add("drawn");
			const spec = EvaChart.parse(el.getAttribute("data-chart"));
			if (!spec) {
				el.textContent = __("This chart couldn't be drawn.");
				el.classList.add("eva-chart-bad");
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
window.EvaChart = EvaChart;

const EVA_VOICE_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 5 6 9H2v6h4l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14"/></svg>`;

/* Reading replies aloud, with the browser's own voices. Nothing is sent anywhere. */
const EVA_HANDS_FREE_PAUSE_MS = 2000;
const EvaVoice = {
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
		return /[\u0600-\u06FF]/.test(text) ? "ar-SA" : evaSpeechLang() === "ar-SA" && !/[a-z]{3}/i.test(text) ? "ar-SA" : "en-US";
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
window.EvaVoice = EvaVoice;

const EVA_ATTACH_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21 11-8.5 8.5a5 5 0 0 1-7-7L14 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L15 7"/></svg>`;
const EVA_ATTACH_TYPES = ".jpg,.jpeg,.png,.gif,.webp,.pdf,.txt,.csv,.md,.json";
const EVA_MAX_FILES = 5;

const EVA_MIC_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>`;

/* The corner robot. It's inline, not an image, so the page's CSS can change how it moves. */
const EVA_BOT = `<svg class="ebot" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
	<defs>
		<linearGradient id="ebot-shell-g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#5eead4"/><stop offset=".55" stop-color="#14b8a6"/><stop offset="1" stop-color="#0f766e"/></linearGradient>
		<linearGradient id="ebot-body-g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2dd4bf"/><stop offset="1" stop-color="#0f766e"/></linearGradient>
		<clipPath id="ebot-face"><rect x="15" y="14" width="34" height="21" rx="10.5"/></clipPath>
	</defs>
	<ellipse class="ebot-shadow" cx="32" cy="59" rx="12" ry="2.2"/>
	<g class="ebot-all">
		<path class="ebot-wave ebot-wave-1" d="M6 16a12 12 0 0 0 0 14M58 16a12 12 0 0 1 0 14"/>
		<path class="ebot-wave ebot-wave-2" d="M2 12a18 18 0 0 0 0 22M62 12a18 18 0 0 1 0 22"/>
		<circle class="ebot-arm ebot-arm-l" cx="12.5" cy="45" r="3.8"/>
		<circle class="ebot-arm ebot-arm-r" cx="51.5" cy="45" r="3.8"/>
		<rect class="ebot-body" x="17" y="37" width="30" height="18" rx="9" fill="url(#ebot-body-g)"/>
		<rect class="ebot-belly" x="23" y="41" width="18" height="10" rx="5"/>
		<circle class="ebot-chest" cx="32" cy="46" r="3.3"/>
		<circle class="ebot-glint" cx="33.1" cy="44.9" r=".9"/>
		<g class="ebot-head">
			<path class="ebot-stalk" d="M32 9V6.8"/>
			<path class="ebot-light" d="M32 .4l1.35 2.25L35.6 4l-2.25 1.35L32 7.6l-1.35-2.25L28.4 4l2.25-1.35z"/>
			<rect class="ebot-ear" x="5.5" y="18" width="5" height="12" rx="2.5"/>
			<rect class="ebot-ear" x="53.5" y="18" width="5" height="12" rx="2.5"/>
			<rect class="ebot-shell" x="9" y="9" width="46" height="30" rx="15" fill="url(#ebot-shell-g)"/>
			<path class="ebot-shine" d="M16.5 13.2q5-2.8 11-3"/>
			<rect class="ebot-visor" x="15" y="14" width="34" height="21" rx="10.5"/>
			<circle class="ebot-cheek" cx="21" cy="33" r="1.4"/><circle class="ebot-cheek" cx="43" cy="33" r="1.4"/>
			<g class="ebot-eyes">
				<circle class="ebot-eye" cx="24.5" cy="25" r="6.4"/><circle class="ebot-eye" cx="39.5" cy="25" r="6.4"/>
				<g class="ebot-pupils">
					<circle class="ebot-iris" cx="24.5" cy="25" r="3.9"/><circle class="ebot-iris" cx="39.5" cy="25" r="3.9"/>
					<circle class="ebot-pupil" cx="24.5" cy="25" r="2.1"/><circle class="ebot-pupil" cx="39.5" cy="25" r="2.1"/>
					<circle class="ebot-glint" cx="26" cy="23.4" r="1"/><circle class="ebot-glint" cx="41" cy="23.4" r="1"/>
				</g>
			</g>
			<g clip-path="url(#ebot-face)">
				<rect class="ebot-lid ebot-lid-l" x="16.5" y="14" width="16" height="18"/>
				<rect class="ebot-lid ebot-lid-r" x="31.5" y="14" width="16" height="18"/>
			</g>
			<path class="ebot-brow ebot-brow-l" d="M19.5 16.5h9"/>
			<path class="ebot-brow ebot-brow-r" d="M35.5 16.5h9"/>
			<path class="ebot-smile" d="M18.5 27q6-8 12 0M33.5 27q6-8 12 0"/>
		</g>
	</g>
</svg>`;

/* Conveniences for this browser only, so they must survive blocked or cleared storage. */
const EvaPrefs = {
	get(key) {
		try {
			return window.localStorage.getItem(`eva:${key}`);
		} catch (e) {
			return null;
		}
	},
	set(key, value) {
		try {
			window.localStorage.setItem(`eva:${key}`, value);
		} catch (e) {
			// Only a convenience is lost.
		}
	},
	remove(key) {
		try {
			window.localStorage.removeItem(`eva:${key}`);
		} catch (e) {
			// Only a convenience is lost.
		}
	},
};

const EVA_ERRORS = {
	no_api_key: "No API key is set. An admin can add one in EVA Settings.",
	bad_api_key: "The API key was rejected. An admin needs to check EVA Settings.",
	no_credit: "The model provider account is out of credit or over its quota. An admin needs to top it up.",
	no_model: "No model is chosen. An admin can pick one in EVA Settings.",
	model_not_found: "The model set in EVA Settings isn't available. An admin can choose another one.",
	model_not_allowed: "The API key isn't allowed to use the model set in EVA Settings.",
	rate_limited: "The model provider is rate limiting requests. Try again shortly.",
	connection_error: "Couldn't reach the model provider.",
	timed_out: "That took too long and was stopped.",
	internal_error: "Something went wrong on the server. An admin can check the Error Log.",
	bad_request: "The model provider rejected the request. An admin can check the Error Log.",
	tool_input_truncated: "The reply was too long to finish. Try a narrower request.",
	wrong_user: "This request couldn't run as your user.",
};

class EvaApp {
	constructor(container, options) {
		this.onMood = options && options.onMood;
		this.$root = $('<div class="eva-root"></div>').appendTo(container);
		this.current = null;
		this.activeTurn = null;
		this.live = "";
		this.chips = [];
		this.ready = false;
		frappe.realtime.on("eva:event", (event) => this.onEvent(event));
		this.startup = this.start();
	}

	call(method, args, type) {
		return frappe.call({ method: EVA_API + method, args: args || {}, type: type || "POST", freeze: false });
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
		const last = EvaPrefs.get(`last:${frappe.session.user}`);
		if (last && rows.some((r) => r.name === last)) {
			if (last !== this.current) await this.openConversation(last);
			if (this.$input.prop("disabled")) this.newChat();
		} else if (this.current) {
			this.newChat();
		}
	}

	renderSetup(boot) {
		const e = EvaMarkdown.escape;
		const steps = [];
		if (boot.is_builtin_admin) steps.push(__("You're signed in as Administrator. EVA needs a real user, because Administrator bypasses the permissions it relies on. Sign in with your own account."));
		if (!boot.has_role) steps.push(__("Your user needs the {0} role.", ["<b>EVA User</b>"]));
		if (!boot.enabled) steps.push(__("A System Manager needs to tick Enabled in {0}.", ['<a href="/app/eva-settings">EVA Settings</a>']));
		if (boot.is_system_manager && boot.has_key === false) steps.push(__("Add an API key for {0} in {1}.", [e(boot.provider || "the model provider"), '<a href="/app/eva-settings">EVA Settings</a>']));
		this.$root.html(
			`<div class="eva-setup" dir="auto"><h4>${e(__("EVA isn't ready yet"))}</h4><ul>${steps.map((s) => `<li>${s}</li>`).join("")}</ul></div>`
		);
	}

	renderShell() {
		this.$root.html(`
			<div class="eva">
				<div class="eva-side">
					<div class="eva-side-head"><button class="btn btn-primary btn-sm eva-new">${__("New chat")}</button></div>
					<div class="eva-list"></div>
					<div class="eva-usage" dir="auto"></div>
				</div>
				<div class="eva-main">
					<div class="eva-stream"></div>
					<div class="eva-composer">
						<div class="eva-caption" dir="auto" aria-live="polite" hidden></div>
						<div class="eva-pending-files" dir="auto"></div>
						<div class="eva-composer-inner">
							<button type="button" class="btn btn-default eva-attach" title="${__("Attach an image, PDF or text file")}" aria-label="${__("Attach an image, PDF or text file")}">${EVA_ATTACH_ICON}</button>
							<input type="file" class="eva-file-input" hidden multiple accept="${EVA_ATTACH_TYPES}">
							<textarea class="form-control eva-input" rows="1" dir="auto" maxlength="16000" placeholder="${__("Ask about anything in your system")}"></textarea>
							<button type="button" class="btn btn-default eva-mic" title="${__("Speak your question. Your browser's speech service may process the audio.")}" aria-label="${__("Speak your question")}" aria-pressed="false">${EVA_MIC_ICON}</button>
							<button type="button" class="btn btn-default eva-voice" aria-pressed="false">${EVA_VOICE_ICON}</button>
							<button class="btn btn-primary eva-send">${__("Send")}</button>
							<button class="btn btn-default eva-stop" style="display:none">${__("Stop")}</button>
						</div>
						<div class="eva-composer-foot">
							<select class="eva-model" title="${__("Model for this chat")}" aria-label="${__("Model for this chat")}" hidden></select>
							<div class="eva-disclaimer" dir="auto">${__("EVA can be wrong, so check important figures. It only changes data after you click Confirm.")}</div>
						</div>
					</div>
				</div>
			</div>`);
		this.$list = this.$root.find(".eva-list");
		this.$stream = this.$root.find(".eva-stream");
		this.$input = this.$root.find(".eva-input");
		this.$send = this.$root.find(".eva-send");
		this.$stop = this.$root.find(".eva-stop");
		this.$caption = this.$root.find(".eva-caption");
		this.$model = this.$root.find(".eva-model");
		this.$model.on("change", () => this.changeModel(this.$model.val()));
		this.$root.find(".eva-new").on("click", () => this.newChat());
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
		this.renderModels();
		this.renderEmpty();
	}

	/* ---------- Model per chat ----------
	 * The admin lists the models in EVA Settings. A new chat starts on the one this user picked
	 * last. The server checks every choice again, so this list is only a convenience. */
	models() {
		return (this.boot && this.boot.models) || [];
	}

	modelKey() {
		return `model:${frappe.session.user}`;
	}

	newChatModel() {
		const saved = EvaPrefs.get(this.modelKey());
		const models = this.models();
		if (models.some((m) => m.id === saved)) return saved;
		return (models.find((m) => m.default) || models[0] || {}).id || null;
	}

	renderModels() {
		const models = this.models();
		const e = EvaMarkdown.escape;
		// Labels repeat across providers, so the provider is shown when it isn't obvious.
		const counts = {};
		for (const m of models) counts[m.label] = (counts[m.label] || 0) + 1;
		const providers = new Set(models.map((m) => m.provider));
		this.$model.html(
			models
				.map((m) => {
					const who = providers.size > 1 || counts[m.label] > 1 ? ` · ${m.provider}` : "";
					return `<option value="${e(m.id)}">${e(m.label + who)}</option>`;
				})
				.join("")
		);
		this.$model.prop("hidden", models.length < 2);
		this.showModel();
	}

	showModel() {
		if (!this.$model) return;
		const id = this.current ? this.chatModel : this.newChatModel();
		if (id && this.models().some((m) => m.id === id)) this.$model.val(id);
		this.$model.prop("disabled", Boolean(this.activeTurn));
	}

	async changeModel(id) {
		if (!id) return;
		EvaPrefs.set(this.modelKey(), id);
		if (!this.current) return;
		const conversation = this.current;
		const previous = this.chatModel;
		try {
			const res = (await this.call("chat.set_conversation_model", { conversation, model: id })).message;
			if (this.current === conversation) this.chatModel = res.model;
			const picked = this.models().find((m) => m.id === res.model);
			if (picked) frappe.show_alert({ message: __("This chat now uses {0}.", [picked.label]), indicator: "blue" }, 4);
		} catch (e) {
			if (this.current === conversation) this.chatModel = previous;
		}
		this.showModel();
	}

	/* ---------- Attachments ----------
	 * Uploaded as private files the user owns. The server reads them back only for that user and
	 * passes them to the model as images or documents.
	 */
	setupAttach() {
		this.files = [];
		this.$files = this.$root.find(".eva-pending-files");
		const $input = this.$root.find(".eva-file-input");
		this.$root.find(".eva-attach").on("click", () => $input.trigger("click"));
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
		if (this.files.length >= EVA_MAX_FILES) return frappe.show_alert({ message: __("Attach up to {0} files at a time.", [EVA_MAX_FILES]), indicator: "orange" });
		const ext = (file.name.split(".").pop() || "").toLowerCase();
		if (!EVA_ATTACH_TYPES.split(",").includes(`.${ext}`)) {
			return frappe.show_alert({ message: __("EVA reads images (JPG, PNG, GIF, WebP), PDFs and text files (TXT, CSV, MD, JSON)."), indicator: "orange" }, 8);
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
		const e = EvaMarkdown.escape;
		this.$files.html(
			this.files
				.map((f, i) => `<span class="eva-file ${f.uploading ? "uploading" : ""}">📎 ${e(f.label)}<button type="button" class="eva-file-del" data-i="${i}" aria-label="${__("Remove")}">×</button></span>`)
				.join("")
		);
		this.$files.toggle(this.files.length > 0);
		this.$files.find(".eva-file-del").on("click", (ev) => {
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
		this.$mic = this.$root.find(".eva-mic");
		this.canRecord = Boolean(this.boot.speech && navigator.mediaDevices && window.MediaRecorder);
		const Recognition = EVA_RECOGNITION;
		this.Recognition = Recognition;
		this.setupVoice();
		if (!Recognition && !this.canRecord) {
			this.$mic.hide();
			return;
		}
		this.$mic.on("click", () => {
			if (this.speaking) this.stopSpeaking(); // Talking over EVA interrupts it, like talking over a person.
			if (this.recorder) this.recorder.stop();
			else if (this.recognition) this.stopMic();
			else if (Recognition && !this.liveFailed) this.startMic(Recognition);
			else this.startRecording();
		});
		if (!Recognition) this.useRecordingMic();
	}

	/* After "Hello EVA": ready to type, and listening if live typing works in this browser. */
	startTalking() {
		if (!this.ready || this.$input.prop("disabled")) return;
		this.$input.focus();
		if (!this.recognition && !this.recorder && this.Recognition && !this.liveFailed) this.startMic(this.Recognition);
	}

	/* ---------- Hands-free ----------
	 * When it's on, EVA reads its replies aloud. A question spoken into the mic is sent after a
	 * short pause, and once the reply has been read the mic opens again for the next question.
	 * Off, the mic only fills the text box, as before.
	 */
	handsFreeKey() {
		return `handsfree:${frappe.session.user}`;
	}

	setupVoice() {
		this.$voice = this.$root.find(".eva-voice");
		if (!EvaVoice.available) {
			this.$voice.hide();
			return;
		}
		this.handsFree = EvaPrefs.get(this.handsFreeKey()) === "1";
		this.$voice.on("click", () => this.toggleHandsFree());
		this.renderVoice();
		// Chrome lists its voices a moment after the page loads.
		window.speechSynthesis.getVoices();
	}

	toggleHandsFree() {
		this.handsFree = !this.handsFree;
		EvaPrefs.set(this.handsFreeKey(), this.handsFree ? "1" : "0");
		this.renderVoice();
		if (!this.handsFree) {
			this.stopSpeaking();
			clearTimeout(this.autoSendTimer);
			return;
		}
		const canListen = (this.Recognition && !this.liveFailed) || this.canRecord;
		frappe.show_alert({
			message: canListen
				? __("Hands-free is on. EVA reads its replies aloud, sends what you say after a short pause, and then listens again.")
				: __("EVA will read its replies aloud. This browser can't listen, so type your questions."),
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
		}, EVA_HANDS_FREE_PAUSE_MS);
	}

	/* $bubble: the reply in the chat being read, marked while it's read. */
	speak(text, $bubble) {
		const said = EvaVoice.toSpeech(text);
		if (!EvaVoice.available || !said) return this.afterSpeaking();
		const reopen = this.reopenMic;
		this.stopSpeaking(); // Cuts off anything still being read, but keeps this reply's plan for the mic.
		this.reopenMic = reopen;
		this.$speakingBubble = $bubble && $bubble.length ? $bubble.addClass("eva-speaking") : null;
		const lang = EvaVoice.langOf(said);
		const voice = EvaVoice.voiceFor(lang);
		if (!voice && window.speechSynthesis.getVoices().length && !this.warnedNoVoice) {
			this.warnedNoVoice = true;
			frappe.show_alert({ message: lang === "ar-SA" ? __("This device has no Arabic voice installed, so replies may be read with the wrong accent.") : __("This device has no English voice installed."), indicator: "orange" }, 8);
		}
		const parts = EvaVoice.chunks(said);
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
		if (this.speaking && EvaVoice.available) window.speechSynthesis.cancel();
		this.speaking = false;
		this.clearSpeechMarks();
	}

	/* The sentence EVA is saying now, under the chat, so it can be followed when the reply is long
	 * or scrolled away. */
	showCaption(part) {
		if (!this.$caption) return;
		this.$caption.empty().append($('<span class="eva-caption-icon" aria-hidden="true"></span>').html(EVA_VOICE_ICON), $("<span></span>").text(part)).prop("hidden", false);
	}

	clearSpeechMarks() {
		if (this.$caption) this.$caption.prop("hidden", true).empty();
		if (this.$speakingBubble) this.$speakingBubble.removeClass("eva-speaking");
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
		this.$stream.find(".eva-heard").remove();
		if (!this.current && !this.$stream.children().length) this.renderEmpty();
	}

	renderHeard() {
		if (!this.$stream) return;
		this.$stream.find(".eva-heard").remove();
		const h = this.heard;
		if (!h || (!h.text && !h.note)) return;
		const $bubble = $('<div class="eva-bubble" dir="auto"></div>');
		if (h.text) $bubble.append($("<span></span>").text(h.text));
		if (h.note) $bubble.append($('<span class="eva-heard-note"></span>').text(h.note));
		this.$stream.find(".eva-empty").remove();
		$('<div class="eva-msg user eva-heard"></div>').append($bubble).appendTo(this.$stream);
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
			busy: __("EVA is busy with other recordings. Try again shortly."),
			rate_limited: __("Too many recordings. Wait a minute and try again."),
		};
		let problem = null;
		try {
			const form = new FormData();
			form.append("audio", blob, "speech");
			const response = await fetch(`/api/method/${EVA_API}speech.transcribe`, {
				method: "POST",
				body: form,
				headers: { "X-Frappe-CSRF-Token": frappe.csrf_token, Accept: "application/json" },
			});
			const result = response.ok ? (await response.json()).message : { error_code: "failed" };
			if (result.error_code) {
				problem = messages[result.error_code] || __("Your speech couldn't be turned into text. Try again, or type your question.");
			} else if (!result.text) {
				problem = __("EVA didn't catch that. Try again.");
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
		rec.lang = evaSpeechLang();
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
				frappe.show_alert({ message: __("Live typing isn't working in this browser, so EVA is recording instead. Press the mic when you finish, and your words will appear."), indicator: "orange" }, 8);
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
		this.micIdleTimer = setTimeout(() => this.stopMic(), EVA_MIC_IDLE_MS);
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
		this.$root.find(".eva-usage").text(cap ? __("{0} of {1} tokens this month", [fmt(used), fmt(cap)]) : __("{0} tokens this month", [fmt(used)]));
	}

	renderEmpty() {
		this.$stream.html(`<div class="eva-empty" dir="auto"><h4>${__("What would you like to know?")}</h4><p>${__("EVA works with every app installed here, including your custom apps, and sees only what you can see.")}</p></div>`);
	}

	async loadConversations() {
		const rows = (await this.call("chat.list_conversations", {}, "GET")).message || [];
		const e = EvaMarkdown.escape;
		this.$list.html(
			rows
				.map(
					(r) => `<div class="eva-conv ${r.name === this.current ? "active" : ""}" data-name="${e(r.name)}">
						<span class="eva-conv-title" dir="auto">${e(r.title || __("New chat"))}</span>
						<button class="eva-conv-del" title="${__("Delete")}" aria-label="${__("Delete")}">×</button>
					</div>`
				)
				.join("")
		);
		this.$list.find(".eva-conv").on("click", (ev) => this.openConversation($(ev.currentTarget).data("name")));
		this.$list.find(".eva-conv-del").on("click", (ev) => {
			ev.stopPropagation();
			this.deleteChat($(ev.currentTarget).closest(".eva-conv").data("name"));
		});
		return rows;
	}

	newChat() {
		this.abortMic();
		this.clearHeard();
		this.stopSpeaking();
		clearTimeout(this.autoSendTimer);
		this.current = null;
		EvaPrefs.remove(`last:${frappe.session.user}`);
		this.$cards = null;
		this.$liveArea = null;
		this.setBusy(null);
		this.renderEmpty();
		this.$list.find(".active").removeClass("active");
		this.$input.prop("disabled", false).attr("placeholder", __("Ask about anything in your system")).focus();
		this.chatModel = null;
		this.showModel();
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
		EvaPrefs.set(`last:${frappe.session.user}`, name);
		this.$list.find(".eva-conv").each((_i, el) => $(el).toggleClass("active", $(el).data("name") === name));
		const data = (await this.call("chat.get_messages", { conversation: name }, "GET")).message;
		if (this.current !== name) return;
		this.renderMessages(data);
	}

	renderMessages(data) {
		const e = EvaMarkdown.escape;
		const html = [];
		const pendingToolChips = [];
		for (const m of data.messages) {
			if (m.role === "user") {
				const files = (m.files || []).length ? `<div class="eva-files">${m.files.map((f) => `<span class="eva-file">📎 ${e(f)}</span>`).join("")}</div>` : "";
				html.push(`<div class="eva-msg user"><div class="eva-bubble" dir="auto">${files}${e(m.text)}</div></div>`);
			} else {
				pendingToolChips.push(...(m.tools || []));
				if (m.text) {
					const chips = pendingToolChips.length
						? `<div class="eva-chips">${[...new Set(pendingToolChips)].map((t) => `<span class="eva-chip">${e(t)}</span>`).join("")}</div>`
						: "";
					pendingToolChips.length = 0;
					html.push(`<div class="eva-msg assistant">${chips}<div class="eva-bubble">${EvaMarkdown.render(m.text)}</div></div>`);
				}
			}
		}
		this.$stream.html(html.join(""));
		EvaChart.draw(this.$stream);
		this.$cards = $('<div class="eva-cards"></div>').appendTo(this.$stream);
		this.$liveArea = $('<div class="eva-live"></div>').appendTo(this.$stream);
		this.cards = data.cards || [];
		this.chatModel = data.model || null;
		const justFinished = this.activeTurn && !data.active_turn && this.busyFor === this.current;
		this.setBusy(data.active_turn);
		if (justFinished) {
			this.reactToFinish(data.last_turn);
			// The corner panel and the full page can show the same chat. Only the one on screen speaks.
			if (this.handsFree && this.$root.is(":visible")) this.speakLastReply(data);
		}
		this.renderCards();
		if (data.read_only || data.full) {
			const reason = data.read_only ? __("EVA was upgraded, so this chat is read-only. Start a new chat.") : __("This chat has reached its size limit. Start a new chat.");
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
		if (said) this.speak(said, this.$stream && this.$stream.find(".eva-msg.assistant:not(.eva-heard)").last());
		else this.afterSpeaking();
	}

	/* Comes from the database, so it still shows if socket events were missed. */
	showLastTurnProblem(turn) {
		if (!turn || this.activeTurn) return;
		if (turn.status === "Failed") {
			this.showError(__(EVA_ERRORS[turn.error_code] || "That request failed.") + ` (${turn.error_code})`);
		} else if (turn.stop === "refusal") {
			this.showError(__("EVA declined to answer that."));
		} else if (turn.stop === "max_tokens") {
			this.showError(__("The reply hit its length limit and was cut off."));
		} else if (turn.stop === "iteration_limit") {
			this.showError(__("EVA stopped after too many steps. Try a narrower question."));
		}
	}

	renderCards() {
		const e = EvaMarkdown.escape;
		const busy = !!this.activeTurn;
		const value = (v) => e(v === null || v === undefined ? "" : v);
		this.$cards.html(
			(this.cards || [])
				.map((c) => {
					const title = c.title ? e(c.title) : c.is_update ? __("Change {0} {1}", [e(c.doctype), e(c.name)]) : __("Create {0}", [e(c.doctype)]);
					const warn = c.warn
						? `<div class="eva-card-warn">${e(c.warn)}</div>`
						: c.is_live
						? `<div class="eva-card-warn">${__("This DocType has no draft stage, so the change goes live when you confirm.")}</div>`
						: `<div class="eva-card-warn">${__("This is saved as a draft. It won't be submitted.")}</div>`;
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
						footer = `<div class="eva-card-actions">
							<button class="btn btn-primary btn-sm eva-confirm" data-action="${e(c.action)}" ${busy ? "disabled" : ""}>${__("Confirm")}</button>
							<button class="btn btn-default btn-sm eva-reject" data-action="${e(c.action)}" ${busy ? "disabled" : ""}>${__("Reject")}</button></div>`;
					} else {
						const error = c.result && c.result.error ? `: ${e(c.result.error)}` : "";
						footer = `<div class="eva-card-note"><b>${__(c.status)}</b>${error}</div>`;
					}
					return `<div class="eva-card">
						<div class="eva-card-title">${title}</div>${warn}
						<table>${head}${rows}</table>${tables}
						<div class="eva-card-note">${__("Assistant's note")}: ${e(c.note)}</div>${footer}</div>`;
				})
				.join("")
		);
		this.$cards.find(".eva-confirm").on("click", (ev) => this.decide(ev, "confirm"));
		this.$cards.find(".eva-reject").on("click", (ev) => this.decide(ev, "reject"));
	}

	async decide(ev, what) {
		const name = $(ev.currentTarget).data("action");
		this.$cards.find(`button[data-action="${name}"]`).prop("disabled", true);
		const card = this.cards.find((c) => c.action === name);
		const args = what === "confirm" ? { action: name, card_hash: card.card_hash } : { action: name };
		try {
			const res = (await this.call(`actions.${what}`, args)).message;
			if (res.retry) frappe.show_alert({ message: __("EVA is still working. Try again in a moment."), indicator: "orange" });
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
		this.showModel();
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
		const e = EvaMarkdown.escape;
		const chips = this.chips.length
			? `<div class="eva-chips">${this.chips.map((c) => `<span class="eva-chip ${c.bad ? "bad" : ""}">${e(c.label)}</span>`).join("")}</div>`
			: "";
		const body = this.live ? `<div class="eva-bubble">${EvaMarkdown.render(this.live)}</div>` : `<div class="eva-status">${__("Working...")}</div>`;
		this.$liveArea.html(`<div class="eva-msg assistant">${chips}${body}</div>`);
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
		$(`<div class="eva-error" dir="auto"></div>`).text(text).appendTo(this.$stream);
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
		this.$stream.find(".eva-heard").addClass("sending");
		try {
			if (!this.current) {
				const conv = (await this.call("chat.create_conversation", { model: this.newChatModel() })).message;
				this.current = conv.name;
				await this.openConversation(conv.name);
			}
			const requestId = frappe.utils.get_random(16);
			const res = (
				await this.call("chat.send_message", {
					conversation: this.current,
					text,
					client_request_id: requestId,
					// Hands-free replies are read aloud, so EVA keeps them short and speakable.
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
window.EvaApp = EvaApp;

/* ---------- Corner button and chat panel ----------
 * Loaded on every Desk page. It only shows for people who can use EVA, and the panel floats
 * over the page, so they can read a record while they ask about it.
 */
const EvaLauncher = {
	init() {
		const user = frappe.session && frappe.session.user;
		// Shown to everyone signed in. Someone who can't chat, such as Administrator, sees the reason in the panel.
		if (this.$button || !user || user === "Guest") return;
		const label = __("Open EVA");
		this.$button = $(`<button type="button" class="eva-launcher" title="${label}" aria-label="${label}" data-mood="idle">${EVA_BOT}</button>`).appendTo("body");
		this.$button.on("click", () => this.toggle());
		frappe.router.on("change", () => this.syncRoute());
		document.addEventListener("visibilitychange", () => this.syncWake());
		frappe.realtime.on("eva:alert", (ev) => this.onAlert(ev));
		frappe.realtime.on("eva:wake", (ev) => this.onWake(ev));
		this.syncRoute();
	},

	/* An alert found something. Every open tab shows it; only the one on screen reads it aloud. */
	onAlert(ev) {
		if (!ev || !ev.conversation) return;
		const e = EvaMarkdown.escape;
		const text = String(ev.text || "").replace(/```[\s\S]*?```/g, "").replace(/[*_#`|]/g, "").slice(0, 280);
		const href = `/app/eva?chat=${encodeURIComponent(ev.conversation)}`;
		frappe.show_alert({ message: `<b>EVA: ${e(ev.title)}</b><br>${e(text)}<br><a href="${e(href)}">${__("Open")}</a>`, indicator: "orange" }, 20);
		this.setMood("happy");
		const handsFree = EvaPrefs.get(`handsfree:${frappe.session.user}`) === "1";
		const onPage = this.onChatPage();
		const app = onPage ? window.eva_app : this.app;
		const busy = app && (app.speaking || app.recognition || app.recorder || app.activeTurn || app.transcribing);
		if (!handsFree || !EvaVoice.available || document.visibilityState !== "visible" || busy) return;
		// Read aloud in the chat itself, so the words are on screen and it can be answered by voice.
		const show = async (target) => {
			if (!target) return;
			await target.startup;
			if (!target.ready) return;
			await target.openConversation(ev.conversation);
			target.speak(`${ev.title}. ${ev.text}`, target.$stream.find(".eva-msg.assistant").last());
		};
		if (onPage) show(app);
		else this.open().then(() => show(this.app));
	},

	/* The desktop app heard "Hello EVA". A tab that's on screen answers, so the app doesn't
	 * open another one. Woken by voice, the chat carries on by voice. */
	onWake(ev) {
		if (!ev || !ev.token || document.visibilityState !== "visible") return;
		frappe.call({ method: `${EVA_API}chat.wake_ack`, args: { token: ev.token }, type: "POST", freeze: false });
		// Already talking: the desktop app may have heard EVA's own voice say its name.
		const busy = (app) => app && (app.speaking || app.recognition || app.recorder);
		if (busy(this.onChatPage() ? window.eva_app : this.isOpen && this.app)) return;
		const talk = (app) => {
			if (!app) return;
			if (EvaVoice.available && !app.handsFree) {
				app.handsFree = true; // For this visit only. The button still shows the saved choice next time.
				if (app.$voice) app.renderVoice();
			}
			app.startTalking();
		};
		if (this.onChatPage()) talk(window.eva_app);
		else this.open().then(() => talk(this.app));
	},

	/* ---------- "Hello EVA" ----------
	 * Off until the person switches it on, because while it's on the browser's speech service hears
	 * what's said near the computer. It listens only in the tab on screen and only while the panel
	 * is closed, since a browser runs one speech session at a time and the chat's mic needs it.
	 */
	wakeKey() {
		return `wake:${frappe.session.user}`;
	},

	wakeOn() {
		return EvaPrefs.get(this.wakeKey()) === "1";
	},

	syncWake() {
		const want =
			this.wakeOn() && !this.wakeFailed && EVA_RECOGNITION && window.isSecureContext && !this.isOpen && !this.onChatPage() && document.visibilityState === "visible";
		this.$button.toggleClass("wake", Boolean(want));
		if (want && !this.wakeRec) this.startWake();
		else if (!want && this.wakeRec) {
			const rec = this.wakeRec;
			this.wakeRec = null;
			rec.abort();
		}
	},

	startWake() {
		const rec = new EVA_RECOGNITION();
		rec.lang = evaSpeechLang();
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
			if (EVA_WAKE.test(heard)) {
				woke = true;
				rec.abort(); // The chat's mic can only start once this session has ended.
			}
		};
		rec.onerror = (ev) => {
			if (ev.error === "no-speech" || ev.error === "aborted") return;
			this.wakeFailed = true;
			const messages = {
				"not-allowed": __("\"Hello EVA\" needs the microphone. Allow it for this site in the browser's settings."),
				"service-not-allowed": __("\"Hello EVA\" needs the microphone. Allow it for this site in the browser's settings."),
				"audio-capture": __("No microphone was found, so \"Hello EVA\" is paused."),
				network: __("The browser's speech service couldn't be reached, so \"Hello EVA\" is paused."),
			};
			frappe.show_alert({ message: messages[ev.error] || __("\"Hello EVA\" stopped listening."), indicator: "orange" });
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
				frappe.show_alert({ message: __("\"Hello EVA\" can't listen in this browser, because its speech service isn't responding. You can still click the robot."), indicator: "orange" }, 8);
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

	/* Why "Hello EVA" can't work here, or null if it can. The button always shows, so people
	 * on a phone or another browser learn why instead of wondering where it went. */
	wakeUnavailable() {
		if (!EVA_RECOGNITION) return __("\"Hello EVA\" needs speech recognition, which this browser doesn't have. Use Chrome, Edge or Safari.");
		if (!window.isSecureContext) return __("\"Hello EVA\" needs the microphone, which browsers only allow on HTTPS. Ask an admin to open this site over HTTPS.");
		return null;
	},

	toggleWake() {
		const reason = this.wakeUnavailable();
		if (reason) return frappe.show_alert({ message: reason, indicator: "orange" }, 8);
		const on = !this.wakeOn();
		EvaPrefs.set(this.wakeKey(), on ? "1" : "0");
		this.wakeFailed = false;
		this.wakeQuickEnds = 0;
		this.renderWake();
		if (on)
			frappe.show_alert({
				message: __("Say \"Hello EVA\" to open the chat. While this is on and the chat is closed, the browser's speech service hears what's said near this computer."),
				indicator: "blue",
			}, 10);
		this.syncWake();
	},

	renderWake() {
		const reason = this.wakeUnavailable();
		const on = !reason && this.wakeOn();
		this.$panel
			.find(".eva-panel-wake")
			.toggleClass("active", on)
			.toggleClass("unavailable", Boolean(reason))
			.attr({
				"aria-pressed": String(on),
				"aria-disabled": String(Boolean(reason)),
				title: reason || (on ? __("\"Hello EVA\" is on. Click to turn it off.") : __("Turn on \"Hello EVA\" to open the chat by voice")),
			});
	},

	onChatPage() {
		return (frappe.get_route() || [])[0] === "eva";
	},

	/* The button stays on every page. The full chat page is already the chat, so there the panel
	 * closes, the button shows that page's mood, and clicking it goes to that page's text box. */
	syncRoute() {
		const page = window.eva_app;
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
		this.$panel = $(`<div class="eva-panel" role="dialog" aria-label="EVA">
			<div class="eva-panel-head">
				<img src="/assets/eva/eva.svg?v=1.0.12" alt=""><b>EVA</b><span class="eva-panel-gap"></span>
				<button type="button" class="btn btn-default btn-xs eva-panel-wake">${__("Hello EVA")}</button>
				<button type="button" class="btn btn-default btn-xs eva-panel-new">${__("New chat")}</button>
				<button type="button" class="btn btn-default btn-xs eva-panel-full" title="${__("Open the full page")}" aria-label="${__("Open the full page")}">⤢</button>
				<button type="button" class="btn btn-default btn-xs eva-panel-close" title="${__("Close")}" aria-label="${__("Close")}">×</button>
			</div>
			<div class="eva-panel-body"></div>
		</div>`).appendTo("body");
		this.app = new EvaApp(this.$panel.find(".eva-panel-body"), { onMood: (mood) => this.setMood(mood) });
		this.$panel.find(".eva-panel-close").on("click", () => this.close());
		this.$panel.find(".eva-panel-wake").on("click", () => this.toggleWake());
		this.renderWake();
		this.$panel.find(".eva-panel-new").on("click", () => this.app.ready && this.app.newChat());
		this.$panel.find(".eva-panel-full").on("click", () => {
			window.EvaHandoff = this.app.current;
			this.close();
			frappe.set_route("eva");
		});
	},

	setMood(mood) {
		const titles = {
			working: __("EVA is working"),
			listening: __("EVA is listening"),
			happy: __("EVA has replied"),
			sad: __("EVA hit a problem"),
		};
		const title = titles[mood] || __("Open EVA");
		this.$button.attr({ "data-mood": mood, title, "aria-label": title });
	},

	toggle() {
		if (this.onChatPage()) {
			const page = window.eva_app;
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

window.EvaLauncher = EvaLauncher;
$(document).on("app_ready", () => EvaLauncher.init());
})();
