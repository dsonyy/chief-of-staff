from datetime import datetime


def local_time(timestamp: float) -> str:
    moment = datetime.fromtimestamp(timestamp)
    return moment.strftime("%H:%M" if moment.date() == datetime.now().date() else "%d.%m %H:%M")
