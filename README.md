<div align="center">

<img src="banner.png" alt="cos" width="100%">

</div>

**cos** is my chief of staff: an agent on Telegram and Slack that bridges me to
Claude Code, runs 24/7 on my always-on box, and keeps an eye on things so I don't have to.

## Run

```sh
./install.sh    # installs and enables cos, the browser and the sudo broker (asks for the root password)
```

Needs Python + [uv](https://docs.astral.sh/uv/), Claude Code, Google Chrome, and a Telegram bot
token + chat id in the shared `.env`. Lives as the `cos` submodule inside
[homelab](https://github.com/dsonyy/homelab).

## What it does

- **Telegram and Slack in, Claude out** - talk to my agent from my phone, anywhere. Both share one conversation, and everything goes to the one I wrote on last
- **topics = sessions** - separate conversations, on Telegram
- **voice messages and files** - passed to the agent, which reads or listens to them itself
- **delegation** - the main chat stays free: `delegate.py "<topic name>" <brief.md` starts an agent in its own topic
- **questions as buttons** - a question or a permission prompt of a session comes to its chat with a button per option, a typed message is the free answer, `/stop` stops the current turn
- **a watcher** that tells the main chat when a delegated agent is done, asking, stuck or dead
- **limit and failure alerts** - a message at 80% and 95% of a Claude plan limit, and when a session stops on a limit, an outage or a login problem, sent without the model
- **a proactive brief** (every hour from 6 to 22, an hour later if I am writing) that pings me only when something actually matters, and suggests ideas from new newsletters
- **[a browser](chrome/README.md)** for the agents, started on first use
- **[a sudo broker](sudo/README.md)** - the agents run a command as root only after I tap Yes on Telegram. A separate root program, not a part of the cos process
- **the kitchen sink** - camera, alarm, and whatever else I bolt on

Every session starts with `core/prompts/prompt.md` as an addition to its system prompt.

## Layers

- `core/` - conversations and their state, questions, schedule, watcher, commands, prompts. `core/ports.py` says what it needs from a chat and from an agent
- `chat/` - Telegram and Slack
- `agent/` - Claude Code: tmux, transcripts, limits, hooks
- `modules/` - camera and alarm
- `cos.py` puts them together. The other scripts next to it are run by the sessions: `send.py`, `delegate.py`, and the hooks `ask.py` and `report.py`

`chat/`, `agent/` and `modules/` import from `core/`, never from each other, and `core/` imports none of them.

Tests use a fake chat and a fake agent: `uv run python -m unittest`.

## Slack

Optional. Without the three variables cos runs on Telegram alone.

1. On [api.slack.com/apps](https://api.slack.com/apps): Create New App, From a manifest, pick the workspace, paste `chat/slack-manifest.json`, Create.
2. Basic Information, App-Level Tokens: generate a token with the scope `connections:write`. It is `SLACK_APP_TOKEN` (`xapp-...`).
3. Install App: install it to the workspace. The Bot User OAuth Token is `SLACK_BOT_TOKEN` (`xoxb-...`).
4. In Slack: my profile, the three dots, Copy member ID. It is `SLACK_USER_ID`. Messages from anyone else are ignored.
5. Put the three into the shared `.env`, run `systemctl --user restart cos`, and write to the app in a direct message.
