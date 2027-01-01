"""Every error the bridge answers with: its code, HTTP status and one plain sentence."""

from typing import Any


class BridgeError(Exception):
    def __init__(self, code: str, status: int, message: str, **extra: Any):
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message
        self.extra: dict[str, Any] = extra

    def to_body(self) -> dict:
        return {"error": self.code, "message": self.message, **self.extra}

    @classmethod
    def absent(cls) -> "BridgeError":
        return cls("cutter_absent", 503, "The cutter isn't connected. Check that it's switched on.")

    @classmethod
    def not_ready(cls) -> "BridgeError":
        return cls(
            "cutter_not_ready",
            409,
            "The cutter isn't ready. Go to the Home screen on the cutter and try again.",
        )

    @classmethod
    def busy(cls, kind: str, laptop: str) -> "BridgeError":
        return cls(
            "cutter_busy", 409, f"The cutter is busy with a {kind} started from {laptop}'s laptop."
        )

    @classmethod
    def cooling(cls, seconds: int) -> "BridgeError":
        return cls(
            "cutter_busy",
            409,
            f"The cutter needs a moment after a scan. Try again in {seconds} seconds.",
        )

    @classmethod
    def already_sent(cls, minutes: float, earlier_job_id: str) -> "BridgeError":
        m = max(1, int(minutes))
        ago = "1 minute" if m == 1 else f"{m} minutes"
        return cls(
            "already_sent",
            409,
            f"That mat was already sent to the cutter {ago} ago.",
            earlier_job_id=earlier_job_id,
        )

    @classmethod
    def bad_file(cls) -> "BridgeError":
        return cls("bad_file", 400, "That isn't a ScanNCut cut file (.fcm).")

    @classmethod
    def too_large(cls) -> "BridgeError":
        return cls("too_large", 413, "That cut file is too big to send (over 8 MB).")

    @classmethod
    def not_enabled(cls, command: str) -> "BridgeError":
        name = command[:1].upper() + command[1:]
        return cls("not_enabled", 403, f"{name} isn't switched on for this cutter yet.")

    @classmethod
    def unknown_mat(cls) -> "BridgeError":
        return cls("unknown_mat", 400, "The cutter can't scan that mat size.")

    @classmethod
    def bad_request(cls, message: str) -> "BridgeError":
        return cls("bad_request", 400, message)

    @classmethod
    def said_no(cls, reply_text: str) -> "BridgeError":
        return cls(
            "cutter_said_no",
            502,
            f"The cutter refused that: {reply_text}.",
            cutter_reply=reply_text,
        )

    @classmethod
    def usb_error(cls) -> "BridgeError":
        return cls(
            "usb_error", 502, "The cutter stopped answering. Switch it off and on, then try again."
        )

    @classmethod
    def save_failed(cls) -> "BridgeError":
        return cls("usb_error", 502, "bobbin couldn't save the scan (its disk may be full).")

    @classmethod
    def maybe_sent(cls) -> "BridgeError":
        return cls(
            "maybe_sent",
            502,
            "The cutter may have received that mat. Check its screen before sending it again.",
        )

    @classmethod
    def not_found(cls) -> "BridgeError":
        return cls("not_found", 404, "There's no such job.")

    @classmethod
    def not_ready_image(cls) -> "BridgeError":
        return cls("not_ready", 409, "The scan isn't finished yet.")

    @classmethod
    def unauthorized(cls) -> "BridgeError":
        return cls("unauthorized", 401, "bobbin didn't accept this laptop's token.")
