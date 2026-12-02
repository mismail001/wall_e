# EVA

AI assistant for Frappe v15 and v16. It works with ERPNext and any other installed app, reads
data as the signed-in user, and changes data only after that user clicks Confirm on a card.

Set it up in EVA Settings (`/app/eva-settings`), then open `/app/eva`. Test with a real
user, because Administrator can't use it.

Tests, for a throwaway site with `allow_tests` set only, because they change users and settings:

    bench --site TEST_SITE execute eva.tests.test_eva.run
    bench --site TEST_SITE execute eva.tests.sweep.run

The model provider adapters (Anthropic, OpenAI and OpenAI-compatible servers) can be tested
anywhere, against a local mock server:

    env/bin/python apps/eva/eva/tests/test_providers.py

## Model providers

Pick one in EVA Settings: Anthropic, OpenAI, Google Gemini, DeepSeek, Mistral, xAI Grok, Groq,
OpenRouter, Ollama (local), or any other OpenAI-compatible server by its base URL. Each provider
keeps its own key. Save, then click **Choose Model** to pick from the models the key can use.
Chats are stored in one format, so they carry on when the provider changes. Web search is
Anthropic-only. The model must support tool calling, because EVA works through tools.

Users can pick a model per chat, under the message box. The admin lists the choices in
**Available models for chats** (Choose Model → *Add to chat list*, from any provider with a saved
key). A chat can switch model when EVA is idle, and the history carries over. The server checks the
choice on every turn: a model the admin removes falls back to the default. Alerts use the default.
