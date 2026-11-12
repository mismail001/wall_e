app_name = "wall_e"
app_title = "WALL-E"
app_publisher = "WALL-E contributors"
app_description = "AI assistant for Frappe and ERPNext"
app_email = "admin@example.com"
app_license = "Proprietary"

from . import __version__

# On every Desk page, for the corner button and chat panel. The version makes browsers fetch the
# new files after an upgrade.
app_include_js = [f"/assets/wall_e/js/wall_e_chat.js?v={__version__}"]
app_include_css = [f"/assets/wall_e/css/wall_e.css?v={__version__}"]

# ERPNext is optional: WALL-E works with whatever apps are installed on the site.
required_apps = []

add_to_apps_screen = [
	{
		"name": "wall_e",
		"logo": "/assets/wall_e/wall-e.svg",
		"title": "WALL-E",
		"route": "/app/wall-e",
		"has_permission": "wall_e.access.has_app_access",
	}
]

before_install = "wall_e.install.before_install"
after_install = "wall_e.install.after_install"
after_migrate = "wall_e.install.after_migrate"

permission_query_conditions = {
	"WALL-E Conversation": "wall_e.access.conversation_query",
	"WALL-E Memory": "wall_e.access.memory_query",
	"WALL-E Watch": "wall_e.access.watch_query",
}
has_permission = {
	"WALL-E Conversation": "wall_e.access.conversation_permission",
	"WALL-E Memory": "wall_e.access.own_row_permission",
	"WALL-E Watch": "wall_e.access.own_row_permission",
}

scheduler_events = {
	"cron": {
		"*/5 * * * *": ["wall_e.agent.janitor.reap_stale", "wall_e.agent.alerts.run_due"],
		"*/15 * * * *": ["wall_e.agent.system_map.warm"],
	},
	"daily": ["wall_e.agent.janitor.purge_old_logs"],
}
