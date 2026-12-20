"""Comprehensive automated test suite for Project V2.

Covers:
    - Simulator microsecond timestamps, bounds, and metadata
    - Strict IAQ (0..500) and integer accuracy (0..3) validation
    - Recommendations and alert levels
    - SQLite insertion, NULL handling, duplicate prevention, and migration
    - BLE UUID validation, error state handling, chunk reassembly, and malformed packets
    - Dashboard stale-data detection, mode-switching isolation, and CSV export
"""

from __future__ import annotations  # Import helpers to enable deferred evaluation of type annotations.

import os  # Import the module to read environment settings or isolate test configuration.
from pathlib import Path  # Import helpers to work with portable filesystem paths.
import re  # Import the module to match framed BLE headers.
import sqlite3  # Import the module to access the local SQLite database.
import sys  # Import the module to access the Python executable and import path.
import tempfile  # Import the module to isolate test data in temporary directories.
import unittest  # Import the module to run automated regression assertions.

import pandas as pd  # Import the module to work with tabular data and CSV.

PROJECT_ROOT = Path(__file__).resolve().parent.parent  # Set project root to parent.
if str(PROJECT_ROOT) not in sys.path:  # Check whether convert to text from project root is not in path.
    sys.path.insert(0, str(PROJECT_ROOT))  # Add the project directory to the import path for standalone test execution.

from bluetooth_receiver import (  # Import helpers to configure and receive BLE data.
    BLEChunkReassembler,  # Import BLEChunkReassembler for use in this module.
    BLE_ENV_CHAR_UUID,  # Import shared BLE data characteristic UUID for use in this module.
    BLE_SERVICE_UUID,  # Import shared BLE service UUID for use in this module.
    NiclaBLEReceiver,  # Import NiclaBLEReceiver for use in this module.
    is_ble_configured,  # Import is ble configured for use in this module.
    is_valid_uuid,  # Import is valid uuid for use in this module.
    parse_ble_payload,  # Import parse ble payload for use in this module.
)
from classification import classify_air_quality, validate_iaq_accuracy  # Import helpers to classify IAQ and validate accuracy.
from dashboard import (  # Import helpers to test dashboard functions.
    build_history_csv_bytes,  # Import build history csv bytes for use in this module.
    build_line_chart,  # Import build line chart for use in this module.
    evaluate_hardware_freshness,  # Import evaluate hardware freshness for use in this module.
    resolve_mode_transition,  # Import resolve mode transition for use in this module.
)
from database import (  # Import helpers to persist and retrieve source-labelled readings.
    get_historical_readings,  # Import get historical readings for use in this module.
    get_recent_readings,  # Import get recent readings for use in this module.
    init_db,  # Import init db for use in this module.
    insert_reading,  # Import insert reading for use in this module.
)
from recommendations import generate_recommendations  # Import helpers to generate environmental alerts and guidance.
from simulator import SensorSimulator, SimulatorBounds  # Import helpers to generate synthetic environmental data.


class TestSimulator(unittest.TestCase):  # Define TestSimulator.
    def test_rapid_readings_have_unique_microsecond_timestamps_and_bounds(self) -> None:  # Test rapid readings have unique microsecond timestamps and bounds.
        bounds = SimulatorBounds(temp_min_c=18.0, temp_max_c=30.0)  # Create the configured numeric simulation bounds; store as simulation bounds.
        sim = SensorSimulator(seed=123, simulate_warmup=True, bounds=bounds)  # Create a stateful synthetic sensor simulator; store as sim.
        readings = [sim.next_reading() for _ in range(12)]  # Set readings to collect advance the simulator and generate a reading from iterate through the integer range.
        timestamps = [r["timestamp"] for r in readings]  # Set timestamps to collect acquisition timestamp from readings.

        self.assertEqual(len(set(timestamps)), 12)  # Verify count items in construct a set of unique values from timestamps equals 12.
        for idx, r in enumerate(readings):  # Iterate over pair items with an index using idx, reading.
            self.assertEqual(r["data_source"], "Simulation")  # Verify reading source equals “Simulation”.
            self.assertIs(r["is_simulated"], True)  # Verify simulation flag is exactly True.
            self.assertGreaterEqual(r["temperature_c"], 18.0)  # Verify temperature (°C) is at least 18.0.
            self.assertLessEqual(r["temperature_c"], 30.0)  # Verify temperature (°C) is at most 30.0.
            self.assertIn(".", r["timestamp"])  # Sub-second precision present
            if idx < 2:  # Check whether idx is below 2.
                self.assertEqual(r["iaq_accuracy"], 0)  # Verify BSEC accuracy level equals 0.


