// The chat itself is in public/js/wall_e_chat.js, because the corner panel shares it on every Desk page.
frappe.pages["wall-e"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: "WALL-E", single_column: true });
	window.wall_e_app = new WallEApp(page.main);
	// The corner button shows this page's mood. It may have checked the route before this page existed.
	if (window.WallELauncher && window.WallELauncher.$button) window.WallELauncher.syncRoute();
};

frappe.pages["wall-e"].on_page_show = function () {
	// ?chat= comes from an alert's notification or email. ?listen=1 comes from the desktop app,
	// after someone said "Hello WALL-E" and no WALL-E tab was on screen.
	const params = new URLSearchParams(window.location.search);
	const chat = params.get("chat");
	const listen = params.get("listen") === "1";
	if (chat || listen) window.history.replaceState(null, "", window.location.pathname);

	const handoff = chat || window.WallEHandoff;
	window.WallEHandoff = null;
	const app = window.wall_e_app;
	if (!app) return;
	app.refresh(handoff);
	if (listen) {
		app.startup.then(() => {
			if (window.WallEVoice && window.WallEVoice.available && !app.handsFree) {
				app.handsFree = true; // For this visit only.
				if (app.$voice) app.renderVoice();
			}
			app.startTalking();
		});
	}
};
