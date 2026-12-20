"""Regression and Streamlit smoke tests; never uses the supplied database."""
import json  # Import the module to encode and decode JSON payloads.
import os  # Import the module to read environment settings or isolate test configuration.
from pathlib import Path  # Import helpers to work with portable filesystem paths.
import tempfile  # Import the module to isolate test data in temporary directories.
import unittest  # Import the module to run automated regression assertions.
from unittest.mock import patch  # Import helpers to replace dependencies during tests.
from bluetooth_receiver import BLEChunkReassembler, NiclaBLEReceiver, parse_ble_payload  # Import helpers to configure and receive BLE data.
from classification import classify_air_quality  # Import helpers to classify IAQ and validate accuracy.
from recommendations import generate_recommendations  # Import helpers to generate environmental alerts and guidance.
from database import get_recent_readings, insert_reading  # Import helpers to persist and retrieve source-labelled readings.
from dashboard import format_metric  # Import helpers to test dashboard functions.

class ReviewTests(unittest.TestCase):  # Define ReviewTests.
    def test_bad_measurements_are_null(self):  # Test bad measurements are null.
        r = parse_ble_payload('{"t":24,"h":101,"p":-1,"g":0,"iaq":501,"acc":3,"eco2":-2,"bvoc":-1}')  # Parse and validate the BLE JSON reading; store as reading.
        for field in ("humidity_pct","pressure_hpa","gas_resistance_ohms","iaq","eco2_ppm","bvoc_ppm"):  # Iterate over tuple of “humidity_pct”, “pressure_hpa”, “gas_resistance_ohms”, “iaq” and more using field.
            self.assertIsNone(r[field])  # Verify r[field] is None.
        with self.assertRaises(ValueError):  # Expect ValueError from this test block for this block.
            parse_ble_payload('{"iaq":999,"h":-1}')  # Parse and validate the BLE JSON reading.
        self.assertEqual(format_metric(float("nan")), "N/A")  # Verify format the measurement for display convert to a decimal number from “nan” equals “N/A”.

    def test_large_numbers_and_nonstring_uuid(self):  # Test large numbers and nonstring uuid.
        from bluetooth_receiver import is_valid_uuid  # Import helpers to configure and receive BLE data.
        self.assertFalse(is_valid_uuid(123))  # Verify check for a valid nonzero UUID string is false.
        self.assertEqual(classify_air_quality({"iaq":10**400})["classification"],"Unavailable")  # Verify project air-quality category equals “Unavailable”.

    def test_provisional_alert_and_comfort_priority(self):  # Test provisional alert and comfort priority.
        for acc in (0,1,None,3.8):  # Iterate over tuple of 0, 1, None, 3.8 using acc.
            r = generate_recommendations({"iaq":230,"iaq_accuracy":acc,"temperature_c":22,"humidity_pct":45})  # Calculate alerts and comfort advice from; store as reading.
            self.assertEqual(r["alert_level"],"info")  # Verify alert severity equals “info”.
        self.assertEqual(generate_recommendations({"iaq":230,"iaq_accuracy":0,"temperature_c":29})["alert_level"],"warning")  # Verify alert severity equals “warning”.
        self.assertEqual(generate_recommendations({"iaq":230,"iaq_accuracy":3})["alert_level"],"critical")  # Verify alert severity equals “critical”.

    def test_bad_chunks(self):  # Test bad chunks.
        rx = BLEChunkReassembler()  # Create a BLE frame assembler; store as BLE receiver.
        with self.assertRaises(ValueError): rx.feed("AB01:"+"x"*16)  # Expect ValueError from this test block for this block.
        rx.feed("AB02:abc")  # Feed a frame to the reassembler “AB02:abc”.
        with self.assertRaises(ValueError): rx.feed("AB02:xyz")  # Expect ValueError from this test block for this block.
        with patch("bluetooth_receiver.time.monotonic",side_effect=[1,10]):  # Temporarily replace the specified object for a test for this block.
            rx.feed("AC02:abc")  # Feed a frame to the reassembler “AC02:abc”.
            self.assertIsNone(rx.feed("AC12:def"))  # Verify feed a frame to the reassembler “AC12:def” is None.

    def test_each_packet_persisted_independently_of_refresh(self):  # Test each packet persisted independently of refresh.
        with tempfile.TemporaryDirectory() as tmp:  # Create an isolated temporary directory for this block as tmp.
            db = Path(tmp)/"test.db"  # Set temporary/test database path to build a filesystem path from tmp divided by “test.db”.
            rx = NiclaBLEReceiver(on_reading=lambda r: insert_reading(r,db_path=db))  # Create the BLE receiver with connection settings; store as BLE receiver.
            for i in range(3):  # Iterate over iterate through the integer range using i.
                rx._handle_notification(None,bytearray(json.dumps({"t":22+i,"iaq":40,"acc":3}).encode()))  # Process an incoming BLE notification.
            status, latest = rx.get_snapshot()  # Capture receiver state and latest reading together for test assertions.
            self.assertEqual(status["packets_received"],3)  # Verify accepted packet count equals 3.
            self.assertEqual(latest["temperature_c"],24)  # Verify temperature (°C) equals 24.
            self.assertEqual(len(get_recent_readings(data_source="Hardware",db_path=db)),3)  # Verify count items in fetch recent rows in chronological order equals 3.
            self.assertEqual(get_recent_readings(data_source="Simulation",db_path=db),[])  # Verify fetch recent rows in chronological order equals an empty list.

    def test_invalid_timestamp_not_stored(self):  # Test invalid timestamp not stored.
        with tempfile.TemporaryDirectory() as tmp:  # Create an isolated temporary directory for this block as tmp.
            self.assertFalse(insert_reading({"timestamp":"not-a-time","data_source":"Simulation"},db_path=Path(tmp)/"test.db"))  # Verify store the reading, ignoring duplicate source/timestamp pairs is false.

    def test_dashboard_modes(self):  # Test dashboard modes.
        # Execute using an isolated DB by patching defaults in script process.
        from streamlit.testing.v1 import AppTest  # Import helpers to make the named module or objects available.
        import subprocess, sys  # Import the module to execute an isolated test process.
        with tempfile.TemporaryDirectory() as tmp:  # Create an isolated temporary directory for this block as tmp.
            db = str(Path(tmp)/"app.db")  # Use a private database path inside the temporary directory.
            # Embedded Python is run in a separate process: it tests Simulation, disconnected Hardware and read-only history without creating extra readings.
            code = '''
from streamlit.testing.v1 import AppTest
from database import get_recent_readings
app=AppTest.from_file("dashboard.py", default_timeout=20).run()
assert not app.exception, app.exception
assert len(app.metric) >= 7
assert len(get_recent_readings(data_source="Simulation")) >= 1
app.radio(key="operating_mode").set_value("Hardware").run()
assert not app.exception, app.exception
assert not get_recent_readings(data_source="Hardware")
assert any("DISCONNECTED" in e.value for e in app.error)
app.radio(key="operating_mode").set_value("Simulation").run()
assert not app.exception, app.exception
before=len(get_recent_readings(data_source="Simulation"))
viewer=AppTest.from_file("dashboard.py", default_timeout=20)
viewer.query_params["view"]="history"
viewer.run()
assert not viewer.exception, viewer.exception
assert any("read-only history" in t.value for t in viewer.title)
assert len(get_recent_readings(data_source="Simulation")) == before
''' 
            proc=subprocess.run([sys.executable,"-c",code],env={**os.environ,"AIR_QUALITY_DB_PATH":db},capture_output=True,text=True,timeout=60)  # Run a separate process with an isolated test database; store as proc.
            self.assertEqual(proc.returncode,0,proc.stdout+proc.stderr)  # Verify returncode equals 0.

if __name__ == "__main__":  # Run this block only when the file is executed directly.
    unittest.main()  # Run the unit tests.
