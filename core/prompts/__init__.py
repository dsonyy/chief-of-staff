from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SUDO_BROKER = Path("/etc/sudo-broker.env")
QUOTE_LIMIT = 1500


def read(name: str) -> str:
    return (HERE / name).read_text().replace("{cos}", str(ROOT))


def system() -> str:
    return read("prompt.md") + ("\n" + read("sudo.md") if SUDO_BROKER.exists() else "")


def brief(since: float) -> str:
    return read("brief.md").replace("{since}", str(int(since)))


def from_user(chat: str, text: str, quote: str = "", quotes_agent: bool = False) -> str:
    # sessions older than send.py learn about it from this line
    source = f"{chat} (answer with {ROOT}/send.py, formatted as in the telegram-messaging skill): "
    if quote:
        source += f'[I reply to {"your" if quotes_agent else "my own"} message: "{quote[:QUOTE_LIMIT]}"] '
    return source + text
