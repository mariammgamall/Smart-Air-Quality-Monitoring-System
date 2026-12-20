# University lab verification — Nicla Sense ME

Record date, board serial/label, laptop, Windows version, Arduino core version, Arduino_BHY2 and ArduinoBLE versions. Do not call the hardware validated until the applicable checks below pass.

## A. Prepare before the lab
1. Extract the complete corrected ZIP. Open the folder containing dashboard.py.
2. In Windows PowerShell run the commands in README.md (Python 3.12, fresh venv, requirements, unittest). Expect the test suite to pass.
3. Run dashboard.py via Streamlit. Select Simulation; wait for warm-up sequence, click Refresh Charts, check plotted history and CSV. Exit with Ctrl+C.

## B. Flash and inspect over USB
1. Connect the Arduino Nicla Sense ME via a data-capable USB cable; confirm it appears under Tools > Port in Arduino IDE 2.x.
2. In Boards Manager install Arduino Mbed OS Nicla Boards. Select Tools > Board > Arduino Mbed OS Nicla Boards > Arduino Nicla Sense ME.
3. In Library Manager install Arduino_BHY2 and ArduinoBLE; Nicla_System is part of the board core.
4. Open ONLY arduino/nicla_sensor/nicla_sensor.ino. Leave ENABLE_BSEC 1 and the name NiclaAQ and UUIDs unchanged. Click Verify (checkmark). PASS: no compile error. Save build output and library versions. If missing API, check exact board/library names and versions. Do not claim compilation if this fails.
5. Click Upload (arrow) using the selected COM port. If no port appears, check cable, USB port and board; follow Arduino's official board reset guidance if needed. PASS: IDE reports successful upload.
6. Open Serial Monitor, select 115200 baud; press reset once if setup messages were missed. Expect [INIT OK] for hub, [RAW SENSOR CONFIG] with 1 for each raw sensor, [BLE OK] advertising as NiclaAQ, and JSON about every 2 s. Blue LED indicates no central when initialization succeeds; green when connected; red if hub unavailable. Record actual output.
7. Confirm t, h, p, g eventually become finite numbers: °C, %, hPa, ohms. RH should be 0–100%, pressure and resistance positive. Check plausible local values against available reference instruments; don't fabricate a pass. Null is valid for a temporarily unavailable field. Lack of raw updates is a failure to investigate.
8. For BSEC, record iaq, acc, eco2, bvoc as they appear. Let the powered board stabilize in ordinary ambient air. Accuracy 0/1 is provisional; do not require a fixed stabilization time. Demonstrate accuracy 2 or 3 and valid IAQ 0–500 if possible. Missing BSEC values or accuracy lower than 2 means full IAQ operation remains unvalidated. Use File > Examples > Arduino_BHY2 > ShowSensorList only as a diagnostic to confirm available virtual sensors. If BSEC does not compile or the board reports it unavailable, change ENABLE_BSEC to 0, Verify and Upload again; raw-only is a partial pass, not full project completion. Restore 1 after compatible BSEC support is confirmed. Do not flash sensor-hub firmware without lab supervision.

## C. BLE and dashboard end-to-end
1. Leave USB power connected. Turn laptop Bluetooth ON, close other BLE central apps. Open PowerShell in project folder and launch:
   .\.venv\Scripts\python.exe -m streamlit run dashboard.py
2. Open http://localhost:8501 and select Hardware in the sidebar. Before connecting, confirm DISCONNECTED/no live data/no simulated fallback.
3. Click Scan BLE. Find NiclaAQ. Copy its address into BLE Address if name discovery fails. Service UUID cfa07d58-d118-4e82-b49a-929e9819dbf6 and characteristic db7edfc8-ef05-4c33-899c-99c48940a9a4 must match the sketch.
4. Click Connect BLE. PASS: status Connected (Receiving Data), packet count increases in Inspect Current Data Source & Raw Payload (refresh charts to update inspector), timestamp changes, raw fields agree approximately with contemporaneous serial JSON. BLE is the data link, USB is power/programming/serial.
5. Refresh Charts. Confirm four trends (temperature, humidity, IAQ, gas resistance); IAQ chart needs valid BSEC values. In Historical Data filter Hardware, inspect timestamps and export CSV. PASS: hardware records stored with Hardware source, distinct timestamps; Simulation records remain separate.
6. Press Disconnect. PASS: no new packets and no live claim. Reconnect and confirm new timestamps; unplug board and wait beyond the selected stale timeout or until disconnected. PASS: dashboard warns inactive and withholds current environmental advice. Reconnect after repowering; allow stabilization again. If reconnect attempts end, manually click Connect BLE again.
7. Change to Simulation and check synthetic banner; return to Hardware, confirm no synthetic readings are used as hardware.

## D. Demonstrate recommendations safely
Use Simulation tests for forced Poor and Very Poor cases; the regression suite checks a known IAQ=230 and accuracy=3 as critical and low accuracy as provisional. On the board observe ordinary room/ventilation variation; never release smoke, sprays, hazardous gases or chemicals to force a response. Record observed IAQ and accuracy and compare to project thresholds. A lab run may not naturally reach every level. Do not claim health/safety validation.

## E. Phone (optional)
On private Wi-Fi, run the server with --server.address 0.0.0.0 --server.port 8501. Find laptop IPv4 with ipconfig. Phone browser: http://LAPTOP_IP:8501/?view=history (replace LAPTOP_IP). Choose Hardware, Refresh history; compare timestamps with laptop. A private firewall rule may be needed. Campus guest network isolation may prevent access. No public exposure.
 
## F. Record pass/fail
| Check | Result | Evidence |
|---|---|---|
| Python unittest | Pending on lab laptop | Terminal output |
| IDE Verify and Upload | Pending | Build/upload logs |
| Raw sensors | Pending | Serial JSON |
| BSEC IAQ + calibration | Pending | IAQ and accuracy log |
| BLE discovery/notifications | Pending | Dashboard inspector |
| History and CSV | Pending | Hardware-only CSV |
| Disconnect/stale and reconnect | Pending | Screenshots/timestamps |
| Phone history (optional) | Pending | Phone screenshot |
