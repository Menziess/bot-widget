"""The harness: bot-widget's own backend path, kept apart from the face.

`acp_client` talks ACP to an agent and `botwidget/acplink.py` is the widget adapter. Phase 2 is the lean agent in `harness/agent`.
"""

RESUME_PROMPT = "[resume]"  # answer the last message again: a restart cut the turn off before it was answered
