import fcntl
import html
import logging
import subprocess
from pathlib import Path

from core.ports import Buttons, Chat, Tap

DISARMED = Path.home() / ".alarm"
CAMERA_LOCK = Path("/tmp/camera.lock")

log = logging.getLogger("cos")


class Camera:
    commands = {"alarm": "Turn the camera alarm on or off"}
    taps = ("alarm", "photo")

    def status(self) -> tuple[str, Buttons]:
        on = not DISARMED.exists()
        button = ("Turn off", "alarm:off") if on else ("Turn on", "alarm:on")
        return f"<i>Alarm is {'on' if on else 'off'}.</i>", [[button, ("Take photo", "photo")]]

    def on_command(self, chat: Chat) -> None:
        text, buttons = self.status()
        chat.send(text, buttons=buttons)

    def on_tap(self, chat: Chat, tap: Tap) -> None:
        if tap.data == "photo":
            self.send_photo(chat)
            return
        DISARMED.touch() if tap.data == "alarm:off" else DISARMED.unlink(missing_ok=True)
        text, buttons = self.status()
        chat.edit(tap.message_id, text, buttons=buttons)
        log.info(f"alarm set: {text}")

    def send_photo(self, chat: Chat) -> None:
        # webcam-alarm holds the same lock while it opens the exclusive camera
        with CAMERA_LOCK.open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            photo = subprocess.run(
                ["ffmpeg", "-loglevel", "error", "-fflags", "nobuffer", "-f", "v4l2", "-input_format", "mjpeg",
                 "-video_size", "1280x720", "-i", "/dev/video0", "-frames:v", "1", "-c:v", "copy", "-f", "mjpeg", "-"],
                capture_output=True,
            )
        if photo.returncode:
            chat.send(f"<i>Camera failed: {html.escape(photo.stderr.decode().strip())}</i>")
            return
        log.info(f"photo sent: {chat.send_file('cam.jpg', photo.stdout)}")
