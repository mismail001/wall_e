import click


@click.command("eva-worker")
@click.option("--queue", type=str, help="Queues to work on, separated by commas. All of them by default.")
@click.option("--quiet", is_flag=True, default=False)
def eva_worker(queue=None, quiet=False):
	"""The normal background worker, with EVA's model client loaded once at start.

	Each job runs in a fresh fork of the worker, so anything the worker hasn't imported is imported
	again by every job. The model SDKs take over a second each to import, which every reply
	would otherwise wait for. Every other job runs exactly as it does under bench worker.

	EVA's own modules are deliberately NOT imported here. A fork inherits whatever the parent
	imported, so pre-importing them pinned every chat to the code from when the worker started,
	and an update only took effect after a restart. They're small, so each job imports them fresh.
	"""
	import anthropic  # noqa: F401
	import openai  # noqa: F401

	from frappe.utils.background_jobs import start_worker

	start_worker(queue=queue, quiet=quiet)


commands = [eva_worker]
