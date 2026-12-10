#!/usr/bin/env python3
"""Numerical LeCroy Zoom(C1) waveform acquisition over VICP/TCP.

Single-shot acquisition mode and waveform *transfer* settings change.
The user's channel scales, trigger position/level, timebase and zoom stay intact.
Communication settings and the initial trigger mode are restored on close.
Fast mode pauses screen rendering only during acquisition. Close always enables
screen rendering so a stale DISP OFF state cannot keep the GUI blank.

Protocol references (Teledyne LeCroy):
https://www.teledynelecroy.com/doc/understanding-vicp-and-the-vicp-passport
https://www.teledynelecroy.com/doc/remote-control-synchronization
https://www.teledynelecroy.com/support/knowledgebase.aspx?docid=556&typeid=1
Field offsets are from the instrument's TEMPLATE? response, LECROY_2_3.
"""

from dataclasses import dataclass
import math
import re
import socket
import struct
import time

import numpy as np


class ScopeError(RuntimeError):
    """Instrument/protocol failure; the current record must not be accepted."""


class TriggerWindowError(ScopeError):
    """A zoom omits a trigger edge; retry validation using the full C3 record."""


@dataclass
class Waveform:
    samples: np.ndarray
    metadata: dict


def validate_trigger(power, trigger, level):
    """Check one active-low C3 pulse using calibrated volts, not GUI position."""
    p, m = power.metadata, trigger.metadata
    if p["trigger_time_raw_hex"] != m["trigger_time_raw_hex"]:
        raise ScopeError("Power and C3 trigger waveforms are from different acquisitions")
    volts = trigger.samples.astype(np.float64) * m["gain"] - m["offset"]
    high = volts >= level
    falling = np.flatnonzero(high[:-1] & ~high[1:])
    rising = np.flatnonzero(~high[:-1] & high[1:])
    if len(falling) > 1 or len(rising) > 1:
        raise ScopeError("C3 contains multiple trigger pulses; waveform rejected")
    if not high[0] or not high[-1] or not len(falling) or not len(rising):
        raise TriggerWindowError("Trigger zoom does not include both edges of the busy pulse")
    if falling[0] >= rising[0]:
        raise ScopeError("C3 is not an active-low busy pulse")
    edges = []
    for index in (falling[0], rising[0]):
        fraction = (level - volts[index]) / (volts[index + 1] - volts[index])
        edges.append(float(m["t0"] + (index + fraction) * m["dt"]))
    if abs(edges[0]) > max(2e-9, 5 * m["dt"]):
        raise ScopeError("C3 falling edge does not match the acquisition trigger origin")
    end = p["t0"] + (len(power.samples) - 1) * p["dt"]
    return dict(source=m["source"], threshold_volts=level,
                trigger_time_raw_hex=m["trigger_time_raw_hex"], sample_count=len(trigger.samples),
                dt=m["dt"], t0=m["t0"], gain=m["gain"], offset=m["offset"],
                falling_edge_seconds=edges[0], rising_edge_seconds=edges[1],
                busy_width_seconds=edges[1] - edges[0],
                power_window_covers_busy=bool(p["t0"] <= edges[0] + 2 * p["dt"] and
                                             end >= edges[1] - 2 * p["dt"]))


def _block(response):
    """Extract an IEEE definite-length block without interpreting binary bytes."""
    marker = response.find(b"#")
    if marker < 0 or marker + 2 > len(response):
        raise ScopeError(f"Missing binary waveform block: {response[:100]!r}")
    digit = response[marker + 1:marker + 2]
    if digit not in b"123456789":
        raise ScopeError("Waveform requires an IEEE definite-length binary block")
    digits = int(digit)
    start = marker + 2 + digits
    try:
        length = int(response[marker + 2:start])
    except ValueError as exc:
        raise ScopeError("Invalid waveform block length") from exc
    if start + length > len(response):
        raise ScopeError("Truncated waveform binary block")
    if response[start + length:].strip(b"\r\n \x00"):
        raise ScopeError("Unexpected bytes after waveform block")
    return memoryview(response)[start:start + length]


