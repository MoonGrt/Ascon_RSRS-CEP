"""Shared AES experiment FTDI and mailbox primitives; no ASCON design API."""
import struct

import time

CONTROL, INFO, STATUS, VERSION = 0x0002, 0x0004, 0x0006, 0xFFFC

KEY, NONCE, AD, PLAINTEXT, SEED = 0x0100, 0x0110, 0x0120, 0x0140, 0x0160

CIPHERTEXT, TAG = 0x0180, 0x0190

def select_backend(backend):
    """Prefer D2XX when installed; otherwise use the portable libusb backend."""
    if backend not in ("auto", "d2xx", "pyftdi"):
        raise ValueError(f"Unknown FTDI backend: {backend}")
    if backend != "pyftdi":
        try:
            import ftd2xx
            return "d2xx", ftd2xx
        except (ImportError, OSError) as exc:
            if backend == "d2xx":
                raise RuntimeError("Install ftd2xx and the FTDI D2XX driver") from exc
    try:
        from pyftdi.ftdi import Ftdi
        return "pyftdi", Ftdi
    except ImportError as exc:
        raise RuntimeError("Install pyftdi/pyusb, or ftd2xx with the D2XX driver") from exc

def list_devices(backend="auto"):
    """Read USB descriptors without opening a board FIFO or detaching drivers."""
    selected, driver = select_backend(backend)
    if selected == "d2xx":
        return [v.decode() for v in driver.listDevices() or []]
    import usb.core
    return [dict(serial=d.serial_number, manufacturer=d.manufacturer,
                 description=d.product, bus=d.bus, address=d.address,
                 interface="A", fifo_url=f"ftdi://ftdi:2232h:{d.serial_number}/1")
            for d in usb.core.find(find_all=True, idVendor=0x0403, idProduct=0x6010)]

class FtdiTransport:
    """Asynchronous FIFO access through D2XX or PyFtdi/libusb.

    The SASEBO EEPROM configures FT2232H channel A as a 245 FIFO. PyFtdi
    resets only selected interface A, temporarily detaches its kernel driver,
    and restores it on close. It never writes EEPROM or selects synchronous
    FIFO/MPSSE mode. An exact serial is required for this backend so a JTAG
    adapter sharing the same USB VID/PID is never selected by accident.
    """

    def __init__(self, index=0, serial=None, timeout=2.0, backend="auto"):
        if timeout <= 0:
            raise ValueError("FTDI timeout must be positive")
        self.backend, driver = select_backend(backend)
        self.timeout = timeout
        if self.backend == "d2xx":
            self.port = driver.openEx(serial.encode()) if serial else driver.open(index)
            self.port.setTimeouts(int(timeout * 1000), int(timeout * 1000))
            self.port.purge()
        else:
            if not serial:
                raise ValueError("PyFtdi requires --serial for the SASEBO controller; channel A is fixed")
            self.port = driver()
            try:
                self.port.open(0x0403, 0x6010, serial=serial, interface=1)
                self.port.timeouts = (min(100, max(1, int(timeout * 1000))),
                                      max(1, int(timeout * 1000)))
            except Exception:
                self.port.close()
                raise

    def write(self, data):
        write = self.port.write if self.backend == "d2xx" else self.port.write_data
        if write(data) != len(data):
            raise IOError("Short FTDI write")

    def read(self, count):
        deadline = time.monotonic() + self.timeout
        result = bytearray()
        while len(result) < count:
            if self.backend == "d2xx":
                result.extend(self.port.read(count - len(result)))
            else:
                # PyFtdi removes the two status bytes from each USB packet.
                result.extend(self.port.read_data_bytes(count - len(result), attempt=1))
            if time.monotonic() >= deadline and len(result) < count:
                raise TimeoutError(f"FTDI received {len(result)}/{count} bytes")
        return bytes(result)

    def close(self):
        self.port.close()

class Board:
    def __init__(self, transport, timeout=2.0):
        self.transport = transport
        self.timeout = timeout

    def write16(self, address, value):
        self.transport.write(struct.pack(">BHH", 1, address, value))

    def read16(self, address):
        self.transport.write(struct.pack(">BH", 0, address))
        return int.from_bytes(self.transport.read(2), "big")

    def write_bytes(self, address, data):
        if len(data) % 2:
            raise ValueError("The local bus requires whole 16-bit words")
        self.transport.write(b"".join(
            struct.pack(">BH", 1, address + offset) + data[offset:offset + 2]
            for offset in range(0, len(data), 2)))

    def read_bytes(self, address, length):
        if length % 2:
            raise ValueError("The local bus requires whole 16-bit words")
        self.transport.write(b"".join(struct.pack(">BH", 0, address + offset)
                                       for offset in range(0, length, 2)))
        return self.transport.read(length)

    def wait_ready(self):
        deadline = time.monotonic() + self.timeout
        while not self.read16(INFO) & 0x8000:
            if time.monotonic() >= deadline:
                raise TimeoutError("Firmware READY was not asserted")

    def reset(self):
        # A failed firmware may clear READY while retaining its identity.
        # An all-zero INFO still permits recovery before firmware has booted.
        info = self.read16(INFO)
        if info:
            firmware_identity(info | 0x8000)
        self.write16(CONTROL, 4)
        self.write16(CONTROL, 0)
        self.wait_ready()


def hex16(text):
    try:
        value = bytes.fromhex(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected hexadecimal bytes") from exc
    if len(value) != 16:
        raise argparse.ArgumentTypeError("Expected exactly 16 bytes (32 hex digits)")
    return value

def firmware_identity(info):
    base = info & 0xfffe
    names = {0x8200:"ncvcfb",0x8300:"stall",0x8400:"raesc",0x8500:"rcsc"}
    if base not in names:
        raise RuntimeError(f"Unknown AES firmware identity: {info:#x}")
    return dict(project=names[base],design="cm" if info & 1 else "baseline")