class TestClassification(unittest.TestCase):  # Define TestClassification.
    def test_valid_iaq_categories(self) -> None:  # Test valid iaq categories.
        self.assertEqual(classify_air_quality({"iaq": 0, "iaq_accuracy": 3})["classification"], "Good")  # Verify project air-quality category equals “Good”.
        self.assertEqual(classify_air_quality({"iaq": 50, "iaq_accuracy": 3})["classification"], "Good")  # Verify project air-quality category equals “Good”.
        self.assertEqual(classify_air_quality({"iaq": 50.1, "iaq_accuracy": 2})["classification"], "Moderate")  # Verify project air-quality category equals “Moderate”.
        self.assertEqual(classify_air_quality({"iaq": 100, "iaq_accuracy": 2})["classification"], "Moderate")  # Verify project air-quality category equals “Moderate”.
        self.assertEqual(classify_air_quality({"iaq": 101, "iaq_accuracy": 3})["classification"], "Poor")  # Verify project air-quality category equals “Poor”.
        self.assertEqual(classify_air_quality({"iaq": 200, "iaq_accuracy": 3})["classification"], "Poor")  # Verify project air-quality category equals “Poor”.
        self.assertEqual(classify_air_quality({"iaq": 201, "iaq_accuracy": 3})["classification"], "Very Poor")  # Verify project air-quality category equals “Very Poor”.
        self.assertEqual(classify_air_quality({"iaq": 500, "iaq_accuracy": 3})["classification"], "Very Poor")  # Verify project air-quality category equals “Very Poor”.

    def test_invalid_iaq_rejected(self) -> None:  # Test invalid iaq rejected.
        for bad_iaq in (None, -0.1, 500.1, float("nan"), float("inf"), "50", True):  # Iterate over tuple of None, negative 0.1, 500.1, convert to a decimal number from “nan” and more using bad iaq.
            res = classify_air_quality({"iaq": bad_iaq, "iaq_accuracy": 3})  # Validate IAQ and determine category/confidence for; store as result.
            self.assertEqual(res["classification"], "Unavailable")  # Verify project air-quality category equals “Unavailable”.
            self.assertIsNone(res["iaq_value"])  # Verify validated IAQ value is None.
            self.assertFalse(res["is_confident"])  # Verify is confident is false.

    def test_strict_accuracy_validation(self) -> None:  # Test strict accuracy validation.
        for acc in (0, 1):  # Iterate over tuple of 0, 1 using acc.
            res = classify_air_quality({"iaq": 35.0, "iaq_accuracy": acc})  # Validate IAQ and determine category/confidence for; store as result.
            self.assertEqual(res["iaq_accuracy"], acc)  # Verify BSEC accuracy level equals acc.
            self.assertFalse(res["is_confident"])  # Verify is confident is false.

        for acc in (2, 3):  # Iterate over tuple of 2, 3 using acc.
            res = classify_air_quality({"iaq": 35.0, "iaq_accuracy": acc})  # Validate IAQ and determine category/confidence for; store as result.
            self.assertEqual(res["iaq_accuracy"], acc)  # Verify BSEC accuracy level equals acc.
            self.assertTrue(res["is_confident"])  # Verify is confident is true.

        for bad_acc in (3.8, -0.5, 2.0, "3", "invalid", True, False, -1, 4):  # Iterate over tuple of 3.8, negative 0.5, 2.0, “3” and more using bad acc.
            val, label, confident, err = validate_iaq_accuracy(bad_acc)  # Validate the integer accuracy metadata for bad acc; store as val, label, confident, err.
            self.assertIsNone(val)  # Verify val is None.
            self.assertEqual(label, "Invalid Accuracy")  # Verify label equals “Invalid Accuracy”.
            self.assertFalse(confident)  # Verify confident is false.
            self.assertIsNotNone(err)  # Verify err is available.


