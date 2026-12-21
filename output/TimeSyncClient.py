import socket
import statistics
import struct
import threading
import time
from typing import List, Union

import ntcore


class TimeSyncClient:
    """Keeps measuring the offset from ntcore's clock to the robot's.

    ntcore stamps each value that it sends to the robot with the robot's time:
    the local time plus an offset to the robot's clock. It measures that offset
    only once, from one ping when it connects. The offset is off by any delay
    on that ping, and then by however far the two clocks drift apart for as
    long as the connection lasts, which can be tens of milliseconds an hour.
    Frames stamped with it can reach the robot looking older than they are, or
    as if they were captured in the future.

    This measures the offset again every second, using PhotonVision's time sync
    protocol: photonlib's TimeSyncServer on the robot answers each ping on UDP
    port 5810 with the robot's time. Like PhotonVision, it uses the median of
    the last 30 measurements, which shrugs off a slow reply.

    get_correction_us gives how far ntcore's offset is off. Adding it to a
    timestamp before publishing it makes ntcore deliver it in the robot's time.
    """

    PORT = 5810
    PING_INTERVAL_S = 1.0
    MEASUREMENT_COUNT = 30
    # Without a reply for this long, the robot isn't answering, so stop
    # correcting and fall back on ntcore's offset.
    STALE_AFTER_S = 5.0

    # PhotonVision's messages: version, message ID, the client's time when it
    # sent the ping, and, in a reply, the robot's time when it answered.
    _PING = struct.Struct("<BBQ")
    _PONG = struct.Struct("<BBQQ")
    _VERSION = 1
    _PING_ID = 1
    _PONG_ID = 2

    def __init__(self, server_ip: str, device_id: str):
        self._server_ip = server_ip
        self._nt = ntcore.NetworkTableInstance.getDefault()
        self._lock = threading.Lock()
        self._offsets_us: List[int] = []
        self._offset_us = 0
        self._nt_offset_us: Union[None, int] = None
        self._rtt_us = 0
        self._last_reply_time: Union[None, float] = None

        table = self._nt.getTable("/" + device_id + "/output")
        self._synced_pub = table.getBooleanTopic("time_synced").publish()
        self._correction_pub = table.getDoubleTopic("time_sync_correction").publish()
        self._rtt_pub = table.getDoubleTopic("time_sync_rtt").publish()
        self._synced_pub.set(False)

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def get_correction_us(self) -> int:
        """How far ntcore's offset to the robot's clock is off, in microseconds.

        0 while the robot isn't answering, so that timestamps are what ntcore
        alone makes them.
        """
        with self._lock:
            # ntcore measures a new offset only when it connects again. Until
            # the next ping, this one might belong to the old connection.
            if not self._is_synced() or self._nt.getServerTimeOffset() != self._nt_offset_us:
                return 0
            return self._offset_us - self._nt_offset_us

    def _is_synced(self) -> bool:
        return self._last_reply_time is not None and time.monotonic() - self._last_reply_time < self.STALE_AFTER_S

    def _run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while True:
            started = time.monotonic()
            try:
                self._ping(sock)
            except OSError:
                # The robot isn't on the network yet; try again at the next ping
                pass
            self._publish_status()
            time.sleep(max(0.0, self.PING_INTERVAL_S - (time.monotonic() - started)))

    def _ping(self, sock: socket.socket) -> None:
        nt_offset_us = self._nt.getServerTimeOffset()
        if nt_offset_us is None:
            # Not connected to the robot
            return
        if nt_offset_us != self._nt_offset_us:
            # ntcore connected again, perhaps to robot code that restarted with
            # a clock of its own, so measure from scratch
            with self._lock:
                self._offsets_us.clear()
                self._nt_offset_us = nt_offset_us
                self._last_reply_time = None

        send_time_us = ntcore._now()
        sock.sendto(self._PING.pack(self._VERSION, self._PING_ID, send_time_us), (self._server_ip, self.PORT))
        server_time = self._receive_reply(sock, send_time_us)
        if server_time is None:
            return
        reply_time_us = ntcore._now()

        # Assume that the robot answered halfway between the ping and the reply
        midpoint_us = (send_time_us + reply_time_us) // 2
        server_time_us = self._to_microseconds(server_time, midpoint_us + nt_offset_us)
        with self._lock:
            self._offsets_us.append(server_time_us - midpoint_us)
            del self._offsets_us[: -self.MEASUREMENT_COUNT]
            self._offset_us = round(statistics.median(self._offsets_us))
            self._rtt_us = reply_time_us - send_time_us
            self._last_reply_time = time.monotonic()

    def _receive_reply(self, sock: socket.socket, send_time_us: int) -> Union[None, int]:
        """The robot's time in its reply to the ping sent at send_time_us.

        None if the reply doesn't arrive before the next ping is due. Replies
        to earlier pings, which arrived too late, are skipped.
        """
        deadline = time.monotonic() + self.PING_INTERVAL_S
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            sock.settimeout(remaining)
            try:
                data, _ = sock.recvfrom(self._PONG.size + 1)
            except socket.timeout:
                return None
            if len(data) != self._PONG.size:
                continue
            version, message_id, client_time, server_time = self._PONG.unpack(data)
            if version == self._VERSION and message_id == self._PONG_ID and client_time == send_time_us:
                return server_time

    @staticmethod
    def _to_microseconds(server_time: int, expected_us: int) -> int:
        """The robot's time in microseconds.

        From 2027, the robot answers in nanoseconds; before, in microseconds.
        ntcore's offset is good to a few milliseconds, so the expected time
        tells which.
        """
        if abs(server_time / 1000 - expected_us) < abs(server_time - expected_us):
            return server_time // 1000
        return server_time

    def _publish_status(self) -> None:
        with self._lock:
            synced = self._is_synced()
            correction_us = self._offset_us - self._nt_offset_us if synced else 0
            rtt_us = self._rtt_us if synced else 0
        self._synced_pub.set(synced)
        self._correction_pub.set(correction_us / 1000000.0)
        self._rtt_pub.set(rtt_us / 1000000.0)

