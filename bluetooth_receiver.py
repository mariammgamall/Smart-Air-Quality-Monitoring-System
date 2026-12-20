"""Bluetooth Low Energy (BLE) receiver module using Bleak.

Designed for receiving indoor environmental telemetry from an Arduino Nicla Sense
ME over BLE. Matching BLE UUIDs are configured in
``arduino/nicla_sensor/nicla_sensor.ino``.

BLE Packet Length & Chunking Protocol (MTU-Safe Design):
    Standard BLE 4.x/5.x notifications have a guaranteed baseline ATT payload
    of 20 bytes (minimum ATT MTU 23 - 3 bytes ATT header) when higher MTU
    negotiation is unavailable or incomplete. A complete JSON reading is
    typically 75-110 bytes, so sending raw JSON in a single notification can be
    silently truncated on hosts/links that do not negotiate a larger MTU.

    To guarantee reliable transmission on any BLE link without truncating JSON:
      - ``arduino/nicla_sensor/nicla_sensor.ino`` splits each JSON reading into <=20-byte
        framed chunks:
            ``PPIT:<payload_slice>``
        where:
            * ``PP`` = 2-hex-digit packet ID (00..FF)
            * ``I``  = 1-hex-digit zero-based chunk index (0..F)
            * ``T``  = 1-hex-digit total chunk count (1..F)
            * ``:``  = header delimiter
            * ``<payload_slice>`` = up to 15 UTF-8 bytes of the JSON string
      - ``BLEChunkReassembler`` buffers chunks by ``packet_id``, verifies ordering
        and completeness (0..total-1), discards incomplete/timed-out packets, and
        only forwards a complete string to ``parse_ble_payload()``.
      - Complete unchunked JSON objects (``{...}``) are also accepted when a
        connection supports larger payloads or during direct testing, provided
        they decode as complete valid JSON.
"""

from __future__ import annotations  # Import helpers to enable deferred evaluation of type annotations.

import asyncio  # Import the module to manage asynchronous BLE tasks.
from datetime import datetime  # Import helpers to work with timestamps and time intervals.
import json  # Import the module to encode and decode JSON payloads.
import math  # Import the module to validate finite numeric inputs.
import re  # Import the module to match framed BLE headers.
import threading  # Import the module to manage the receiver worker and locks.
import time  # Import the module to measure elapsed time without wall-clock jumps.
from typing import Any, Callable  # Import helpers to provide type hints.
import uuid  # Import the module to validate BLE UUIDs.

from classification import validate_iaq_accuracy  # Import helpers to classify IAQ and validate accuracy.

try:  # Attempt the operation and handle failures below.
    from bleak import BleakClient, BleakScanner  # Import helpers to discover and connect to BLE peripherals.
    BLEAK_AVAILABLE = True  # Set Bleak availability flag to True.
except ImportError:  # pragma: no cover - handled gracefully when bleak is absent
    BleakClient = None  # type: ignore[assignment]
    BleakScanner = None  # type: ignore[assignment]
    BLEAK_AVAILABLE = False  # Set Bleak availability flag to False.


# ==============================================================================
# BLE HARDWARE CONFIGURATION (MUST MATCH arduino/nicla_sensor/nicla_sensor.ino EXACTLY)
# ==============================================================================
# Generated 128-bit UUIDv4 values shared between Nicla Sense ME and Python BLE.
BLE_SERVICE_UUID = "cfa07d58-d118-4e82-b49a-929e9819dbf6"  # Set shared BLE service UUID to “cfa07d58-d118-4e82-b49a-929e9819dbf6”.
BLE_ENV_CHAR_UUID = "db7edfc8-ef05-4c33-899c-99c48940a9a4"  # Set shared BLE data characteristic UUID to “db7edfc8-ef05-4c33-899c-99c48940a9a4”.

DEFAULT_DEVICE_NAME = "NiclaAQ"  # Set advertised device name to “NiclaAQ”.

# Sentinel distinguishing "do not change last_error" from "clear last_error (None)"
_UNSET = object()  # Create a unique sentinel to distinguish omitted updates from explicit None.

_CHUNK_FRAME_RE = re.compile(r"^([0-9A-Fa-f]{2})([0-9A-Fa-f])([0-9A-Fa-f]):(.*)$", re.DOTALL)  # Compile the BLE framing pattern; store as regular expression for PPIT: BLE framing.


def is_valid_uuid(value: str) -> bool:  # Validate a UUID string using the standard ``uuid.UUID`` parser.
    """Validate a UUID string using the standard ``uuid.UUID`` parser."""
    if not isinstance(value, str):  # Reject UUID inputs that are not strings.
        return False  # Return False.
    cleaned = value.strip()  # Trim surrounding whitespace from value; store as cleaned text.
    if not cleaned or cleaned.startswith("REPLACE_WITH_"):  # Reject blank UUIDs and unresolved placeholder values.
        return False  # Return False.
    try:  # Attempt the operation and handle failures below.
        parsed = uuid.UUID(cleaned)  # Parse the UUID string; store as parsed.
    except (ValueError, AttributeError, TypeError):  # Handle (ValueError, AttributeError, TypeError) using the following failure path.
        return False  # Return False.
    if parsed.int == 0:  # Check whether int equals 0.
        return False  # Return False.
    return str(parsed) == cleaned.lower()  # Require canonical UUID spelling, ignoring case.


def is_ble_configured(  # Return True only when both Service and Characteristic UUIDs are valid non-zero UUIDs.
    service_uuid: str = BLE_SERVICE_UUID,  # Accept BLE service UUID as a parameter.
    char_uuid: str = BLE_ENV_CHAR_UUID,  # Accept BLE characteristic UUID as a parameter.
) -> bool:  # Complete the function signature and specify its return type.
    """Return True only when both Service and Characteristic UUIDs are valid non-zero UUIDs."""
    return (  # Require valid and distinct service and characteristic UUIDs.
        is_valid_uuid(service_uuid)  # Check for a valid nonzero UUID string.
        and is_valid_uuid(char_uuid)  # Check for a valid nonzero UUID string.
        and service_uuid.strip().lower() != char_uuid.strip().lower()  # Require the normalized UUIDs to be distinct.
    )