class TestRecommendations(unittest.TestCase):  # Define TestRecommendations.
    def test_recommendations_and_alerts(self) -> None:  # Test recommendations and alerts.
        res = generate_recommendations(  # Calculate alerts and comfort advice from; store as result.
            {  # A dictionary of temperature (°C), relative humidity (%), IAQ index, BSEC accuracy level.
                "temperature_c": 29.0,  # Set temperature (°C) to 29.0.
                "humidity_pct": 70.0,  # Set relative humidity (%) to 70.0.
                "iaq": 230.0,  # Set IAQ index to 230.0.
                "iaq_accuracy": 3,  # Set BSEC accuracy level to 3.
            }
        )
        self.assertEqual(res["alert_level"], "critical")  # Verify alert severity equals “critical”.
        self.assertGreaterEqual(len(res["recommendations"]), 3)  # Verify count items in list of recommendations is at least 3.
        self.assertIn("not a medical device", res["disclaimer"].lower())  # Verify “not a medical device” is in convert to lowercase non-medical disclaimer.

        warmup_res = generate_recommendations(  # Calculate alerts and comfort advice from; store as warmup res.
            {"temperature_c": 22.0, "humidity_pct": 45.0, "iaq": 30.0, "iaq_accuracy": 0}  # Set temperature (°C) to 22.0.
        )
        self.assertEqual(warmup_res["alert_level"], "info")  # Verify alert severity equals “info”.