def parse_waveform(response, source="Z1"):
    """Decode one unsegmented WORD/BIN LECROY_2_3 waveform into raw int16.

    Volts = samples * gain - offset; seconds = t0 + arange(n) * dt.
    Averaged, sequence and extrema records are rejected rather than silently
    mixing several acquisitions into one cryptographic operation.
    """
    data = _block(response)
    if len(data) < 346 or bytes(data[:8]) != b"WAVEDESC":
        raise ScopeError("Missing/short LECROY_2_3 WAVEDESC")
    order_bytes = bytes(data[34:36])
    if order_bytes == b"\x01\x00":
        endian = "<"
    elif order_bytes == b"\x00\x00":
        endian = ">"
    else:
        raise ScopeError(f"Invalid waveform byte order: {order_bytes!r}")

    def field(code, offset):
        return struct.unpack_from(endian + code, data, offset)[0]

    def string(offset, length):
        return bytes(data[offset:offset + length]).split(b"\x00", 1)[0].decode(
            "ascii", errors="replace").strip()

    if field("h", 32) != 1:
        raise ScopeError("Expected WORD waveform transfer (16-bit samples)")
    template = string(16, 16)
    if template != "LECROY_2_3":
        raise ScopeError(f"Unsupported waveform template: {template}")
    lengths = [field("i", offset) for offset in range(36, 76, 4)]
    if any(length < 0 for length in lengths) or lengths[0] < 346:
        raise ScopeError("Invalid waveform descriptor/block sizes")
    descriptor, user, reserved, trigger_times, ris_times, reserved_array = lengths[:6]
    array_bytes, second_array_bytes = lengths[6:8]
    count, first, last = (field("i", offset) for offset in (116, 124, 128))
    first_point, sparsing = field("i", 132), field("i", 136)
    subarrays, sweeps = field("i", 144), field("i", 148)
    record_type, processing = field("h", 316), field("h", 318)
    if subarrays != 1 or sweeps != 1 or record_type not in (0, 1):
        raise ScopeError("Require one real-time, non-averaged acquisition per trace "
                         f"(subarrays={subarrays}, sweeps={sweeps}, type={record_type})")
    if second_array_bytes or trigger_times or ris_times or processing in (5, 6, 7):
        raise ScopeError("Sequence/RIS/extrema/rolling/invalid waveform is unsupported")
    # WFSU is explicitly set to transfer every point from the beginning.
    if first_point != 0 or sparsing not in (0, 1):
        raise ScopeError("Partial/sparsed transfer would change the trace time axis")
    if count <= 0 or array_bytes != count * 2 or not 0 <= first <= last < count:
        raise ScopeError("Inconsistent waveform sample count/valid range")
    array_start = sum(lengths[:6])
    if array_start + array_bytes > len(data):
        raise ScopeError("Truncated waveform sample array")
    dt, gain, offset = field("f", 176), field("f", 156), field("f", 160)
    t0 = field("d", 180) + first * dt
    if not all(math.isfinite(value) for value in (dt, t0, gain, offset)) or dt <= 0:
        raise ScopeError("Invalid waveform scaling")
    # Native contiguous int16, retaining only this trace and its small metadata.
    samples = np.frombuffer(data, dtype=endian + "i2", count=count,
                            offset=array_start)[first:last + 1].astype(np.int16, copy=True)
    seconds = field("d", 296)
    minute, hour, day, month = struct.unpack_from("4B", data, 304)
    year = field("h", 308)
    trigger_time = f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{seconds:012.9f}"
    metadata = {
        "source": source, "template": template, "dt": dt, "t0": t0,
        "gain": gain, "offset": offset, "voltage_unit": string(196, 48),
        "time_unit": string(244, 48), "sample_count": len(samples),
        "raw_sample_count": count, "first_valid_point": first,
        "last_valid_point": last, "nominal_bits": field("h", 172),
        "trigger_time": trigger_time, "trigger_time_raw_hex": bytes(data[296:312]).hex(),
        "subarray_count": subarrays, "sweeps_per_acquisition": sweeps,
        "record_type": record_type, "processing_done": processing,
        "voltage_formula": "samples * gain - offset",
        "time_formula": "t0 + sample_index * dt",
    }
    return Waveform(samples, metadata)


