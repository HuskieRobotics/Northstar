import sys
import time
import traceback

# A bug that fails on every frame would otherwise write a traceback per frame,
# up to 50 a second, into logs that launchd never rotates.
LOG_INTERVAL_S = 5.0


class FrameErrorLog:
    """Log exceptions raised while processing frames, without flooding the log.

    The first failure is logged with its traceback. After that, at most one
    traceback is logged every LOG_INTERVAL_S, with a count of the frames that
    failed since the last one logged.
    """

    def __init__(self, pipeline_name: str) -> None:
        self._pipeline_name = pipeline_name
        self._last_log_time = 0.0
        self._failures_since_log = 0

    def log_exception(self) -> None:
        """Call from an except block, once per frame that failed."""
        self._failures_since_log += 1
        now = time.time()
        if now - self._last_log_time < LOG_INTERVAL_S:
            return
        # Both go to stderr, which the launcher timestamps into the error log,
        # so the message stays next to its traceback.
        if self._last_log_time == 0.0:
            message = f"Error in the {self._pipeline_name} pipeline; skipping the frame:"
        else:
            frames = "frame" if self._failures_since_log == 1 else "frames"
            message = (
                f"Error in the {self._pipeline_name} pipeline; skipped {self._failures_since_log} {frames} "
                f"in the last {now - self._last_log_time:.0f} s. Latest:"
            )
        print(message, file=sys.stderr, flush=True)
        traceback.print_exc()
        self._last_log_time = now
        self._failures_since_log = 0