class TestDatabase(unittest.TestCase):  # Define TestDatabase.
    def test_insert_subsecond_duplicates_nulls_and_migration(self) -> None:  # Test insert subsecond duplicates nulls and migration.
        fd, db_path = tempfile.mkstemp(suffix=".db")  # Create a temporary SQLite test file and capture its descriptor and path.
        os.close(fd)  # Close the raw file descriptor; SQLite will open the path separately.
        try:  # Attempt the operation and handle failures below.
            # Simulate an older V1 schema without 'notes' column + 1 existing row
            conn = sqlite3.connect(db_path)  # Open the SQLite database at database file path; store as SQLite connection.
            conn.execute(  # Execute the SQL command shown below on this connection.
                """
                CREATE TABLE sensor_readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    temperature_c REAL,
                    humidity_pct REAL,
                    pressure_hpa REAL,
                    gas_resistance_ohms REAL,
                    iaq REAL,
                    iaq_accuracy INTEGER,
                    eco2_ppm REAL,
                    bvoc_ppm REAL,
                    classification TEXT NOT NULL,
                    data_source TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    UNIQUE (timestamp, data_source)
                )
                """
            )
            conn.execute(  # Execute the SQL command shown below on this connection.
                """
                INSERT INTO sensor_readings (timestamp, temperature_c, classification, data_source)
                VALUES ('2026-12-15T19:00:00', 22.5, 'Good', 'Simulation')
                """
            )
            conn.commit()  # Commit the manually prepared legacy database schema.
            conn.close()  # Close the legacy-schema setup connection.

            init_db(db_path)  # Initialize and migrate the SQLite database.

            sim = SensorSimulator(seed=7)  # Create a stateful synthetic sensor simulator; store as sim.
            r1 = sim.next_reading()  # Advance the simulator and generate a reading; store as r1.
            r2 = sim.next_reading()  # Advance the simulator and generate a reading; store as r2.
            # Two rapid readings in the same second must BOTH insert
            self.assertTrue(insert_reading(r1, db_path=db_path))  # Verify store the reading, ignoring duplicate source/timestamp pairs is true.
            self.assertTrue(insert_reading(r2, db_path=db_path))  # Verify store the reading, ignoring duplicate source/timestamp pairs is true.
            # Exact duplicate must be skipped
            self.assertFalse(insert_reading(r1, db_path=db_path))  # Verify store the reading, ignoring duplicate source/timestamp pairs is false.

            # Hardware reading with missing BSEC values stores NULL safely
            hw_missing = {  # Build hw missing from the specified fields.
                "timestamp": r1["timestamp"],  # Include the current acquisition timestamp in the result.
                "temperature_c": 24.0,  # Set temperature (°C) to 24.0.
                "humidity_pct": 50.0,  # Set relative humidity (%) to 50.0.
                "pressure_hpa": 1012.0,  # Set atmospheric pressure (hPa) to 1012.0.
                "gas_resistance_ohms": 140000.0,  # Set gas resistance (ohms) to 140000.0.
                "iaq": None,  # Set IAQ index to None.
                "iaq_accuracy": None,  # Set BSEC accuracy level to None.
                "eco2_ppm": None,  # Set estimated CO2 equivalent (ppm eq) to None.
                "bvoc_ppm": None,  # Set estimated breath VOC equivalent (ppm eq) to None.
                "data_source": "Hardware",  # Label the measurement source as “Hardware”.
                "is_simulated": False,  # Mark whether the reading is synthetic.
                "notes": "Raw only",  # Set explanatory notes to “Raw only”.
            }
            self.assertTrue(insert_reading(hw_missing, db_path=db_path))  # Verify store the reading, ignoring duplicate source/timestamp pairs is true.

            sim_rows = get_recent_readings(limit=10, data_source="Simulation", db_path=db_path)  # Fetch recent rows in chronological order; store as sim rows.
            hw_rows = get_recent_readings(limit=10, data_source="Hardware", db_path=db_path)  # Fetch recent rows in chronological order; store as hw rows.
            self.assertEqual(len(sim_rows), 3)  # 1 migrated row + 2 new rows
            self.assertEqual(len(hw_rows), 1)  # Verify count items in hw rows equals 1.
            self.assertIsNone(hw_rows[0]["iaq"])  # Verify IAQ index is None.
            self.assertEqual(hw_rows[0]["classification"], "Unavailable")  # Verify project air-quality category equals “Unavailable”.

            hist_all = get_historical_readings(limit=10, db_path=db_path)  # Fetch filtered history in newest-first order; store as hist all.
            self.assertEqual(len(hist_all), 4)  # Verify count items in hist all equals 4.
        finally:  # Always perform this cleanup, even after an error.
            os.remove(db_path)  # Delete the temporary test database during cleanup.