class Scope:
    """One VICP connection; arm immediately before the corresponding board job."""

    def __init__(self, host="10.101.15.128", source="auto", timeout=10.0, port=1861,
                 fast=False, live=False):
        if timeout <= 0:
            raise ValueError("Scope timeout must be positive")
        if live and fast:
            raise ValueError("Live viewing cannot suspend screen updates")
        self.host, self.port, self.timeout = host, int(port), float(timeout)
        self.fast = bool(fast)
        self._socket = None
        self._saved = {}
        self._sequence = 0
        self._armed = False
        self._last_trigger = None
        self._acquisition_index = 0
        self.metadata = {}
        try:
            self._socket = socket.create_connection((host, self.port), timeout=self.timeout)
            # STOP and its following query are separate short writes. Nagle
            # plus a delayed ACK otherwise introduces ~40 ms per acquisition.
            self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._socket.settimeout(self.timeout)
            identity = self.query("*IDN?")
            if "LECROY" not in identity.upper() and "TELEDYNE" not in identity.upper():
                raise ScopeError(f"Expected a LeCroy VICP oscilloscope, received {identity!r}")
            if live:
                # GUI owns acquisition settings while the host sends tasks.
                # No sample-mode/zoom/transfer checks are needed without storage.
                self._saved = {key: self.query(key + "?") for key in ("TRMD", "DISP")}
                self.metadata = {"host": host, "identity": identity, "live_view": True}
                self.write("DISP ON")
                self.write("TRMD NORM")
                if self._integer(self.query("*OPC?")) != 1:
                    raise ScopeError("Failed to enable live viewing")
                return
            self._saved = {key: self.query(key + "?")
                           for key in ("TRMD", "CFMT", "CORD", "WFSU", "DISP")}
            self._zooms = self._visible_zooms()
            self.source, zoom = self._find_source(source)
            channels = {name: {"visible": self.query(name + ":TRA?"),
                               "scale": self.query(name + ":VDIV?"),
                               "offset": self.query(name + ":OFST?"),
                               "average_sweeps": self._vbs(f"app.Acquisition.{name}.AverageSweeps")}
                        for name in ("C1", "C3")}
            trigger_select = self.query("TRSE?")
            trigger_slope = self.query("C3:TRSL?")
            trigger_level = self.query("C3:TRLV?")
            if not re.search(r"\bSR,C3(?:,|$)", trigger_select.upper()) or not trigger_slope.upper().endswith("NEG"):
                raise ScopeError("SASEBO capture requires the configured C3 falling-edge trigger")
            level_match = re.search(r"TRLV\s+([+\-0-9.Ee]+)", trigger_level)
            if not level_match:
                raise ScopeError(f"Cannot decode the configured C3 trigger level: {trigger_level}")
            self._trigger_level = float(level_match[1])
            self._trigger_width = None
            candidates = [name for name, settings in self._zooms.items()
                          if settings["source"].upper() == "C3"]
            self._trigger_source = candidates[0] if len(candidates) == 1 else "C3"
            self.metadata = {
                "host": host, "port": self.port, "protocol": "VICP",
                "identity": identity, "waveform_source": self.source,
                "zoom_confirmed_c1": zoom is not None, "zoom": zoom,
                "initial_trigger_mode": self._saved["TRMD"],
                "timebase": self.query("TDIV?"), "trigger_delay": self.query("TRDL?"),
                "trigger_select": trigger_select,
                "trigger_slope": trigger_slope, "trigger_level": trigger_level,
                "trigger_waveform_source": self._trigger_source,
                "channels": channels, "zooms": self._zooms,
                "c1_scale": channels["C1"]["scale"], "c1_offset": channels["C1"]["offset"],
                "sample_mode": self._vbs("app.Acquisition.Horizontal.SampleMode"),
                "sample_rate": self._vbs("app.Acquisition.Horizontal.SampleRate"),
                "c1_average_sweeps": channels["C1"]["average_sweeps"],
                "original_transfer_settings": dict(self._saved),
                "tcp_nodelay": True, "fast_acquisition": self.fast,
                "display_updates_suspended": self.fast,
            }
            if self.metadata["sample_mode"].upper() != "REALTIME":
                raise ScopeError("One encryption per trace requires real-time acquisition")
            if float(self.metadata["c1_average_sweeps"]) != 1:
                raise ScopeError("Disable C1 averaging before capturing one encryption per trace")
            if float(channels["C3"]["average_sweeps"]) != 1:
                raise ScopeError("Disable C3 averaging before per-task trigger validation")
            self.write("CFMT DEF9,WORD,BIN")
            self.write("CORD LO")
            self.write("WFSU SP,1,NP,0,FP,0,SN,0")
            self.write("DISP OFF" if self.fast else "DISP ON")
            if self._integer(self.query("CMR?")):
                raise ScopeError("Scope rejected waveform transfer setup")
        except BaseException:
            self.close()
            raise

    def _read_exact(self, length):
        result = bytearray(length)
        view = memoryview(result)
        offset = 0
        while offset < length:
            received = self._socket.recv_into(view[offset:])
            if not received:
                raise ScopeError("Oscilloscope closed the VICP connection")
            offset += received
        return result

    def write(self, command):
        if not self._socket:
            raise ScopeError("Scope connection is closed")
        payload = (command.rstrip("\n") + "\n").encode("ascii")
        self._sequence = self._sequence % 255 + 1
        self._socket.sendall(struct.pack(">BBBBI", 0x81, 1, self._sequence, 0, len(payload)) + payload)

    def _response(self):
        chunks = []
        while True:
            operation, version, sequence, reserved, size = struct.unpack(
                ">BBBBI", self._read_exact(8))
            if version != 1:
                raise ScopeError(f"Unsupported VICP protocol version: {version}")
            # Keep one waveform in memory. EOI can be a distinct empty packet.
            payload = self._read_exact(size)
            if operation & 0x80:
                chunks.append(payload)
            if operation & 0x01:
                return b"".join(chunks)

    def query_binary(self, command):
        self.write(command)
        return self._response()

    def query(self, command):
        return self.query_binary(command).decode("ascii").strip()

    def _vbs(self, expression):
        result = self.query(f"VBS? 'return={expression}'")
        return re.sub(r"^VBS\s+", "", result).strip().strip('"')

    @staticmethod
    def _integer(response):
        try:
            return int(response.rsplit(None, 1)[-1])
        except (ValueError, IndexError) as exc:
            raise ScopeError(f"Invalid integer instrument response: {response!r}") from exc

    def _zoom_settings(self, source):
        return {"source": self._vbs(f"app.Zoom.{source}.Source"),
                "definition": self.query(f"{source}:DEF?"),
                "horizontal_zoom": self._vbs(f"app.Zoom.{source}.Zoom.HorZoom"),
                "horizontal_center": self._vbs(f"app.Zoom.{source}.Zoom.HorCenter"),
                "vertical_zoom": self._vbs(f"app.Zoom.{source}.Zoom.VerZoom"),
                "vertical_center": self._vbs(f"app.Zoom.{source}.Zoom.VerCenter")}

    def _visible_zooms(self):
        result = {}
        for number in range(1, 9):
            source = f"Z{number}"
            visible = self._vbs(f"app.Zoom.{source}.View")
            if visible in ("-1", "1", "True", "TRUE"):
                settings = self._zoom_settings(source)
                settings["visible"] = visible
                result[source] = settings
        return result

    def _find_source(self, requested):
        requested = requested.upper()
        if requested == "AUTO":
            zooms = self._zooms
            candidates = [name for name, settings in zooms.items() if settings["source"].upper() == "C1"]
            if len(candidates) != 1:
                raise ScopeError("Require exactly one visible Zoom(C1), or select it explicitly "
                                 f"with --trace-source Z1 (found {candidates})")
            requested = candidates[0]
        if re.fullmatch(r"Z[1-8]", requested):
            settings = self._zooms.get(requested) or self._zoom_settings(requested)
            origin = settings["source"]
            if origin.upper() != "C1":
                raise ScopeError(f"{requested} is a zoom of {origin}, expected C1")
            return requested, settings
        if requested == "C1":
            return requested, None
        raise ValueError("Waveform source must be auto, Z1..Z8, or explicitly C1")

    def arm(self):
        if self._armed:
            raise ScopeError("Read the pending trace before arming the next job")
        if getattr(self, "fast", False):
            # INR trigger-ready is the actual arm criterion; a preceding OPC
            # unnecessarily waits for unrelated instrument processing. Clear
            # the old status after STOP, then retain both readiness and early-
            # trigger checks. Completion still uses WAIT + OPC in capture().
            self.query("TRMD STOP;INR?")
            self.write("TRMD SINGLE")
            deadline = time.monotonic() + self.timeout
            while True:
                state = self._integer(self.query("INR?"))
                if state & 1:
                    raise ScopeError("Scope triggered before the encryption command; trace rejected")
                if state & 8192:
                    self._armed = True
                    return
                if time.monotonic() >= deadline:
                    raise TimeoutError("Scope did not report trigger ready")
                time.sleep(0.001)
        # Stop any preceding acquisition and discard its status events. SINGLE
        # never forces a trigger. OPC waits for arm/calibration, not for trigger.
        self.write("TRMD STOP")
        self.query("INR?")
        if self._integer(self.query("TRMD SINGLE;*OPC?")) != 1:
            raise ScopeError("Oscilloscope failed to arm")
        deadline = time.monotonic() + self.timeout
        while True:
            state = self._integer(self.query("INR?"))
            if state & 1:
                raise ScopeError("Scope triggered before the encryption command; trace rejected")
            if state & 8192:
                self._armed = True
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("Scope did not report trigger ready")
            time.sleep(0.01)

    def capture(self):
        if not self._armed:
            raise ScopeError("arm() must precede each board encryption and waveform read")
        # WAIT may itself time out successfully, hence the mandatory fresh INR
        # and STOP checks after OPC has finished the dependent zoom processing.
        wait_seconds = max(1, math.ceil(self.timeout))
        previous_timeout = self._socket.gettimeout()
        self._socket.settimeout(wait_seconds + max(2.0, self.timeout))
        try:
            if self._integer(self.query(f"WAIT {wait_seconds};*OPC?")) != 1:
                raise ScopeError("Waveform processing did not complete")
            state = self._integer(self.query("INR?"))
            mode = self.query("TRMD?")
            if not state & 1 or not mode.upper().endswith("STOP"):
                raise TimeoutError("No fresh single-shot trigger; refusing the previous waveform")
            wave = parse_waveform(self.query_binary(f"{self.source}:WF? ALL"), self.source)
            timestamp = wave.metadata["trigger_time_raw_hex"]
            if timestamp == self._last_trigger:
                raise ScopeError("Duplicate waveform trigger timestamp; trace rejected")
            if getattr(self, "_trigger_source", None):
                trigger = parse_waveform(self.query_binary(f"{self._trigger_source}:WF? ALL"),
                                         self._trigger_source)
                try:
                    checked = validate_trigger(wave, trigger, self._trigger_level)
                except TriggerWindowError:
                    if self._trigger_source == "C3":
                        raise
                    trigger = parse_waveform(self.query_binary("C3:WF? ALL"), "C3")
                    checked = validate_trigger(wave, trigger, self._trigger_level)
                    checked["fallback_from_zoom"] = self._trigger_source
                width = checked["busy_width_seconds"]
                if self._trigger_width is not None and abs(width - self._trigger_width) > max(5 * checked["dt"], .01 * self._trigger_width):
                    raise ScopeError("C3 busy width changed during capture; waveform rejected")
                self._trigger_width = width
                wave.metadata["trigger_validation"] = checked
            self._last_trigger = timestamp
            self._acquisition_index += 1
            wave.metadata.update({"fresh_acquisition": True, "inr_after_capture": state,
                                  "acquisition_index": self._acquisition_index,
                                  "trigger_mode_after_capture": mode})
            return wave
        finally:
            self._armed = False
            self._socket.settimeout(previous_timeout)

    def close(self):
        if self._socket is None:
            return
        try:
            # In case an error/interrupt left a single-shot acquisition armed.
            if self._saved:
                self.write("TRMD STOP")
                for key in ("CFMT", "CORD", "WFSU"):
                    if key in self._saved:
                        self.write(self._saved[key])
                # Restoring an inherited DISP OFF left the GUI unable to redraw
                # waveforms when opening Timebase. Display freezing is only a
                # temporary acquisition optimization, never an exit state.
                self.write("DISP ON")
                if "TRMD" in self._saved:
                    self.write(self._saved["TRMD"])
                # VICP writes can still be queued in the instrument. Closing
                # immediately after DISP ON left the HDO6104B at DISP OFF.
                if self._integer(self.query("*OPC?")) != 1:
                    raise ScopeError("Scope did not confirm restored display/settings")
        except (OSError, ScopeError):
            pass
        finally:
            self._socket.close()
            self._socket = None
            self._armed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
