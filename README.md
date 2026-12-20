# Smart Air Quality Monitoring System
Advanced Embedded Systems — Arduino Nicla Sense ME

Team: Mariam Gamal (120230012), Nancy Ahmed (120230045), Marisia Micheal (120230233).

## Project and current status
This academic prototype monitors indoor environmental indicators. The dashboard supports Simulation (synthetic readings) and Hardware (real BLE packets only). It classifies IAQ, plots history, stores readings in SQLite, exports CSV, and displays environmental guidance. It is not a medical device, a certified air-quality monitor, a CO2 instrument, or a safety alarm. eCO2 and bVOC are equivalent estimates, not direct gas concentrations. The simulation does not reproduce physical calibration.

Python tests pass (see REVIEW_RESULTS.md). Firmware API review was performed, but compilation, upload, BSEC output, BLE radio connection and phone access on actual equipment remain pending. The original database is preserved in sample_history/air_quality_original.db; its 5,003 rows are labelled Simulation. A new runtime air_quality.db is created automatically.

## Files
- arduino/nicla_sensor/nicla_sensor.ino: ONLY Arduino sketch to open.
- dashboard.py: Streamlit entry point; never run the .ino with Python.
- bluetooth_receiver.py: Bleak scan, connection, packet reassembly, validation, packet persistence callback.
- simulator.py: stateful synthetic indoor signal generator.
- classification.py: IAQ bands and strict accuracy checks.
- recommendations.py: environmental alerts and guidance.
- database.py: SQLite schema, source filters, duplicate protection, CSV-ready rows.
- requirements.txt: tested Python dependencies.
- tests/: original unit tests plus review regressions and dashboard AppTest.
- LAB_CHECKLIST.md: university lab procedure and pass criteria.

## Laptop setup (Windows PowerShell)
Extract the full archive, then open PowerShell in its Smart-Air-Quality-System folder. Use Python 3.12 recommended (3.12.16 was used for verification).

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m streamlit run dashboard.py
```

Open http://localhost:8501. If py is unavailable, install Python 3.12 or use its full executable path. The virtual environment is deliberately not distributed; it is machine-specific. No activation or PowerShell policy change is necessary. On macOS/Linux replace .venv\Scripts\python.exe with .venv/bin/python (BLE hardware has not been tested on any OS).

## Simulation
Choose Simulation (default). Keep Auto-Refresh Live Metrics enabled and interval at 2 seconds. The simulated accuracy rises from 0 for samples 1–2, 1 for 3–5, 2 for 6–8, and 3 from 9 onward. This is an accelerated demonstration, not a measured sensor calibration. The charts and history refresh manually via Refresh Charts. Good/Moderate/Poor/Very Poor are project-defined groupings of IAQ.

## Hardware
Follow LAB_CHECKLIST.md precisely. In the IDE, install Arduino Mbed OS Nicla Boards, Arduino_BHY2 and ArduinoBLE. Open arduino/nicla_sensor/nicla_sensor.ino (the containing folder and sketch must share the same name). Select Arduino Nicla Sense ME, not another Nicla board. Verify, then upload over USB. The serial monitor uses 115200 baud. ENABLE_BSEC defaults to 1; fallback 0 provides raw-only mode, not a full IAQ implementation. Do not interpret absent BSEC as Good air.

Device: NiclaAQ
Service UUID: cfa07d58-d118-4e82-b49a-929e9819dbf6
Characteristic UUID: db7edfc8-ef05-4c33-899c-99c48940a9a4

Frames: PPIT:<slice>, where PP is hexadecimal packet ID, I zero-based chunk index, T total chunks. Chunks hold 1–15 bytes of JSON and have a 5-byte header, for at most 20 bytes. Board attempts a sample every 2 seconds. Use Scan BLE, copy the address of NiclaAQ into BLE Address if needed, and Connect BLE. The dashboard only indicates live when connected with a recent valid packet (10 seconds by default). Stale/disconnected measurements remain last known and current advice is suppressed. Each valid received hardware packet is written to SQLite independently of dashboard refresh. Physical delivery is not guaranteed; check the lab log.

## Optional phone view
Use one laptop browser session to operate the board. On a trusted private Wi-Fi network, start:
```powershell
.\.venv\Scripts\python.exe -m streamlit run dashboard.py --server.address 0.0.0.0 --server.port 8501
```
Find the laptop IPv4 address using ipconfig; on the phone (same Wi-Fi), open http://LAPTOP_IP:8501/?view=history. Choose Hardware or Simulation and use Refresh history. This is a read-only history view, not a second BLE connection and not a direct native phone app. No simulation is generated in this view. The main dashboard is not authenticated; do not expose it to public networks or configure port forwarding. Phone access is untested physically.

## Data and validation
Timestamp is assigned by the receiving computer (local ISO microseconds), not the board. Missing fields use null/SQL NULL. Records are unique by (timestamp, data_source). The database is created beside dashboard.py; AIR_QUALITY_DB_PATH can override the path. Filter historical rows by All, Simulation or Hardware. CSV export follows the selected history rows. Clear history requires confirmation; export before deleting.

Project IAQ groups: 0–50 Good; >50–100 Moderate; >100–200 Poor; >200–500 Very Poor. Unavailable for missing or invalid IAQ. Accuracy 0/1 or absent/invalid gives provisional classification without IAQ warning/critical alert. Accuracy 2/3 enables IAQ guidance; comfort thresholds (20–26 °C adjustable; 30–60% RH) are project defaults, not health thresholds.

References for hardware checks:
- https://docs.arduino.cc/hardware/nicla-sense-me/
- https://docs.arduino.cc/tutorials/nicla-sense-me/cheat-sheet/
- https://docs.arduino.cc/libraries/arduino_bhy2/
- https://docs.arduino.cc/libraries/arduinoble/