class TestBluetoothReceiver(unittest.TestCase):  # Define TestBluetoothReceiver.
    def test_uuid_validation_and_arduino_sync(self) -> None:  # Test uuid validation and arduino sync.
        self.assertTrue(is_valid_uuid(BLE_SERVICE_UUID))  # Verify check for a valid nonzero UUID string is true.
        self.assertTrue(is_valid_uuid(BLE_ENV_CHAR_UUID))  # Verify check for a valid nonzero UUID string is true.
        self.assertTrue(is_ble_configured(BLE_SERVICE_UUID, BLE_ENV_CHAR_UUID))  # Verify check that service and characteristic UUIDs are valid and distinct is true.

        ino_text = (PROJECT_ROOT / "arduino" / "nicla_sensor" / "nicla_sensor.ino").read_text(encoding="utf-8")  # Read the actual Arduino sketch for UUID consistency checks.
        svc_match = re.search(r'#define\s+BLE_SERVICE_UUID\s+"([^"]+)"', ino_text)  # Extract the service UUID from its firmware define directive.
        chr_match = re.search(r'#define\s+BLE_ENV_CHAR_UUID\s+"([^"]+)"', ino_text)  # Extract the characteristic UUID from its firmware define directive.
        self.assertIsNotNone(svc_match)  # Verify svc match is available.
        self.assertIsNotNone(chr_match)  # Verify chr match is available.
        self.assertEqual(svc_match.group(1), BLE_SERVICE_UUID)  # Verify extract a regex capture group 1 equals shared BLE service UUID.
        self.assertEqual(chr_match.group(1), BLE_ENV_CHAR_UUID)  # Verify extract a regex capture group 1 equals shared BLE data characteristic UUID.

        self.assertFalse(is_valid_uuid("REPLACE_WITH_YOUR_GENERATED_128BIT_SERVICE_UUID"))  # Verify check for a valid nonzero UUID string is false.
        self.assertFalse(is_valid_uuid("00000000-0000-0000-0000-000000000000"))  # Verify check for a valid nonzero UUID string is false.
        self.assertFalse(is_valid_uuid("1234"))  # Verify check for a valid nonzero UUID string is false.
        self.assertFalse(is_ble_configured(BLE_SERVICE_UUID, BLE_SERVICE_UUID))  # Verify check that service and characteristic UUIDs are valid and distinct is false.

    def test_error_state_clearing_and_stop(self) -> None:  # Test error state clearing and stop.
        rx = NiclaBLEReceiver()  # Create the BLE receiver with connection settings; store as BLE receiver.
        rx._set_state(last_error="Temporary error")  # Update receiver state under the lock.
        self.assertEqual(rx.get_status()["last_error"], "Temporary error")  # Verify most recent error equals “Temporary error”.
        # Updating status without passing last_error preserves existing error
        rx._set_state(status_message="Retrying")  # Update receiver state under the lock.
        self.assertEqual(rx.get_status()["last_error"], "Temporary error")  # Verify most recent error equals “Temporary error”.
        # Passing last_error=None explicitly clears previous error
        rx._set_state(connected=True, connection_state="connected", last_error=None)  # Update receiver state under the lock.
        self.assertIsNone(rx.get_status()["last_error"])  # Verify most recent error is None.
        self.assertTrue(rx.stop())  # Verify request worker shutdown is true.

    def test_ble_chunk_reassembly_and_malformed_rejection(self) -> None:  # Test ble chunk reassembly and malformed rejection.
        reassembler = BLEChunkReassembler()  # Create a BLE frame assembler; store as reassembler.
        payload = '{"t":23.5,"h":48.0,"p":1013.2,"g":150000,"iaq":45,"acc":3,"eco2":510,"bvoc":0.55}'  # Set payload to “{"t":23.5,"h":48.0,"p":1013.2,"g":150000,"ia…”.
        chunks = [payload[i : i + 15] for i in range(0, len(payload), 15)]  # Set chunks to collect payload[i:i + 15] from iterate through the integer range.
        frames = [f"1F{idx:X}{len(chunks):X}:{part}".encode("utf-8") for idx, part in enumerate(chunks)]  # Set frames to collect encode as bytes “utf-8” from pair items with an index.
        # Deliver out of order (last chunk first) to verify ordering logic
        reordered = [frames[-1]] + frames[:-1]  # Set reordered to list of frames[-1] plus frames[:-1].
        assembled = None  # Clear or initialize complete reassembled payload as unavailable (None).
        for frame in reordered:  # Iterate over reordered using frame.
            self.assertLessEqual(len(frame), 20)  # Verify count items in frame is at most 20.
            assembled = reassembler.feed(frame)  # Feed a frame to the reassembler frame; store as complete reassembled payload.
        self.assertEqual(assembled, payload)  # Verify complete reassembled payload equals payload.

        parsed = parse_ble_payload(assembled or "")  # Parse and validate the BLE JSON reading; store as parsed.
        self.assertEqual(parsed["data_source"], "Hardware")  # Verify reading source equals “Hardware”.
        self.assertIs(parsed["is_simulated"], False)  # Verify simulation flag is exactly False.
        self.assertEqual(parsed["iaq_accuracy"], 3)  # Verify BSEC accuracy level equals 3.

        # Reject invalid accuracy float in JSON safely (sets iaq_accuracy=None instead of truncating)
        bad_acc_json = '{"t":22.0,"h":45.0,"p":1012.0,"g":120000,"iaq":40,"acc":3.8}'  # Set bad acc json to “{"t":22.0,"h":45.0,"p":1012.0,"g":120000,"ia…”.
        self.assertIsNone(parse_ble_payload(bad_acc_json)["iaq_accuracy"])  # Verify BSEC accuracy level is None.

        # Reject truncated/malformed BLE payloads
        for bad in (b'{"t":23.5', b"", b"not-json", b'{"foo":1}', b"\xff\xfe"):  # Iterate over tuple of b'{"t":23.5', b'', b'not-json', b'{"foo":1}' and more using bad.
            with self.assertRaises(ValueError):  # Expect ValueError from this test block for this block.
                reassembler.feed(bad)  # Feed a frame to the reassembler bad.
                parse_ble_payload(bad)  # Parse and validate the BLE JSON reading.