def _safe_float(value: Any) -> float | None:  # Convert a numeric BLE input to a finite float or None.
    """Convert numeric JSON value to finite float, else None."""
    if value is None or isinstance(value, (bool, str)):  # Reject missing values, Booleans and numeric-looking strings.
        return None  # Return None to indicate no usable result.
    if not isinstance(value, (int, float)):  # Reject input that is not a numeric integer or float.
        return None  # Return None to indicate no usable result.
    try:  # Attempt the operation and handle failures below.
        num = float(value)  # Convert to a decimal number from value; store as num.
    except (ValueError, OverflowError):  # Handle (ValueError, OverflowError) using the following failure path.
        return None  # Return None to indicate no usable result.
    return num if math.isfinite(num) else None  # Return the numeric value only when finite; otherwise None.


def _safe_accuracy_int(value: Any) -> int | None:  # Validate the accuracy field strictly as an integer from 0 to 3.
    """Validate incoming BSEC accuracy strictly as integer 0..3, else None."""
    acc_int, _, _, _ = validate_iaq_accuracy(value)  # Validate accuracy and retain the integer only; ignore labels and confidence details.
    return acc_int  # Return validated accuracy integer.


def parse_ble_payload(raw_data: bytes | bytearray | str) -> dict[str, Any]:  # Parse a complete BLE JSON payload into the unified reading dictionary.
    """Parse a complete BLE JSON payload into the unified reading dictionary.

    Rejects truncated, malformed, non-JSON, or field-empty messages.
    """
    if isinstance(raw_data, (bytes, bytearray)):  # Check whether received BLE bytes or text is of type (bytes, bytearray).
        try:  # Attempt the operation and handle failures below.
            text = raw_data.decode("utf-8").strip()  # Decode received UTF-8 bytes and remove surrounding whitespace.
        except UnicodeDecodeError as exc:  # Handle UnicodeDecodeError using the following failure path.
            raise ValueError(f"Invalid UTF-8 in BLE payload: {exc}") from exc  # Raise ValueError with details of the failure.
    elif isinstance(raw_data, str):  # Check whether received BLE bytes or text is of type str.
        text = raw_data.strip()  # Remove surrounding whitespace from a received string.
    else:  # Otherwise, use the alternative branch.
        raise ValueError("BLE payload must be bytes or str.")  # Raise ValueError with the stated problem.

    if not text:  # Reject an empty BLE payload before JSON parsing.
        raise ValueError("Received empty BLE payload.")  # Raise ValueError with the stated problem.

    if not (text.startswith("{") and text.endswith("}")):  # Require an apparently complete JSON object before decoding.
        raise ValueError("Incomplete or non-object BLE JSON payload.")  # Raise ValueError with the stated problem.

    try:  # Attempt the operation and handle failures below.
        payload = json.loads(text)  # Decode JSON text from text; store as payload.
    except json.JSONDecodeError as exc:  # Handle json.JSONDecodeError using the following failure path.
        raise ValueError(f"Malformed JSON in BLE payload: {exc}") from exc  # Raise ValueError with details of the failure.

    if not isinstance(payload, dict):  # Check whether not payload is of type dict.
        raise ValueError("BLE JSON payload must decode to a JSON object.")  # Raise ValueError with the stated problem.

    temperature_c = _safe_float(  # Extract the temperature and reject missing or invalid numeric input.
        payload.get("t") if "t" in payload else payload.get("temperature_c")  # Prefer the compact firmware temperature key t; otherwise use its long name.
    )
    humidity_pct = _safe_float(  # Extract relative humidity and reject missing or invalid numeric input.
        payload.get("h") if "h" in payload else payload.get("humidity_pct")  # Prefer compact humidity key h; otherwise use its long name.
    )
    pressure_hpa = _safe_float(  # Extract atmospheric pressure and reject invalid numeric input.
        payload.get("p") if "p" in payload else payload.get("pressure_hpa")  # Prefer compact atmospheric-pressure key p; otherwise use its long name.
    )
    gas_resistance_ohms = _safe_float(  # Extract gas resistance and reject invalid numeric input.
        payload.get("g") if "g" in payload else payload.get("gas_resistance_ohms")  # Prefer the short gas-resistance key g; fall back to its long name.
    )
    iaq = _safe_float(payload.get("iaq"))  # Accept only finite numeric input or return None for; store as IAQ index.
    raw_acc = payload.get("acc") if "acc" in payload else payload.get("iaq_accuracy")  # Select incoming accuracy value according to the stated condition.
    iaq_accuracy = _safe_accuracy_int(raw_acc)  # Validate the BLE accuracy field; store as BSEC accuracy level.
    eco2_ppm = _safe_float(  # Extract the BSEC CO2-equivalent estimate if valid.
        payload.get("eco2") if "eco2" in payload else payload.get("eco2_ppm")  # Read the compact or long eCO2-equivalent field.
    )
    bvoc_ppm = _safe_float(  # Extract the BSEC breath-VOC-equivalent estimate if valid.
        payload.get("bvoc") if "bvoc" in payload else payload.get("bvoc_ppm")  # Read the compact or long bVOC-equivalent field.
    )

    # Reject impossible fields before they can be displayed or stored.
    def ranged(value, low, high):  # Define a helper that accepts only available values inside an inclusive range.
        return value if value is not None and low <= value <= high else None  # Return value if value is not None and low is at most value and value is at most high; otherwise None.

    humidity_pct = ranged(humidity_pct, 0, 100)  # Keep only physically valid relative humidity from 0 to 100%.
    pressure_hpa = pressure_hpa if pressure_hpa is not None and pressure_hpa > 0 else None  # Reject missing or nonpositive atmospheric pressure.
    gas_resistance_ohms = gas_resistance_ohms if gas_resistance_ohms is not None and gas_resistance_ohms > 0 else None  # Reject missing or nonpositive gas resistance.
    iaq = ranged(iaq, 0, 500)  # Require IAQ to lie within the documented 0–500 range.
    eco2_ppm = eco2_ppm if eco2_ppm is not None and eco2_ppm > 0 else None  # Reject missing or nonpositive CO2-equivalent estimates.
    bvoc_ppm = bvoc_ppm if bvoc_ppm is not None and bvoc_ppm >= 0 else None  # Reject missing or negative breath-VOC-equivalent estimates.

    core_metrics = (  # Define core metrics using the listed values.
        temperature_c,  # Temperature (°C).
        humidity_pct,  # Relative humidity (%).
        pressure_hpa,  # Atmospheric pressure (hPa).
        gas_resistance_ohms,  # Gas resistance (ohms).
        iaq,  # IAQ index.
    )
    if all(metric is None for metric in core_metrics):  # Reject packets without any usable core environmental reading.
        raise ValueError(  # Raise ValueError with the stated problem.
            "BLE payload decoded as JSON, but contained no valid environmental fields."  # Supply “BLE payload decoded as JSON, but contained…”.
        )

    return {  # Return the structured result with the following fields.
        "timestamp": datetime.now().isoformat(timespec="microseconds"),  # Record the local acquisition time at microsecond precision.
        "temperature_c": round(temperature_c, 2) if temperature_c is not None else None,  # Include temperature (°C) with the specified rounding and preserve missing values.
        "humidity_pct": round(humidity_pct, 2) if humidity_pct is not None else None,  # Include relative humidity (%) with the specified rounding and preserve missing values.
        "pressure_hpa": round(pressure_hpa, 2) if pressure_hpa is not None else None,  # Include atmospheric pressure (hPa) with the specified rounding and preserve missing values.
        "gas_resistance_ohms": (  # Include gas resistance (ohms) with the specified rounding and preserve missing values.
            round(gas_resistance_ohms, 1) if gas_resistance_ohms is not None else None  # Round gas resistance to one decimal, but preserve a missing measurement.
        ),
        "iaq": round(iaq, 1) if iaq is not None else None,  # Include IAQ index with the specified rounding and preserve missing values.
        "iaq_accuracy": iaq_accuracy,  # Include the current BSEC accuracy level in the result.
        "eco2_ppm": round(eco2_ppm, 1) if eco2_ppm is not None else None,  # Include estimated CO2 equivalent (ppm eq) with the specified rounding and preserve missing values.
        "bvoc_ppm": round(bvoc_ppm, 2) if bvoc_ppm is not None else None,  # Include estimated breath VOC equivalent (ppm eq) with the specified rounding and preserve missing values.
        "data_source": "Hardware",  # Label the measurement source as “Hardware”.
        "is_simulated": False,  # Mark whether the reading is synthetic.
        "notes": "Received from Arduino Nicla Sense ME via BLE.",  # Set explanatory notes to “Received from Arduino Nicla Sense ME via BLE.”.
    }


