#!/usr/bin/env python3
import html
import json
import os
import signal
import socket
import sys
from collections.abc import Iterator

import env
import cos

THREAD = os.environ.get("TELEGRAM_THREAD_ID")
BODY_LIMIT = 3000


def events(server: socket.socket, message_id: int) -> Iterator[dict]:
    while True:
        conn, _ = server.accept()
        with conn:
            event = json.loads(conn.makefile().readline())
            current = "text" in event or event.get("message_id") == message_id
            conn.sendall(json.dumps({"current": current}).encode() + b"\n")
        if current:
            yield event


def keyboard(labels: list[str], ticked: set[int], multi: bool) -> str:
    rows = [[{"text": f"☑ {label}" if i in ticked else label, "callback_data": f"ask:{THREAD or 'main'}:{i}"}] for i, label in enumerate(labels)]
    if multi and ticked:
        rows.append([{"text": "Done", "callback_data": f"ask:{THREAD or 'main'}:done"}])
    return json.dumps({"inline_keyboard": rows})


def ask(server: socket.socket, body: str, labels: list[str], multi: bool = False) -> tuple[list[str], str | None]:
    ticked, typed = set(), None
    message = {"chat_id": cos.place(THREAD)["chat_id"]}
    message["message_id"] = cos.api("sendMessage", **cos.place(THREAD), text=body, parse_mode="HTML", reply_markup=keyboard(labels, ticked, multi))["message_id"]
    outcome = "Closed without an answer from here."
    try:
        for event in events(server, message["message_id"]):
            if "text" in event:
                typed = event["text"]
                break
            if event["tap"] == "done":
                break
            ticked ^= {int(event["tap"])}
            if not multi:
                break
            cos.api("editMessageReplyMarkup", **message, reply_markup=keyboard(labels, ticked, multi))
        picked = [labels[i] for i in sorted(ticked)]
        outcome = "✅ " + ", ".join([*picked, *([typed] if typed else [])])
        return picked, typed
    finally:
        cos.api("editMessageText", **message, text=f"{body}\n\n<b>{html.escape(outcome[:500])}</b>", parse_mode="HTML")


def answer_questions(server: socket.socket, tool_input: dict) -> dict:
    answers = {}
    for q in tool_input["questions"]:
        options = "\n".join(f"- <b>{html.escape(o['label'])}</b>: {html.escape(o['description'][:400])}" for o in q["options"])
        hint = "Tap several, then Done, or type your own." if q.get("multiSelect") else "Tap one or type your own."
        picked, typed = ask(server, f"❓ {html.escape(q['question'][:1500])}\n\n{options}\n\n<i>{hint}</i>", [o["label"] for o in q["options"]], q.get("multiSelect", False))
        answers[q["question"]] = ", ".join([*picked, *([typed] if typed else [])])
    return {"behavior": "allow", "updatedInput": tool_input | {"answers": answers}}


def answer_permission(server: socket.socket, request: dict) -> dict:
    details = "\n".join(f"{key}: {value}" for key, value in request["tool_input"].items())
    if len(details) > BODY_LIMIT:
        details = f"{details[:BODY_LIMIT]}\n[cut, {len(details) - BODY_LIMIT} more characters]"
    always = [s for s in request.get("permission_suggestions", []) if s["type"] == "addRules"]
    rules = ", ".join(f"{r['toolName']}({r.get('ruleContent', '*')})" for s in always for r in s["rules"])
    labels = ["Allow", *([f"Always allow {rules}"] if always else []), "Deny"]
    picked, typed = ask(server, f"🔐 Allow {html.escape(request['tool_name'])}?\n<pre>{html.escape(details)}</pre>\n<i>Typed text denies it and tells the agent why.</i>", labels)
    if typed or picked == ["Deny"]:
        return {"behavior": "deny", "message": typed or "The user denied this on Telegram."}
    decision = {"behavior": "allow"}
    if picked != ["Allow"]:
        decision["updatedPermissions"] = always
    if request["tool_name"] == "ExitPlanMode":
        # required for this tool, but for others it runs the ask rules again and brings the prompt back
        decision["updatedInput"] = request["tool_input"]
    return decision


def main() -> None:
    # Claude Code terminates the hook when the prompt is answered in the terminal or cancelled
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    request = json.load(sys.stdin)
    path = cos.ask_socket(THREAD)
    with cos.locked(path.stem), socket.socket(socket.AF_UNIX) as server:
        path.unlink(missing_ok=True)
        server.bind(str(path))
        server.listen()
        try:
            if request["tool_name"] == "AskUserQuestion":
                decision = answer_questions(server, request["tool_input"])
            else:
                decision = answer_permission(server, request)
        finally:
            path.unlink()
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


if __name__ == "__main__":
    main()
