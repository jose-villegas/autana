"""A console line the UART's RX timeout missed is still read, under QEMU.

QEMU's RX timeout fires once. On a slow host it can expire inside the
driver's interrupt, after the FIFO was read and before the flag is cleared,
and bytes that arrived meanwhile wait for an interrupt that never comes. The
test makes that state over QEMU's gdb stub: it masks the RX interrupts, lets
the timeout fire on a waiting line, clears it as the driver would, unmasks.
"""
import socket
import time

import pytest

from console_pytest import REPLY_TIMEOUT_S
from device_capture import IMU_QUARTER_RE

# The console's UART under QEMU (sdkconfig.defaults.qemu).
UART0 = 0x60000000
INT_RAW = UART0 + 0x4
INT_ENA = UART0 + 0xC
INT_CLR = UART0 + 0x10
STATUS = UART0 + 0x1C
RXFIFO_FULL = 1 << 0
RXFIFO_TOUT = 1 << 8
RXFIFO_CNT_MASK = 0xFF
# A request whose reply nothing else prints: the boot's BUILD_ID could stand in for it.
REQUEST = "IMU quarter 1"
# How long the guest runs between looks at the UART while the line settles.
SETTLE_STEP_S = 0.2


@pytest.fixture
def gdb_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def qemu_extra_args(qemu_extra_args, gdb_port):
    if qemu_extra_args is None:
        return None
    return f"{qemu_extra_args} -gdb tcp:127.0.0.1:{gdb_port}"


class GdbStub:
    """The gdb remote protocol, as much as reading and writing a register needs."""

    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=REPLY_TIMEOUT_S)
        self.pending = b""
        self.command("?")
        # Debug accesses write RAM only; physical ones reach the UART's registers.
        assert self.command("Qqemu.PhyMemMode:1") == "OK"

    def _byte(self):
        if not self.pending:
            self.pending = self.sock.recv(4096)
            assert self.pending, "gdb stub closed the connection"
        byte, self.pending = self.pending[:1], self.pending[1:]
        return byte

    def _send(self, payload):
        checksum = sum(payload.encode()) % 256
        self.sock.sendall(f"${payload}#{checksum:02x}".encode())
        assert self._byte() == b"+", payload

    def _reply(self):
        while self._byte() != b"$":
            pass
        data = b""
        while (byte := self._byte()) != b"#":
            data += byte
        self._byte()
        self._byte()
        self.sock.sendall(b"+")
        return data.decode()

    def command(self, payload):
        self._send(payload)
        return self._reply()

    def read32(self, address):
        return int.from_bytes(bytes.fromhex(self.command(f"m{address:x},4")), "little")

    def write32(self, address, value):
        assert self.command(f"M{address:x},4:{value.to_bytes(4, 'little').hex()}") == "OK"

    def run_for(self, seconds):
        self._send("c")
        time.sleep(seconds)
        self.sock.sendall(b"\x03")
        self._reply()

    def detach(self):
        self.command("D")
        self.sock.close()


def test_a_line_whose_rx_timeout_was_cleared_is_still_read(console, gdb_port):
    if not hasattr(console.dut, "qemu"):
        pytest.skip("needs QEMU's gdb stub")
    gdb = GdbStub(gdb_port)
    enabled = gdb.read32(INT_ENA)
    gdb.write32(INT_ENA, enabled & ~(RXFIFO_FULL | RXFIFO_TOUT))
    console.dut.write(REQUEST)
    line = len(REQUEST) + 1
    deadline = time.monotonic() + REPLY_TIMEOUT_S
    while True:
        gdb.run_for(SETTLE_STEP_S)
        waiting = gdb.read32(STATUS) & RXFIFO_CNT_MASK
        fired = gdb.read32(INT_RAW) & RXFIFO_TOUT
        if (waiting == line and fired) or time.monotonic() > deadline:
            break
    assert waiting == line, waiting
    assert fired, "the RX timeout did not fire"
    gdb.write32(INT_CLR, RXFIFO_TOUT)
    gdb.write32(INT_ENA, enabled)
    gdb.detach()

    reply = console.dut.expect(IMU_QUARTER_RE.pattern.encode(), timeout=REPLY_TIMEOUT_S)
    assert reply[1] == b"1", reply[0]