class BLEChunkReassembler:  # Reassembles framed <=20-byte BLE notification chunks into complete payloads.
    """Reassembles framed <=20-byte BLE notification chunks into complete payloads."""

    def __init__(self, packet_timeout_sec: float = 5.0) -> None:  # Initialize object state and configuration.
        self.packet_timeout_sec = max(0.5, packet_timeout_sec)  # Keep the packet timeout at least half a second.
        self._buffers: dict[str, dict[str, Any]] = {}  # Initialize incomplete packet buffers as a dictionary of.

    def reset(self) -> None:  # Clear all partially assembled packet buffers.
        """Clear all partially assembled packet buffers."""
        self._buffers.clear()  # Discard all incomplete packet buffers.

    def _prune_expired(self, now_mono: float) -> None:  # Define prune expired.
        expired = [  # Set expired to collect pid from call items that satisfy the filter.
            pid  # Pid.
            for pid, entry in self._buffers.items()  # Inspect each packet ID and its incomplete-packet entry.
            if (now_mono - entry["updated_at"]) > self.packet_timeout_sec  # Current monotonic time minus updated at exceeds incomplete-packet timeout in seconds.
        ]
        for pid in expired:  # Iterate over expired using pid.
            del self._buffers[pid]  # Remove self._buffers[pid].

    def feed(self, raw_data: bytes | bytearray | str) -> str | None:  # Feed one BLE notification frame.
        """Feed one BLE notification frame.

        Returns:
            Complete payload string when a full packet (chunked or single-frame JSON)
            is assembled; None while still waiting for remaining chunks.

        Raises:
            ValueError: If the frame is invalid UTF-8, malformed framing, or an
                incomplete/truncated unchunked message.
        """
        if isinstance(raw_data, (bytes, bytearray)):  # Check whether received BLE bytes or text is of type (bytes, bytearray).
            try:  # Attempt the operation and handle failures below.
                text = raw_data.decode("utf-8")  # Decode bytes to text “utf-8”; store as text.
            except UnicodeDecodeError as exc:  # Handle UnicodeDecodeError using the following failure path.
                raise ValueError(f"Invalid UTF-8 in BLE frame: {exc}") from exc  # Raise ValueError with details of the failure.
        elif isinstance(raw_data, str):  # Check whether received BLE bytes or text is of type str.
            text = raw_data  # Set text to received BLE bytes or text.
        else:  # Otherwise, use the alternative branch.
            raise ValueError("BLE frame must be bytes or str.")  # Raise ValueError with the stated problem.

        stripped = text.strip()  # Trim surrounding whitespace from text; store as stripped.
        if not stripped:  # Reject empty notifications.
            raise ValueError("Received empty BLE frame.")  # Raise ValueError with the stated problem.

        now_mono = time.monotonic()  # Read the monotonic clock for elapsed-time checks; store as current monotonic time.
        self._prune_expired(now_mono)  # Discard expired partial packets.

        match = _CHUNK_FRAME_RE.match(text)  # Recognize the packet ID, chunk index, total and body from the BLE frame.
        if match:  # Check whether match.
            pkt_id = match.group(1).upper()  # Normalize the two-digit hexadecimal packet ID.
            chunk_idx = int(match.group(2), 16)  # Convert the hexadecimal chunk index into an integer.
            total_chunks = int(match.group(3), 16)  # Convert the hexadecimal total-chunk count into an integer.
            chunk_payload = match.group(4)  # Extract the slice of JSON after the framing header.

            if not 1 <= len(chunk_payload.encode("utf-8")) <= 15:  # Check that the payload slice fits the 1–15 byte framing limit.
                raise ValueError("Chunk body must contain 1..15 bytes.")  # Raise ValueError with the stated problem.
            if total_chunks < 1 or chunk_idx >= total_chunks:  # Reject invalid totals and out-of-range chunk positions.
                raise ValueError(  # Raise ValueError with details of the failure.
                    f"Invalid chunk header indices ({chunk_idx}/{total_chunks}) in packet {pkt_id}."  # Format the displayed text using current values.
                )

            entry = self._buffers.get(pkt_id)  # Read packet identifier from incomplete packet buffers if present; store as partial packet entry.
            if entry is None or entry["total"] != total_chunks:  # Check whether partial packet entry is None or total differs from number of chunks in packet.
                # Starting a new packet; discard stale incomplete entries from older packets
                self._buffers.clear()  # Discard all incomplete packet buffers.
                entry = {  # Build partial packet entry from the specified fields.
                    "total": total_chunks,  # Set total to number of chunks in packet.
                    "chunks": {},  # Group the configuration for chunks.
                    "updated_at": now_mono,  # Set updated at to current monotonic time.
                }
                self._buffers[pkt_id] = entry  # Set self._buffers[pkt_id] to partial packet entry.

            if chunk_idx in entry["chunks"] and entry["chunks"][chunk_idx] != chunk_payload:  # Reject a duplicate chunk when its content conflicts with the earlier copy.
                del self._buffers[pkt_id]  # Remove self._buffers[pkt_id].
                raise ValueError("Conflicting duplicate BLE chunk.")  # Raise ValueError with the stated problem.
            entry["chunks"][chunk_idx] = chunk_payload  # Store this slice at its zero-based chunk position.
            entry["updated_at"] = now_mono  # Refresh the partial-packet activity time for expiry checks.

            if len(entry["chunks"]) == total_chunks:  # Assemble only after every expected slice has arrived.
                assembled = "".join(entry["chunks"][i] for i in range(total_chunks))  # Join all slices in index order to reconstruct the original JSON.
                del self._buffers[pkt_id]  # Remove self._buffers[pkt_id].
                return assembled  # Return complete reassembled payload.
            return None  # Return None to indicate no usable result.

        # Unchunked single notification: must be complete JSON object
        if stripped.startswith("{") and stripped.endswith("}"):  # Check whether check the starting characters of “{” and check the ending characters of “}”.
            return stripped  # Accept the complete single-frame JSON text.

        raise ValueError("Unframed or truncated BLE notification payload.")  # Raise ValueError with the stated problem.


