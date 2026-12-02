// The chat itself is in public/js/eva_chat.js, because the corner panel shares it on every Desk page.
frappe.pages["eva"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: "EVA", single_column: true });
	window.eva_app = new EvaApp(page.main);
	// The corner button shows this page's mood. It may have checked the route before this page existed.
	if (window.EvaLauncher && window.EvaLauncher.$button) window.EvaLauncher.syncRoute();
};

frappe.pages["eva"].on_page_show = function () {
	// ?chat= comes from an alert's notification or email. ?listen=1 comes from the desktop app,
	// after someone said "Hello EVA" and no EVA tab was on screen.
	const params = new URLSearchParams(window.location.search);
	const chat = params.get("chat");
	const listen = params.get("listen") === "1";
	if (chat || listen) window.history.replaceState(null, "", window.location.pathname);

	const handoff = chat || window.EvaHandoff;
	window.EvaHandoff = null;
	const app = window.eva_app;
	if (!app) return;
	app.refresh(handoff);
	if (listen) {
		app.startup.then(() => {
			if (window.EvaVoice && window.EvaVoice.available && !app.handsFree) {
				app.handsFree = true; // For this visit only.
				if (app.$voice) app.renderVoice();
			}
			app.startTalking();
		});
	}
};
