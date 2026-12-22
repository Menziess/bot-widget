"""What a user has on screen after the updates of a turn: the words are sent while they are written, and a later
update with `replace` takes back the ones that were not the answer."""


def on_screen(updates) -> str:
    messages = {}
    for update in updates:
        if getattr(update, "session_update", "") == "agent_message_chunk":
            text, replace = update.content.text, (update.field_meta or {}).get("replace")
        elif getattr(update, "kind", "") == "text":
            text, replace = update.text, update.extra.get("replace")
        else:
            continue
        key = update.message_id
        messages[key] = text if replace else messages.get(key, "") + text
    return "".join(messages.values())