async def scan_for_nicla_devices(  # Scan nearby BLE peripherals and return discovered device metadata.
    timeout: float = 5.0,  # Accept timeout as a parameter.
    name_filter: str | None = None,  # Accept name filter as a parameter.
) -> list[dict[str, Any]]:  # Complete the function signature and specify its return type.
    """Scan nearby BLE peripherals and return discovered device metadata."""
    if not BLEAK_AVAILABLE or BleakScanner is None:  # Require the BLE scanning library before starting discovery.
        raise RuntimeError(  # Raise RuntimeError with the stated problem.
            "The 'bleak' package is not installed. Run: pip install bleak"  # Supply “The 'bleak' package is not installed. Run:…”.
        )

    devices = await BleakScanner.discover(timeout=timeout)  # Set devices to await discover nearby BLE peripherals.
    results: list[dict[str, Any]] = []  # Initialize results as an empty list.
    for dev in devices:  # Iterate over devices using dev.
        dev_name = dev.name or "Unknown"  # Set discovered device name to name or “Unknown”.
        if name_filter and name_filter.lower() not in dev_name.lower():  # Check whether name filter and convert to lowercase name filter is not in convert to lowercase discovered device name.
            continue  # Skip this item and continue the loop.
        results.append({"name": dev_name, "address": dev.address})  # Add a dictionary of name, BLE peripheral address to results.
    return results  # Return results.


def scan_devices_sync(  # Synchronous wrapper around ``scan_for_nicla_devices`` for Streamlit UI calls.
    timeout: float = 5.0,  # Accept timeout as a parameter.
    name_filter: str | None = None,  # Accept name filter as a parameter.
) -> list[dict[str, Any]]:  # Complete the function signature and specify its return type.
    """Synchronous wrapper around ``scan_for_nicla_devices`` for Streamlit UI calls."""
    return asyncio.run(scan_for_nicla_devices(timeout=timeout, name_filter=name_filter))  # Return the result: run the asynchronous coroutine to completion.


