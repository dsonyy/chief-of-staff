import html
import json
import signal
import sys
import time
from collections.abc import Callable

from agent.claude import LIMITS
from core.ports import Chat
from core.questions import ask, open_question
from core.state import locked, save, store

BODY_LIMIT = 3000

type Asker = Callable[..., tuple[list[str], str | None]]


def answer_questions(ask: Asker, tool_input: dict) -> dict:
    answers = {}
    for q in tool_input["questions"]:
        options = "\n".join(f"- <b>{html.escape(o['label'])}</b>: {html.escape(o['description'][:400])}" for o in q["options"])
        hint = "Tap several, then Done, or type your own." if q.get("multiSelect") else "Tap one or type your own."
        picked, typed = ask(f"❓ {html.escape(q['question'][:1500])}\n\n{options}\n\n<i>{hint}</i>", [o["label"] for o in q["options"]], q.get("multiSelect", False))
        answers[q["question"]] = ", ".join([*picked, *([typed] if typed else [])])
    return {"behavior": "allow", "updatedInput": tool_input | {"answers": answers}}


def answer_permission(ask: Asker, request: dict) -> dict:
    details = "\n".join(f"{key}: {value}" for key, value in request["tool_input"].items())
    if len(details) > BODY_LIMIT:
        details = f"{details[:BODY_LIMIT]}\n[cut, {len(details) - BODY_LIMIT} more characters]"
    always = [s for s in request.get("permission_suggestions", []) if s["type"] == "addRules"]
    rules = ", ".join(f"{r['toolName']}({r.get('ruleContent', '*')})" for s in always for r in s["rules"])
    labels = ["Allow", *([f"Always allow {rules}"] if always else []), "Deny"]
    picked, typed = ask(f"🔐 Allow {html.escape(request['tool_name'])}?\n<pre>{html.escape(details)}</pre>\n<i>Typed text denies it and tells the agent why.</i>", labels)
    if typed or picked == ["Deny"]:
        return {"behavior": "deny", "message": typed or "The user denied this."}
    decision = {"behavior": "allow"}
    if picked != ["Allow"]:
        decision["updatedPermissions"] = always
    if request["tool_name"] == "ExitPlanMode":
        # required for this tool, but for others it runs the ask rules again and brings the prompt back
        decision["updatedInput"] = request["tool_input"]
    return decision


def permission_request(find_chat: Callable[[], Chat], topic: str | None) -> None:
    # Claude Code terminates the hook when the prompt is answered in the terminal or cancelled
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    request = json.load(sys.stdin)
    with open_question(topic) as server:
        def asker(*args) -> tuple[list[str], str | None]:
            return ask(find_chat(), server, topic, *args)
        if request["tool_name"] == "AskUserQuestion":
            decision = answer_questions(asker, request["tool_input"])
        else:
            decision = answer_permission(asker, request)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


def report(topic: str | None) -> None:
    # Claude Code runs this as the StopFailure hook and as the status line command
    event = json.load(sys.stdin)
    if event.get("hook_event_name") == "StopFailure":
        store(topic, failure={"at": time.time(), "error": event["error"], "text": event.get("last_assistant_message", "")})
    elif "rate_limits" in event:
        with locked("state"):
            save(LIMITS, event["rate_limits"])