class TestDashboardLogic(unittest.TestCase):  # Define TestDashboardLogic.
    def test_stale_hardware_freshness_states(self) -> None:  # Test stale hardware freshness states.
        sample = {"timestamp": "2026-12-15T20:00:00.000000", "iaq": 40}  # Build sample from the specified fields.

        live = evaluate_hardware_freshness(  # Derive BLE live/stale/connection status; store as live.
            {  # A dictionary of connection flag, connection phase, monotonic last-packet time, last-packet timestamp.
                "connected": True,  # Set connection flag to True.
                "connection_state": "connected",  # Set connection phase to “connected”.
                "last_packet_monotonic": 100.0,  # Set monotonic last-packet time to 100.0.
                "last_packet_time": sample["timestamp"],  # Set last-packet timestamp to acquisition timestamp.
            },
            sample,  # Sample.
            stale_timeout_sec=10.0,  # Set maximum live packet age (seconds) to 10.0.
            now_monotonic=103.0,  # Set optional monotonic time override to 103.0.
        )
        self.assertEqual(live["hardware_state"], "connected_live")  # Verify hardware status code equals “connected_live”.
        self.assertTrue(live["is_live"])  # Verify live status flag is true.
        self.assertFalse(live["is_stale"])  # Verify stale status flag is false.

        stale = evaluate_hardware_freshness(  # Derive BLE live/stale/connection status; store as stale.
            {  # A dictionary of connection flag, connection phase, monotonic last-packet time, last-packet timestamp.
                "connected": True,  # Set connection flag to True.
                "connection_state": "connected",  # Set connection phase to “connected”.
                "last_packet_monotonic": 100.0,  # Set monotonic last-packet time to 100.0.
                "last_packet_time": sample["timestamp"],  # Set last-packet timestamp to acquisition timestamp.
            },
            sample,  # Sample.
            stale_timeout_sec=10.0,  # Set maximum live packet age (seconds) to 10.0.
            now_monotonic=115.0,  # Set optional monotonic time override to 115.0.
        )
        self.assertEqual(stale["hardware_state"], "connected_stale")  # Verify hardware status code equals “connected_stale”.
        self.assertFalse(stale["is_live"])  # Verify live status flag is false.
        self.assertTrue(stale["is_stale"])  # Verify stale status flag is true.

        connecting = evaluate_hardware_freshness(  # Derive BLE live/stale/connection status; store as connecting.
            {"connected": False, "connection_state": "connecting", "running": True},  # Set connection flag to False.
            None,  # None.
            now_monotonic=115.0,  # Set optional monotonic time override to 115.0.
        )
        self.assertEqual(connecting["hardware_state"], "connecting")  # Verify hardware status code equals “connecting”.
        self.assertFalse(connecting["is_live"])  # Verify live status flag is false.

        disconnected = evaluate_hardware_freshness(  # Derive BLE live/stale/connection status; store as disconnected.
            {"connected": False, "connection_state": "disconnected", "running": False},  # Set connection flag to False.
            sample,  # Sample.
            now_monotonic=120.0,  # Set optional monotonic time override to 120.0.
        )
        self.assertEqual(disconnected["hardware_state"], "disconnected")  # Verify hardware status code equals “disconnected”.
        self.assertFalse(disconnected["is_live"])  # Verify live status flag is false.
        self.assertTrue(disconnected["is_stale"])  # Verify stale status flag is true.

    def test_mode_switching_and_csv_export(self) -> None:  # Test mode switching and csv export.
        sim_reading = {"is_simulated": True, "data_source": "Simulation"}  # Build sim reading from the specified fields.
        hw_reading = {"is_simulated": False, "data_source": "Hardware"}  # Build hw reading from the specified fields.

        self.assertIsNone(resolve_mode_transition("Simulation", "Hardware", sim_reading))  # Verify discard readings from the wrong operating mode is None.
        self.assertIsNone(resolve_mode_transition("Hardware", "Simulation", hw_reading))  # Verify discard readings from the wrong operating mode is None.

        csv_bytes = build_history_csv_bytes(  # Convert filtered history into CSV bytes; store as UTF-8 CSV data.
            [  # List of a dictionary of acquisition timestamp, reading source, project air-quality category, IAQ index and other fields.
                {  # A dictionary of acquisition timestamp, reading source, project air-quality category, IAQ index and other fields.
                    "timestamp": "2026-12-15T20:00:00.123456",  # Set acquisition timestamp to “2026-12-15T20:00:00.123456”.
                    "data_source": "Simulation",  # Label the measurement source as “Simulation”.
                    "classification": "Good",  # Set project air-quality category to “Good”.
                    "iaq": 38.5,  # Set IAQ index to 38.5.
                    "iaq_accuracy": 3,  # Set BSEC accuracy level to 3.
                    "temperature_c": 22.4,  # Set temperature (°C) to 22.4.
                    "humidity_pct": 46.0,  # Set relative humidity (%) to 46.0.
                    "pressure_hpa": 1013.2,  # Set atmospheric pressure (hPa) to 1013.2.
                    "gas_resistance_ohms": 170000.0,  # Set gas resistance (ohms) to 170000.0.
                    "eco2_ppm": 550.0,  # Set estimated CO2 equivalent (ppm eq) to 550.0.
                    "bvoc_ppm": 0.9,  # Set estimated breath VOC equivalent (ppm eq) to 0.9.
                }
            ]
        )
        csv_text = csv_bytes.decode("utf-8")  # Decode bytes to text “utf-8”; store as csv text.
        self.assertIn("timestamp,data_source,classification", csv_text)  # Verify “timestamp,data_source,classification” is in csv text.
        self.assertIn("2026-12-15T20:00:00.123456,Simulation,Good", csv_text)  # Verify “2026-12-15T20:00:00.123456,Simulation,Good” is in csv text.

    def test_chart_builder_handles_mixed_iso_and_empty(self) -> None:  # Test chart builder handles mixed iso and empty.
        empty_fig = build_line_chart(pd.DataFrame(), "iaq", "IAQ", "IAQ", "#F59E0B")  # Construct a time-series Plotly figure; store as empty fig.
        self.assertEqual(len(empty_fig.data), 0)  # Verify count items in data equals 0.

        mixed_df = pd.DataFrame(  # Build a pandas table from; store as mixed df.
            [  # List of a dictionary of acquisition timestamp, IAQ index, a dictionary of acquisition timestamp, IAQ index.
                {"timestamp": "2026-12-15T19:00:00", "iaq": 35.0},  # Set acquisition timestamp to “2026-12-15T19:00:00”.
                {"timestamp": "2026-12-15T19:00:02.123456", "iaq": 42.5},  # Set acquisition timestamp to “2026-12-15T19:00:02.123456”.
            ]
        )
        fig = build_line_chart(mixed_df, "iaq", "IAQ", "IAQ", "#F59E0B")  # Construct a time-series Plotly figure; store as Plotly figure.
        self.assertEqual(len(fig.data), 1)  # Verify count items in data equals 1.
        self.assertEqual(len(fig.data[0].y), 2)  # Verify count items in y equals 2.


if __name__ == "__main__":  # Run this block only when the file is executed directly.
    unittest.main(verbosity=2)  # Run the unit tests.