class NiclaBLEReceiver:  # Thread-safe BLE receiver managing connection, chunk reassembly, and retries.
    """Thread-safe BLE receiver managing connection, chunk reassembly, and retries."""

    def __init__(  # Initialize object state and configuration.
        self,  # Accept the current object as a parameter.
        device_address: str | None = None,  # Accept explicit BLE device address as a parameter.
        device_name: str = DEFAULT_DEVICE_NAME,  # Accept BLE advertised device name as a parameter.
        service_uuid: str = BLE_SERVICE_UUID,  # Accept BLE service UUID as a parameter.
        characteristic_uuid: str = BLE_ENV_CHAR_UUID,  # Accept BLE characteristic UUID as a parameter.
        max_reconnect_attempts: int = 3,  # Accept maximum reconnect attempts as a parameter.
        reconnect_delay_sec: float = 3.0,  # Accept retry delay in seconds as a parameter.
        on_reading: Callable[[dict[str, Any]], Any] | None = None,  # Accept callback for each accepted reading as a parameter.
    ) -> None:  # Complete the function signature and specify its return type.
        self.device_address = (device_address or "").strip() or None  # Set explicit BLE device address to trim surrounding whitespace from device_address or '' or None.
        self.device_name = device_name  # Set BLE advertised device name to BLE advertised device name.
        self.service_uuid = service_uuid.strip()  # Trim surrounding whitespace from BLE service UUID; store as BLE service UUID.
        self.characteristic_uuid = characteristic_uuid.strip()  # Trim surrounding whitespace from BLE characteristic UUID; store as BLE characteristic UUID.
        self.max_reconnect_attempts = max(1, max_reconnect_attempts)  # Require at least one connection attempt.
        self.reconnect_delay_sec = max(0.5, reconnect_delay_sec)  # Use a delay of at least half a second between retries.

        self.on_reading = on_reading  # Set callback for each accepted reading to callback for each accepted reading.
        self._lock = threading.RLock()  # Create a reentrant lock for shared state; store as shared-state lock.
        self._stop_event = threading.Event()  # Create a thread-safe stop signal; store as stop signal.
        self._thread: threading.Thread | None = None  # Clear or initialize BLE worker thread as unavailable (None).
        self._reassembler = BLEChunkReassembler()  # Create a BLE frame assembler; store as BLE frame reassembler.

        self._connected: bool = False  # Set BLE connection flag to False.
        self._connection_state: str = "disconnected"  # disconnected | connecting | connected
        self._status_message: str = "Disconnected"  # Set receiver status message to “Disconnected”.
        self._last_error: str | None = None  # Clear or initialize latest receiver error as unavailable (None).
        self._latest_reading: dict[str, Any] | None = None  # Clear or initialize most recent valid BLE reading as unavailable (None).
        self._last_packet_monotonic: float | None = None  # Clear or initialize monotonic arrival time of last valid packet as unavailable (None).
        self._last_packet_time: str | None = None  # Clear or initialize last valid packet timestamp as unavailable (None).
        self._negotiated_mtu: int | None = None  # Clear or initialize reported BLE MTU as unavailable (None).
        self._packets_received: int = 0  # Set valid packet count to 0.
        self._invalid_packets: int = 0  # Set invalid packet count to 0.

    def is_configured(self) -> bool:  # Check whether valid non-placeholder BLE UUIDs are configured.
        """Check whether valid non-placeholder BLE UUIDs are configured."""
        return is_ble_configured(self.service_uuid, self.characteristic_uuid)  # Return the result: check that service and characteristic UUIDs are valid and distinct.

    def get_status(self) -> dict[str, Any]:  # Return a thread-safe snapshot of BLE receiver state.
        """Return a thread-safe snapshot of BLE receiver state."""
        with self._lock:  # Hold the lock while accessing shared receiver state.
            thread_alive = self._thread is not None and self._thread.is_alive()  # Determine whether the receiver worker is actually running.
            return {  # Return the structured result with the following fields.
                "bleak_available": BLEAK_AVAILABLE,  # Set bleak available to Bleak availability flag.
                "configured": self.is_configured(),  # Provide UUID configuration flag using validate BLE configuration.
                "connected": self._connected,  # Set connection flag to BLE connection flag.
                "connection_state": self._connection_state,  # Set connection phase to BLE connection phase.
                "running": thread_alive,  # Set worker running flag to worker-thread activity flag.
                "status_message": self._status_message,  # Set status text to receiver status message.
                "last_error": self._last_error,  # Set most recent error to latest receiver error.
                "packets_received": self._packets_received,  # Set accepted packet count to valid packet count.
                "invalid_packets": self._invalid_packets,  # Include the current invalid packet count in the result.
                "last_packet_monotonic": self._last_packet_monotonic,  # Set monotonic last-packet time to monotonic arrival time of last valid packet.
                "last_packet_time": self._last_packet_time,  # Set last-packet timestamp to last valid packet timestamp.
                "negotiated_mtu": self._negotiated_mtu,  # Include the current reported BLE MTU in the result.
                "device_address": self.device_address,  # Include the current explicit BLE device address in the result.
                "device_name": self.device_name,  # Include the current BLE advertised device name in the result.
            }

    def get_snapshot(self) -> tuple[dict[str, Any], dict[str, Any] | None]:  # Read freshness and latest packet atomically.
        """Read freshness and latest packet atomically."""
        with self._lock:  # Hold the lock while accessing shared receiver state.
            return self.get_status(), self.get_latest_reading()  # Return tuple of read a thread-safe receiver status snapshot, copy the latest valid reading.

    def get_latest_reading(self) -> dict[str, Any] | None:  # Return a copy of the most recent valid BLE reading, or None.
        """Return a copy of the most recent valid BLE reading, or None."""
        with self._lock:  # Hold the lock while accessing shared receiver state.
            return dict(self._latest_reading) if self._latest_reading else None  # Return copy/construct a dictionary from most recent valid BLE reading if most recent valid BLE reading; otherwise None.

    def _set_state(  # Update thread-safe receiver state.
        self,  # Accept the current object as a parameter.
        *,
        connected: bool | None = None,  # Accept connection flag as a parameter.
        connection_state: str | None = None,  # Accept connection phase as a parameter.
        status_message: str | None = None,  # Accept status text as a parameter.
        last_error: Any = _UNSET,  # Accept most recent error as a parameter.
        negotiated_mtu: Any = _UNSET,  # Accept reported BLE MTU as a parameter.
    ) -> None:  # Complete the function signature and specify its return type.
        """Update thread-safe receiver state.

        Pass ``last_error=None`` to clear a previous error, a string to set a
        new error, or omit ``last_error`` (``_UNSET``) to leave it unchanged.
        """
        with self._lock:  # Hold the lock while accessing shared receiver state.
            if connected is not None:  # Check whether connection flag is not None.
                self._connected = connected  # Set BLE connection flag to connection flag.
            if connection_state is not None:  # Check whether connection phase is not None.
                self._connection_state = connection_state  # Set BLE connection phase to connection phase.
            if status_message is not None:  # Check whether status text is not None.
                self._status_message = status_message  # Set receiver status message to status text.
            if last_error is not _UNSET:  # Check whether most recent error is not unchanged-state sentinel.
                self._last_error = last_error  # Set latest receiver error to most recent error.
            if negotiated_mtu is not _UNSET:  # Check whether reported BLE MTU is not unchanged-state sentinel.
                self._negotiated_mtu = negotiated_mtu  # Set reported BLE MTU to reported BLE MTU.

    def _handle_notification(self, _sender: Any, data: bytearray) -> None:  # Bleak notification callback: reassemble chunks, parse JSON, store reading.
        """Bleak notification callback: reassemble chunks, parse JSON, store reading."""
        try:  # Attempt the operation and handle failures below.
            assembled = self._reassembler.feed(data)  # Feed a frame to the reassembler data; store as complete reassembled payload.
            if assembled is None:  # Wait for more BLE chunks; there is no complete reading yet.
                return  # Exit the function early without producing a value.
            reading = parse_ble_payload(assembled)  # Parse and validate the BLE JSON reading; store as sensor reading.
            now_mono = time.monotonic()  # Read the monotonic clock for elapsed-time checks; store as current monotonic time.
            with self._lock:  # Hold the lock while accessing shared receiver state.
                self._latest_reading = reading  # Set most recent valid BLE reading to sensor reading.
                self._last_packet_monotonic = now_mono  # Record monotonic arrival time for freshness checks.
                self._last_packet_time = reading["timestamp"]  # Save the human-readable timestamp of the accepted reading.
                self._packets_received += 1  # Increase or extend valid packet count by 1.
                self._last_error = None  # Clear or initialize latest receiver error as unavailable (None).
            if self.on_reading is not None:  # Run the optional callback whenever a valid reading arrives.
                try:  # Attempt the operation and handle failures below.
                    self.on_reading(reading)  # Persist or otherwise handle each accepted packet independently of UI refresh.
                except Exception as exc:  # Handle Exception using the following failure path.
                    self._set_state(last_error=f"Database write failed: {exc}")  # Update receiver state under the lock.
        except ValueError as exc:  # Handle ValueError using the following failure path.
            with self._lock:  # Hold the lock while accessing shared receiver state.
                self._invalid_packets += 1  # Increase or extend invalid packet count by 1.
                self._last_error = f"Ignored invalid BLE message: {exc}"  # Format latest receiver error using the interpolated values.

    async def _resolve_target_address(self) -> str:  # Return explicit BLE address or scan by device_name.
        """Return explicit BLE address or scan by device_name."""
        if self.device_address:  # Check whether explicit BLE device address.
            return self.device_address  # Return explicit BLE device address.

        if BleakScanner is None:  # Check whether BleakScanner is None.
            raise RuntimeError("BleakScanner is unavailable.")  # Raise RuntimeError with the stated problem.

        self._set_state(  # Update receiver state under the lock.
            connection_state="connecting",  # Set connection phase to “connecting”.
            status_message=f"Scanning for '{self.device_name}'...",  # Set status text to format text with the current values.
        )
        device = await BleakScanner.find_device_by_name(self.device_name, timeout=6.0)  # Set device to await look for a BLE peripheral by advertised name.
        if device is None:  # Check whether device is None.
            raise ConnectionError(  # Raise ConnectionError with details of the failure.
                f"Could not find BLE device named '{self.device_name}'. "  # Format the displayed text using current values.
                "Verify the Nicla Sense ME is powered and advertising."  # Complete the preceding message text.
            )
        return device.address  # Return BLE peripheral address.

    async def _listen_loop(self) -> None:  # Connect to the Nicla Sense ME and subscribe to notifications with retries.
        """Connect to the Nicla Sense ME and subscribe to notifications with retries."""
        if not BLEAK_AVAILABLE or BleakClient is None:  # Require the BLE client before attempting a connection.
            self._set_state(  # Update receiver state under the lock.
                connected=False,  # Set connection flag to False.
                connection_state="disconnected",  # Set connection phase to “disconnected”.
                status_message="Bleak Unavailable",  # Set status text to “Bleak Unavailable”.
                last_error="Install 'bleak' to enable BLE hardware communication.",  # Set most recent error to “Install 'bleak' to enable BLE hardware…”.
            )
            return  # Exit the function early without producing a value.

        if not self.is_configured():  # Reject invalid or placeholder BLE configuration before connecting.
            self._set_state(  # Update receiver state under the lock.
                connected=False,  # Set connection flag to False.
                connection_state="disconnected",  # Set connection phase to “disconnected”.
                status_message="BLE UUIDs Not Configured",  # Set status text to “BLE UUIDs Not Configured”.
                last_error=(  # Set most recent error to “Placeholder or invalid BLE UUIDs in…”.
                    "Placeholder or invalid BLE UUIDs in bluetooth_receiver.py. "  # Supply “Placeholder or invalid BLE UUIDs in…”.
                    "Configure matching 128-bit UUIDs in both Python and nicla_sensor.ino."  # Complete the preceding message text.
                ),
            )
            return  # Exit the function early without producing a value.

        attempts = 0  # Reset the consecutive connection-attempt counter.
        while not self._stop_event.is_set() and attempts < self.max_reconnect_attempts:  # Repeat while not check whether the stop signal is set and attempts is below maximum reconnect attempts.
            attempts += 1  # Increase or extend attempts by 1.
            try:  # Attempt the operation and handle failures below.
                address = await self._resolve_target_address()  # Set BLE peripheral address to await resolve explicit address or scan by name.
                self._set_state(  # Update receiver state under the lock.
                    connected=False,  # Set connection flag to False.
                    connection_state="connecting",  # Set connection phase to “connecting”.
                    status_message=f"Connecting to {address} (attempt {attempts})...",  # Set status text to format text with the current values.
                    last_error=None,  # Set most recent error to None.
                )

                async with BleakClient(address, timeout=10.0) as client:  # Open an asynchronous BLE connection for this block as client.
                    if not client.is_connected:  # Verify that the central connected successfully.
                        raise ConnectionError(f"Failed to connect to {address}.")  # Raise ConnectionError with details of the failure.

                    if client.services.get_service(self.service_uuid) is None:  # Check whether look up the requested BLE service is None.
                        raise ConnectionError("Configured BLE service not present on device.")  # Raise ConnectionError with the stated problem.
                    if client.services.get_characteristic(self.characteristic_uuid) is None:  # Check whether look up the requested BLE characteristic is None.
                        raise ConnectionError("Configured BLE characteristic not present on device.")  # Raise ConnectionError with the stated problem.
                    self._reassembler.reset()  # Discard incomplete packets from an earlier BLE connection.
                    with self._lock:  # Hold the lock while accessing shared receiver state.
                        self._latest_reading = None  # Clear or initialize most recent valid BLE reading as unavailable (None).
                        self._last_packet_monotonic = None  # Clear or initialize monotonic arrival time of last valid packet as unavailable (None).
                        self._last_packet_time = None  # Clear or initialize last valid packet timestamp as unavailable (None).
                    mtu = getattr(client, "mtu_size", None)  # Read an attribute with a fallback from client; store as reported ATT MTU.
                    # Subscribe before reporting the connection ready.
                    await client.start_notify(self.characteristic_uuid, self._handle_notification)  # Register the packet callback for characteristic notifications.
                    self._set_state(  # Update receiver state under the lock.
                        connected=True,  # Set connection flag to True.
                        connection_state="connected",  # Set connection phase to “connected”.
                        status_message=f"Connected to {address}",  # Set status text to format text with the current values.
                        last_error=None,  # Set most recent error to None.
                        negotiated_mtu=mtu,  # Set reported BLE MTU to reported ATT MTU.
                    )


                    try:  # Attempt the operation and handle failures below.
                        while not self._stop_event.is_set() and client.is_connected:  # Repeat while not check whether the stop signal is set and connection flag.
                            if self.get_status()["last_packet_monotonic"] is not None:  # Reset retry attempts after a valid data packet has been received.
                                attempts = 0  # Reset the consecutive connection-attempt counter.
                            await asyncio.sleep(0.25)  # Await pause the coroutine without blocking the event loop.
                    finally:  # Always perform this cleanup, even after an error.
                        try:  # Attempt the operation and handle failures below.
                            if client.is_connected:  # Check whether connection flag.
                                await client.stop_notify(self.characteristic_uuid)  # Await unsubscribe from BLE notifications.
                        except Exception:  # Handle Exception using the following failure path.
                            pass  # Intentionally do nothing in this branch.

                if not self._stop_event.is_set():  # Retry only if the user has not requested shutdown.
                    self._set_state(  # Update receiver state under the lock.
                        connected=False,  # Set connection flag to False.
                        connection_state="connecting",  # Set connection phase to “connecting”.
                        status_message="Connection lost. Retrying...",  # Set status text to “Connection lost. Retrying...”.
                        last_error="BLE peripheral disconnected unexpectedly.",  # Set most recent error to “BLE peripheral disconnected unexpectedly.”.
                        negotiated_mtu=None,  # Set reported BLE MTU to None.
                    )
                    if attempts < self.max_reconnect_attempts:  # Check whether attempts is below maximum reconnect attempts.
                        await asyncio.sleep(self.reconnect_delay_sec)  # Await pause the coroutine without blocking the event loop.

            except Exception as exc:  # Handle Exception using the following failure path.
                self._set_state(  # Update receiver state under the lock.
                    connected=False,  # Set connection flag to False.
                    connection_state="connecting"  # Set connection phase to “connecting” if attempts is below maximum reconnect attempts and not check whether the stop signal is set; otherwise “disconnected”.
                    if attempts < self.max_reconnect_attempts and not self._stop_event.is_set()  # Check whether the stop signal is set.
                    else "disconnected",  # Supply “disconnected”.
                    status_message="Connection Failed",  # Set status text to “Connection Failed”.
                    last_error=str(exc),  # Set most recent error to convert to text from exc.
                    negotiated_mtu=None,  # Set reported BLE MTU to None.
                )
                if attempts < self.max_reconnect_attempts and not self._stop_event.is_set():  # Check whether attempts is below maximum reconnect attempts and not check whether the stop signal is set.
                    await asyncio.sleep(self.reconnect_delay_sec)  # Await pause the coroutine without blocking the event loop.

        if self._stop_event.is_set():  # Check whether check whether the stop signal is set.
            self._set_state(  # Update receiver state under the lock.
                connected=False,  # Set connection flag to False.
                connection_state="disconnected",  # Set connection phase to “disconnected”.
                status_message="Disconnected",  # Set status text to “Disconnected”.
                negotiated_mtu=None,  # Set reported BLE MTU to None.
            )
        else:  # Otherwise, use the alternative branch.
            self._set_state(  # Update receiver state under the lock.
                connected=False,  # Set connection flag to False.
                connection_state="disconnected",  # Set connection phase to “disconnected”.
                status_message="Disconnected (Max retries reached)",  # Set status text to “Disconnected (Max retries reached)”.
                negotiated_mtu=None,  # Set reported BLE MTU to None.
            )

    def start(self) -> None:  # Start the background BLE receiver thread without creating duplicates.
        """Start the background BLE receiver thread without creating duplicates."""
        with self._lock:  # Hold the lock while accessing shared receiver state.
            if self._thread is not None and self._thread.is_alive():  # Avoid starting a second BLE worker when one is already alive.
                return  # Exit the function early without producing a value.

            self._stop_event.clear()  # Clear.
            self._latest_reading = None  # Clear or initialize most recent valid BLE reading as unavailable (None).
            self._last_packet_monotonic = None  # Clear or initialize monotonic arrival time of last valid packet as unavailable (None).
            self._last_packet_time = None  # Clear or initialize last valid packet timestamp as unavailable (None).
            self._connection_state = "connecting"  # Set BLE connection phase to “connecting”.
            self._status_message = "Starting BLE receiver..."  # Set receiver status message to “Starting BLE receiver...”.
            self._last_error = None  # Clear or initialize latest receiver error as unavailable (None).
            thread = threading.Thread(  # Create the background BLE worker; store as thread.
                target=lambda: asyncio.run(self._listen_loop()),  # Set worker target function to define a callback that will run the asynchronous coroutine to completion.
                name="NiclaBLEReceiverThread",  # Set display or thread name to “NiclaBLEReceiverThread”.
                daemon=True,  # Set allow the worker to exit with the process to True.
            )
            self._thread = thread  # Set BLE worker thread to thread.
            thread.start()  # Start the worker.

    def stop(self, timeout: float = 5.0) -> bool:  # Signal stop, wait for the BLE thread to exit cleanly, and return True if stopped.
        """Signal stop, wait for the BLE thread to exit cleanly, and return True if stopped."""
        with self._lock:  # Hold the lock while accessing shared receiver state.
            thread = self._thread  # Set thread to BLE worker thread.
            self._stop_event.set()  # Set the signal.

        if thread is not None and thread.is_alive():  # Wait for the receiver worker only if it is still running.
            thread.join(timeout=timeout)  # Wait up to the requested timeout for the BLE worker to finish.

        with self._lock:  # Hold the lock while accessing shared receiver state.
            if thread is not None and thread.is_alive():  # Check whether the worker failed to finish within the timeout.
                self._connected = False  # Set BLE connection flag to False.
                self._connection_state = "disconnected"  # Set BLE connection phase to “disconnected”.
                self._status_message = "Stopping (shutdown timeout reached)"  # Set receiver status message to “Stopping (shutdown timeout reached)”.
                return False  # Return False.
            self._thread = None  # Clear or initialize BLE worker thread as unavailable (None).
            self._connected = False  # Set BLE connection flag to False.
            self._connection_state = "disconnected"  # Set BLE connection phase to “disconnected”.
            self._status_message = "Disconnected"  # Set receiver status message to “Disconnected”.
            self._negotiated_mtu = None  # Clear or initialize reported BLE MTU as unavailable (None).
            return True  # Return True.


