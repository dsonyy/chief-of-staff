<div align="center">

<img src="banner.png" alt="cos" width="100%">

</div>

**cos** is my chief of staff: a Telegram agent that bridges me to Claude Code,
runs 24/7 on my always-on box, and keeps an eye on things so I don't have to.

## Run

```sh
./install.sh    # installs and enables the user services (systemd): cos and the browser
```

Needs Python + [uv](https://docs.astral.sh/uv/), Claude Code, Google Chrome, and a Telegram bot
token + chat id in the shared `.env`. Lives as the `cos` submodule inside
[homelab](https://github.com/dsonyy/homelab).

## What it does

- **Telegram in, Claude out** - talk to my agent from my phone, anywhere
- **topics = sessions** - separate conversations
- **voice messages and files** - passed to the agent, which reads or listens to them itself
- **delegation** - the main chat stays free: `delegate.py "<topic name>" <brief.md` starts an agent in its own topic
- **questions as buttons** - a question or a permission prompt of a session comes to its chat with a button per option, a typed message is the free answer, `/stop` stops the current turn
- **a watcher** that tells the main chat when a delegated agent is done, asking, stuck or dead
- **limit and failure alerts** - a message at 80% and 95% of a Claude plan limit, and when a session stops on a limit, an outage or a login problem, sent without the model
- **a proactive brief** (every hour from 6 to 22, an hour later if I am writing) that pings me only when something actually matters, and suggests ideas from new newsletters
- **[a browser](chrome/README.md)** for the agents, started on first use
- **the kitchen sink** - camera, alarm, and whatever else I bolt on

Every session starts with `prompt.md` as an addition to its system prompt.
