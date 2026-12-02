app_name = "eva"
app_title = "EVA"
app_publisher = "EVA contributors"
app_description = "AI assistant for Frappe and ERPNext"
app_email = "admin@example.com"
app_license = "Proprietary"

from . import __version__

# On every Desk page, for the corner button and chat panel. The version makes browsers fetch the
# new files after an upgrade.
app_include_js = [f"/assets/eva/js/eva_chat.js?v={__version__}"]
app_include_css = [f"/assets/eva/css/eva.css?v={__version__}"]

# ERPNext is optional: EVA works with whatever apps are installed on the site.
required_apps = []

add_to_apps_screen = [
	{
		"name": "eva",
		"logo": "/assets/eva/eva.svg",
		"title": "EVA",
		"route": "/app/eva",
		"has_permission": "eva.access.has_app_access",
	}
]

before_install = "eva.install.before_install"
after_install = "eva.install.after_install"
after_migrate = "eva.install.after_migrate"

permission_query_conditions = {
	"EVA Conversation": "eva.access.conversation_query",
	"EVA Memory": "eva.access.memory_query",
	"EVA Watch": "eva.access.watch_query",
}
has_permission = {
	"EVA Conversation": "eva.access.conversation_permission",
	"EVA Memory": "eva.access.own_row_permission",
	"EVA Watch": "eva.access.own_row_permission",
}

scheduler_events = {
	"cron": {
		"*/5 * * * *": ["eva.agent.janitor.reap_stale", "eva.agent.alerts.run_due"],
		"*/15 * * * *": ["eva.agent.system_map.warm"],
	},
	"daily": ["eva.agent.janitor.purge_old_logs"],
}