if __name__ == "__main__":  # Run this block only when the file is executed directly.
    # Offline verification of UUID validation, chunk reassembly, and error handling
    assert is_valid_uuid(BLE_SERVICE_UUID) is True  # Verify check for a valid nonzero UUID string is True.
    assert is_valid_uuid(BLE_ENV_CHAR_UUID) is True  # Verify check for a valid nonzero UUID string is True.
    assert is_ble_configured(BLE_SERVICE_UUID, BLE_ENV_CHAR_UUID) is True  # Verify check that service and characteristic UUIDs are valid and distinct is True.
    assert is_valid_uuid("REPLACE_WITH_YOUR_GENERATED_128BIT_SERVICE_UUID") is False  # Verify check for a valid nonzero UUID string is False.
    assert is_valid_uuid("00000000-0000-0000-0000-000000000000") is False  # Verify check for a valid nonzero UUID string is False.
    assert is_valid_uuid("not-a-uuid") is False  # Verify check for a valid nonzero UUID string is False.

    reassembler = BLEChunkReassembler()  # Create a BLE frame assembler; store as reassembler.
    full_payload = '{"t":24.1,"h":49.5,"p":1011.2,"g":154000,"iaq":58,"acc":2,"eco2":610,"bvoc":0.74}'  # Set full payload to “{"t":24.1,"h":49.5,"p":1011.2,"g":154000,"ia…”.
    chunk_size = 15  # Set chunk size to 15.
    slices = [full_payload[i : i + chunk_size] for i in range(0, len(full_payload), chunk_size)]  # Set slices to collect full_payload[i:i + chunk_size] from iterate through the integer range.
    assembled = None  # Clear or initialize complete reassembled payload as unavailable (None).
    for idx, part in enumerate(slices):  # Iterate over pair items with an index using idx, part.
        frame = f"0A{idx:X}{len(slices):X}:{part}".encode("utf-8")  # Encode as bytes “utf-8”; store as frame.
        assert len(frame) <= 20  # Verify count items in frame is at most 20.
        assembled = reassembler.feed(frame)  # Feed a frame to the reassembler frame; store as complete reassembled payload.
    assert assembled == full_payload  # Verify complete reassembled payload equals full payload.
    parsed = parse_ble_payload(assembled)  # Parse and validate the BLE JSON reading; store as parsed.
    assert parsed["iaq"] == 58.0 and parsed["iaq_accuracy"] == 2  # Verify IAQ index equals 58.0 and BSEC accuracy level equals 2.
    print("bluetooth_receiver.py offline self-tests passed.")  # Print to the console “bluetooth_receiver.py offline self-tests…”.
