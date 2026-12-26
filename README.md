<div align="center">

<img src="banner.png" alt="cos" width="100%">

</div>

**cos** is my chief of staff: a Telegram agent that bridges me to Claude Code,
runs 24/7 on my always-on box, and keeps an eye on things so I don't have to.

## Run

```sh
./install.sh                                          # installs the user units (systemd), starts nothing
systemctl --user enable --now cos cos-brief.timer     # turns cos on
```

Needs Python + [uv](https://docs.astral.sh/uv/), Claude Code, and a Telegram bot
token + chat id in the shared `.env`. Lives as the `cos` submodule inside
[homelab](https://github.com/dsonyy/homelab).

## What it does

- **Telegram in, Claude out** - talk to my agent from my phone, anywhere
- **topics = sessions** - separate conversations, voice notes transcribed to text
- **a proactive brief** (6/12/18) that pings me only when something actually matters
- **the kitchen sink** - camera, alarm, and whatever else I bolt on
