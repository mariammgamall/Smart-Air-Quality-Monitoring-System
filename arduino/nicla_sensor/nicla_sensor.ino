/*
 * Smart Air Quality & Health Monitoring System (Project V2)
 * Firmware Sketch for Arduino Nicla Sense ME ONLY
 * (Not for Nicla Voice, Nicla Vision, or other Nicla boards.)
 *
 * Official Reference Documentation:
 *   - https://docs.arduino.cc/hardware/nicla-sense-me
 *   - https://docs.arduino.cc/tutorials/nicla-sense-me/cheat-sheet/
 *   - https://docs.arduino.cc/libraries/arduino_bhy2/
 *   - https://docs.arduino.cc/libraries/arduinoble/
 *
 * IMPORTANT VERIFICATION NOTICE:
 *   This sketch was reviewed against the official Arduino Nicla Sense ME,
 *   Nicla_System, Arduino_BHY2, and ArduinoBLE APIs, but has NOT yet been
 *   compiled or tested on physical Nicla Sense ME hardware.
 *
 * BEFORE COMPILING / UPLOADING IN ARDUINO IDE:
 *   1. Install Board Core: "Arduino Mbed OS Nicla Boards" -> select
 *      "Arduino Nicla Sense ME".
 *   2. Install Libraries via Library Manager:
 *      - Arduino_BHY2
 *      - ArduinoBLE
 *      (Nicla_System is bundled with the Arduino Mbed OS Nicla Boards core.)
 *   3. BLE UUIDs below are pre-configured to match bluetooth_receiver.py.
 *      If you regenerate them, update both files identically.
 *   4. Verify BSEC support on your board's BHI260AP firmware & Arduino_BHY2
 *      version. If BSEC is unavailable or outputs stay uninitialized, set
 *      ENABLE_BSEC to 0; raw measurements will continue with null BSEC fields.
 *
 * BLE MTU / PACKET CHUNKING PROTOCOL:
 *   Default BLE ATT notifications support 20 payload bytes (ATT MTU 23 - 3).
 *   Instead of assuming a large MTU, this sketch transmits each JSON reading
 *   as <=20-byte framed chunks spaced over loop() iterations without blocking:
 *       PPIT:<up to 15 bytes>
 *   where PP = 2-hex packet ID, I = chunk index (0..F), T = total chunks (1..F).
 *   bluetooth_receiver.py reassembles and validates all chunks before JSON parsing.
 */

#include "Nicla_System.h"  // Load the Nicla board initialization and LED API.
#include "Arduino_BHY2.h"  // Load the BHY2 sensor-hub and virtual sensor API.
#include <ArduinoBLE.h>  // Load the Arduino Bluetooth Low Energy library.

// Set to 1 to read Bosch BSEC indicators (IAQ, accuracy, eCO2, bVOC).
// Set to 0 if BSEC is unsupported by your board's firmware (sends null BSEC fields).
#define ENABLE_BSEC 1  // Compile BSEC-derived indicator support by default.

// ============================================================================
// BLE GATT CONFIGURATION (MATCHES bluetooth_receiver.py EXACTLY)
// ============================================================================
#define BLE_LOCAL_NAME      "NiclaAQ"  // Set the BLE name that the Python receiver scans for.
#define BLE_SERVICE_UUID    "cfa07d58-d118-4e82-b49a-929e9819dbf6"  // Set the shared 128-bit GATT service identifier.
#define BLE_ENV_CHAR_UUID   "db7edfc8-ef05-4c33-899c-99c48940a9a4"  // Set the shared 128-bit environmental data characteristic identifier.

// Baseline BLE ATT notification payload limit (23-byte minimum MTU - 3-byte header)
#define BLE_CHUNK_MAX_LEN   20  // Limit each complete notification to 20 payload bytes.
#define BLE_CHUNK_DATA_LEN  15  // Reserve five of the 20 bytes for the frame header.
#define JSON_BUFFER_SIZE    160  // Allocate 160 bytes for the complete JSON message buffer.

// Non-blocking timing intervals
const unsigned long SAMPLE_PUBLISH_INTERVAL_MS = 2000;  // Schedule an attempted reading publication every 2 seconds.
const unsigned long CHUNK_TX_INTERVAL_MS     = 30;  // Space BLE frame transmissions by at least 30 ms.

// Onboard environmental sensors via Arduino_BHY2
Sensor temperature(SENSOR_ID_TEMP);  // Bind a virtual sensor to the temperature sensor ID.
Sensor humidity(SENSOR_ID_HUM);  // Bind a virtual sensor to the relative humidity sensor ID.
Sensor pressure(SENSOR_ID_BARO);  // Bind a virtual sensor to the barometric pressure sensor ID.
Sensor gasResistance(SENSOR_ID_GAS);  // Bind a virtual sensor to the gas resistance sensor ID.

#if ENABLE_BSEC  // Include BSEC code only if the compile-time flag is enabled.
SensorBSEC bsec(SENSOR_ID_BSEC);  // Create the BSEC virtual sensor for derived indicators and accuracy.
#endif  // End this conditional compilation block.

// BLE GATT service and 20-byte chunk notification/read characteristic
BLEService airQualityService(BLE_SERVICE_UUID);  // Define the GATT service that groups the environmental data.
BLEStringCharacteristic envDataCharacteristic(  // Create a string characteristic for the framed BLE messages.
  BLE_ENV_CHAR_UUID,  // Use the characteristic UUID shared with Python.
  BLERead | BLENotify,  // Allow the central to read and subscribe to notifications.
  BLE_CHUNK_MAX_LEN  // Enforce the maximum characteristic payload size.
);

bool bhy2Initialized = false;  // Track successful sensor-hub initialization.
bool bleInitialized  = false;  // Track successful BLE stack initialization.

// First-valid-sample guards (prevents publishing misleading initial zeros)
bool hasTemp  = false;  // Start with no valid temperature sample.
bool hasHum   = false;  // Start with no valid humidity sample.
bool hasPress = false;  // Start with no valid pressure sample.
bool hasGas   = false;  // Start with no valid gas-resistance sample.
bool hasBsec  = false;  // Start with no valid BSEC sample.
unsigned long tempSeen=0, humSeen=0, pressSeen=0, gasSeen=0, bsecSeen=0;  // Track the last update time separately for every virtual sensor.
const unsigned long RAW_MAX_AGE_MS = 15000;  // Expire raw measurements that have not updated for 15 seconds.
const unsigned long BSEC_MAX_AGE_MS = 30000;  // Expire BSEC indicators that have not updated for 30 seconds.

// Non-blocking chunk transmitter state
unsigned long lastSampleMillis = 0;  // Track the time of the last scheduled sample.
unsigned long lastChunkMillis  = 0;  // Track when the last BLE chunk was attempted.
char pendingJson[JSON_BUFFER_SIZE] = {0};  // Reserve a zero-filled buffer for the JSON awaiting transmission.
uint16_t pendingJsonLen = 0;  // Keep the length of the current JSON payload.
uint8_t  packetId       = 0;  // Identify the current packet with an eight-bit counter.
uint8_t  chunkIndex     = 0;  // Track the zero-based position of the next slice.
uint8_t  totalChunks    = 0;  // Track the number of slices in the current packet.
bool     txInProgress   = false;  // Indicate whether a multi-frame transmission is underway.

void formatFloatOrNull(char* outBuf, size_t outSize, bool valid, float val, uint8_t decimals) {  // Convert a valid float to JSON-ready text, or write null into a bounded buffer.
  if (!valid || isnan(val) || isinf(val)) {  // Reject missing, NaN or infinite values.
    snprintf(outBuf, outSize, "null");  // Write the JSON null literal without quotes.
    return;  // Stop formatting once a missing value has been written.
  }
  String formatted = String(val, decimals);  // Format the numeric value at the requested decimal precision.
  snprintf(outBuf, outSize, "%s", formatted.c_str());  // Copy the formatted text into the output buffer without exceeding its size.
}

bool buildJsonPayload(char* buffer, size_t bufferSize) {  // Build the compact environmental JSON payload and indicate whether it fits.
  char tStr[16];  // Allocate the temperature text buffer.
  char hStr[16];  // Allocate the relative humidity text buffer.
  char pStr[16];  // Allocate the pressure text buffer.
  char gStr[20];  // Allocate the gas-resistance text buffer.
  char iaqStr[12];  // Allocate the IAQ text buffer.
  char accStr[8];  // Allocate the BSEC accuracy text buffer.
  char eco2Str[16];  // Allocate the estimated CO2-equivalent text buffer.
  char bvocStr[16];  // Allocate the estimated breath-VOC-equivalent text buffer.

  formatFloatOrNull(tStr, sizeof(tStr), hasTemp, temperature.value(), 2);  // Format temperature to two decimals only when its valid-sample flag is set.
  formatFloatOrNull(hStr, sizeof(hStr), hasHum, humidity.value(), 2);  // Format relative humidity to two decimals, or null if unavailable.
  // Arduino_BHY2 SENSOR_ID_BARO reports atmospheric pressure in hPa
  formatFloatOrNull(pStr, sizeof(pStr), hasPress, pressure.value(), 2);  // Format pressure in hPa to two decimals, or null if unavailable.
  formatFloatOrNull(gStr, sizeof(gStr), hasGas, gasResistance.value(), 1);  // Format gas resistance to one decimal, or null if unavailable.

#if ENABLE_BSEC  // Compile the following BSEC acquisition code only when enabled.
  if (hasBsec) {  // Read derived indicators only if BSEC data is currently available.
    uint16_t iaqVal  = bsec.iaq();  // Read the IAQ index from BSEC.
    uint8_t  accVal  = bsec.accuracy();  // Read the BSEC accuracy status.
    uint32_t eco2Val = bsec.co2_eq();  // Read the estimated CO2 equivalent from BSEC.
    float    bvocVal = bsec.b_voc_eq();  // Read the estimated breath VOC equivalent from BSEC.

    // Guard against uninitialized zero-frame before BSEC finishes first computation
    bool validBsecFrame = !(iaqVal == 0 && accVal == 0 && eco2Val == 0);  // Treat a simultaneous zero IAQ, accuracy and eCO2 frame as uninitialized.
    if (validBsecFrame) {  // Serialize the indicators only if the frame passes the initial-zero check.
      snprintf(iaqStr, sizeof(iaqStr), "%u", (unsigned int)iaqVal);  // Convert IAQ to unsigned decimal text.
      snprintf(accStr, sizeof(accStr), "%u", (unsigned int)accVal);  // Convert accuracy to unsigned decimal text.
      snprintf(eco2Str, sizeof(eco2Str), "%lu", (unsigned long)eco2Val);  // Convert estimated CO2 equivalent to unsigned long decimal text.
      formatFloatOrNull(bvocStr, sizeof(bvocStr), true, bvocVal, 2);  // Format the estimated breath VOC equivalent to two decimals.
    } else {  // Handle the all-zero initialization frame.
      snprintf(iaqStr, sizeof(iaqStr), "null");  // Make IAQ unavailable for an uninitialized frame.
      snprintf(accStr, sizeof(accStr), "0");  // Report accuracy zero while BSEC stabilizes.
      snprintf(eco2Str, sizeof(eco2Str), "null");  // Make eCO2 unavailable for an uninitialized frame.
      snprintf(bvocStr, sizeof(bvocStr), "null");  // Make bVOC unavailable for an uninitialized frame.
    }
  } else {  // Handle an enabled BSEC sensor with no valid current sample.
    snprintf(iaqStr, sizeof(iaqStr), "null");  // Report the missing IAQ as null.
    snprintf(accStr, sizeof(accStr), "null");  // Report the missing accuracy as null.
    snprintf(eco2Str, sizeof(eco2Str), "null");  // Report the missing eCO2 as null.
    snprintf(bvocStr, sizeof(bvocStr), "null");  // Report the missing bVOC as null.
  }
#else  // Compile this raw-only fallback when BSEC is disabled.
  snprintf(iaqStr, sizeof(iaqStr), "null");  // Send null for IAQ in raw-only mode.
  snprintf(accStr, sizeof(accStr), "null");  // Send null for accuracy in raw-only mode.
  snprintf(eco2Str, sizeof(eco2Str), "null");  // Send null for eCO2 in raw-only mode.
  snprintf(bvocStr, sizeof(bvocStr), "null");  // Send null for bVOC in raw-only mode.
#endif  // End conditional BSEC serialization.

  int written = snprintf(  // Construct the complete JSON object using bounded string formatting.
    buffer,  // Write to the output buffer supplied by the caller.
    bufferSize,  // Use its capacity as the formatting limit.
    "{\"t\":%s,\"h\":%s,\"p\":%s,\"g\":%s,\"iaq\":%s,\"acc\":%s,\"eco2\":%s,\"bvoc\":%s}",  // Use compact keys that match the Python receiver's accepted schema.
    tStr, hStr, pStr, gStr, iaqStr, accStr, eco2Str, bvocStr  // Insert the formatted measurements and indicators in key order.
  );
  return written >= 0 && (size_t)written < bufferSize;  // Return success only if formatting succeeded and did not truncate the payload.
}

void startChunkedBleTransmission() {  // Prepare one complete JSON packet for scheduled BLE chunk transmission.
  if (!buildJsonPayload(pendingJson, sizeof(pendingJson))) {  // Check whether the complete JSON fits in the pending buffer.
    Serial.println("[JSON ERROR] Payload truncated; skipped.");  // Log a truncated or failed JSON format operation.
    return;  // Skip sending the failed payload.
  }
  pendingJsonLen = strlen(pendingJson);  // Measure the length of the complete JSON, excluding its terminator.

  Serial.print("[JSON] ");  // Print a serial prefix to identify the reading.
  Serial.println(pendingJson);  // Print the complete JSON for bench verification.

#if ENABLE_BSEC  // Compile the BSEC diagnostic output only if enabled.
  Serial.print("[BSEC] dataAvailable=");  // Print a label for the BSEC availability status.
  Serial.print(hasBsec ? "true" : "false");  // Print whether a current BSEC sample is available.
  if (hasBsec) {  // Show the accuracy only if BSEC data exists.
    Serial.print(" accuracy=");  // Print the accuracy label.
    Serial.print(bsec.accuracy());  // Print the BSEC accuracy status for serial debugging.
  }
  Serial.println();  // End the BSEC diagnostic line.
#else  // Compile this diagnostic when BSEC support was disabled.
  Serial.println("[BSEC] Disabled (ENABLE_BSEC=0); sending null BSEC fields.");  // Explain in Serial Monitor why BSEC fields are null.
#endif  // End conditional BSEC diagnostics.

  totalChunks = (pendingJsonLen + BLE_CHUNK_DATA_LEN - 1) / BLE_CHUNK_DATA_LEN;  // Calculate the number of 15-byte slices using ceiling division.
  if (totalChunks == 0 || totalChunks > 15) {  // Reject empty packets or packets that exceed the four-bit chunk count.
    Serial.println("[BLE ERROR] JSON payload exceeds 15-chunk framing capacity; skipped.");  // Log that the packet cannot fit the defined framing protocol.
    txInProgress = false;  // Mark the transmitter inactive.
    return;  // Skip this packet without sending it.
  }

  packetId++;  // Advance the eight-bit packet ID for the next packet.
  chunkIndex = 0;  // Start sending at the first slice.
  txInProgress = true;  // Mark a valid packet ready for incremental transmission.
}

void serviceChunkedBleTransmission(unsigned long now) {  // Service the active BLE packet without blocking the loop.
  if (!txInProgress) {  // Check whether there is a pending packet.
    return;  // Return immediately when there is nothing to send.
  }

  BLEDevice central = BLE.central();  // Get the currently connected BLE central, if any.
  if (!central || !central.connected() || !envDataCharacteristic.subscribed()) {  // Require a connected central that has subscribed to notifications.
    txInProgress = false;  // Cancel the unfinished transfer if the receiver is unavailable.
    return;  // Exit until a new transmission can be scheduled.
  }

  if (now - lastChunkMillis < CHUNK_TX_INTERVAL_MS) {  // Check whether the 30 ms chunk interval has elapsed.
    return;  // Wait for a later loop iteration instead of blocking.
  }
  lastChunkMillis = now;  // Remember this chunk attempt time.

  uint16_t offset = (uint16_t)chunkIndex * BLE_CHUNK_DATA_LEN;  // Compute the byte offset of the current chunk.
  uint16_t remaining = pendingJsonLen - offset;  // Calculate how many JSON bytes remain.
  uint8_t sliceLen = remaining > BLE_CHUNK_DATA_LEN ? BLE_CHUNK_DATA_LEN : (uint8_t)remaining;  // Limit the current body to 15 bytes or the remaining length.

  char sliceBuf[BLE_CHUNK_DATA_LEN + 1];  // Allocate space for a chunk body plus its null terminator.
  memcpy(sliceBuf, pendingJson + offset, sliceLen);  // Copy only the current slice from the pending JSON.
  sliceBuf[sliceLen] = '\0';  // Terminate the slice as a C string.

  char frameBuf[BLE_CHUNK_MAX_LEN + 1];  // Allocate the full 20-byte frame plus a null terminator.
  snprintf(  // Format the framed BLE message within the buffer capacity.
    frameBuf,  // Use the frame output buffer.
    sizeof(frameBuf),  // Pass the full size to prevent overflow.
    "%02X%X%X:%s",  // Encode packet ID, index, total, colon and body in PPIT format.
    (unsigned int)packetId,  // Insert the two-digit hexadecimal packet ID.
    (unsigned int)chunkIndex,  // Insert the hexadecimal chunk index.
    (unsigned int)totalChunks,  // Insert the hexadecimal total-chunk count.
    sliceBuf  // Append the JSON slice after the header.
  );

  if (!envDataCharacteristic.writeValue(frameBuf)) {  // Write the frame to the characteristic and check for failure.
    txInProgress = false;  // Cancel the packet when the characteristic write fails.
    return;  // Stop this transmission attempt.
  }

  chunkIndex++;  // Advance to the next chunk index after a successful write.
  if (chunkIndex >= totalChunks) {  // Check whether all slices have been sent.
    txInProgress = false;  // Mark the transmitter inactive after the last chunk.
  }
}

void setup() {  // Run board initialization once at startup.
  Serial.begin(115200);  // Start the USB serial interface at 115200 baud.
  unsigned long serialWaitStart = millis();  // Save the start time of the serial connection wait.
  while (!Serial && (millis() - serialWaitStart < 2500)) {  // Wait briefly for USB serial, but stop after 2.5 seconds.
    ;  // Intentionally leave the bounded wait loop body empty.
  }

  Serial.println("============================================================");  // Print a separator for the startup diagnostics.
  Serial.println("Smart Air Quality & Health Monitoring Node - Nicla Sense ME");  // Print the project and board name.
  Serial.println("============================================================");  // Print the closing startup separator.

  // 1. Initialize Nicla Sense ME system & RGB LED
  if (!nicla::begin()) {  // Attempt to initialize the Nicla board system.
    Serial.println("[INIT ERROR] nicla::begin() failed!");  // Log failure of the board-system initialization.
  } else {  // Handle successful system initialization.
    Serial.println("[INIT OK] nicla::begin() succeeded.");  // Log success of the board-system initialization.
  }
  nicla::leds.begin();  // Initialize the board RGB LED API.
  nicla::leds.setColor(blue);  // Set blue as the initial LED color.

  // 2. Verify BLE UUID configuration (guards against placeholder strings)
  if (String(BLE_SERVICE_UUID).startsWith("REPLACE_WITH_") ||  // Test whether the service UUID is still a placeholder.
      String(BLE_ENV_CHAR_UUID).startsWith("REPLACE_WITH_")) {  // Also check the characteristic UUID for a placeholder.
    Serial.println("[CONFIG WARNING] Placeholder BLE UUIDs detected! Replace before connecting.");  // Warn that placeholder UUIDs must be replaced.
  } else {  // Handle the case where neither UUID starts with the placeholder prefix.
    Serial.print("[CONFIG OK] BLE Service UUID: ");  // Print a label for the configured service UUID.
    Serial.println(BLE_SERVICE_UUID);  // Print the service UUID for comparison with Python.
  }

  // 3. Initialize Bosch BHY2 hub in NICLA_STANDALONE mode so ArduinoBLE
  //    exclusively controls the ANNA-B112 BLE radio without conflict.
  bhy2Initialized = BHY2.begin(NICLA_STANDALONE);  // Initialize the BHY2 sensor hub in standalone mode.
  if (!bhy2Initialized) {  // Check whether initialization of the sensor hub failed.
    Serial.println("[INIT ERROR] BHY2.begin(NICLA_STANDALONE) failed! Sensor hub unavailable.");  // Log that the sensor hub is unavailable.
    nicla::leds.setColor(red);  // Set the LED red to indicate initialization failure.
  } else {  // Continue sensor configuration when the hub is initialized.
    Serial.println("[INIT OK] BHY2 sensor hub initialized (NICLA_STANDALONE).");  // Log successful standalone BHY2 initialization.
    bool tempOk = temperature.begin();  // Request virtual temperature sensor updates and record success.
    bool humOk = humidity.begin();  // Request virtual humidity sensor updates and record success.
    bool pressOk = pressure.begin();  // Request virtual pressure sensor updates and record success.
    bool gasOk = gasResistance.begin();  // Request virtual gas-resistance sensor updates and record success.
    Serial.print("[RAW SENSOR CONFIG] TEMP="); Serial.print(tempOk);  // Print temperature sensor configuration status.
    Serial.print(" HUM="); Serial.print(humOk);  // Print humidity sensor configuration status.
    Serial.print(" BARO="); Serial.print(pressOk);  // Print pressure sensor configuration status.
    Serial.print(" GAS="); Serial.println(gasOk);  // Print gas-resistance sensor configuration status and end the line.

#if ENABLE_BSEC  // Compile the BSEC sensor setup if enabled.
    if (bsec.begin()) {  // Request BSEC virtual sensor data and check whether setup succeeds.
      Serial.println("[INIT INFO] SensorBSEC configured; waiting for readings and calibration.");  // Log BSEC setup success and that readings/calibration are pending.
    } else {  // Handle BSEC virtual sensor setup failure.
      Serial.println("[BSEC WARNING] Sensor ID unavailable; raw fields will continue.");  // Warn that raw sensors can still operate without BSEC.
    }
#else  // Compile the disabled-BSEC alternative.
    Serial.println("[INIT INFO] BSEC disabled by ENABLE_BSEC=0.");  // Log that BSEC has been disabled by configuration.
#endif  // End conditional BSEC setup.
  }

  // 4. Initialize ArduinoBLE stack
  bleInitialized = BLE.begin();  // Start the ArduinoBLE stack and record success.
  if (!bleInitialized) {  // Check whether BLE initialization failed.
    Serial.println("[INIT ERROR] BLE.begin() failed! Halting BLE setup.");  // Log failure and stop BLE setup.
    nicla::leds.setColor(red);  // Set the red LED to indicate BLE initialization failure.
    return;  // Leave setup early; the main loop can still print serial data.
  }

  BLE.setLocalName(BLE_LOCAL_NAME);  // Set the advertised local name to NiclaAQ.
  BLE.setDeviceName(BLE_LOCAL_NAME);  // Set the device name to the same configured name.
  BLE.setAdvertisedService(airQualityService);  // Advertise the environmental data service.
  airQualityService.addCharacteristic(envDataCharacteristic);  // Attach the read/notify characteristic to its service.
  BLE.addService(airQualityService);  // Register the configured service with ArduinoBLE.

  // Notifications begin on the first scheduled sensor publish cycle in loop()
  if (!BLE.advertise()) {  // Attempt to begin advertising and check failure.
    Serial.println("[BLE ERROR] BLE.advertise() failed!");  // Log an advertising failure.
    nicla::leds.setColor(red);  // Indicate advertising failure by setting the LED red.
  } else {  // Handle successful advertising.
    Serial.print("[BLE OK] Advertising started as: ");  // Print a prefix for the advertised board name.
    Serial.println(BLE_LOCAL_NAME);  // Show the name the Python BLE scan should find.
  }
}

void loop() {  // Run the continuous sensing, BLE polling and publication loop.
  // Continuously poll sensor hub and BLE stack without blocking delays
  unsigned long now = millis();  // Read milliseconds since boot for scheduling and freshness.
  if (bhy2Initialized) {  // Poll sensors only when the BHY2 hub initialized successfully.
    BHY2.update();  // Service the sensor hub and acquire available virtual sensor events.
    if (temperature.dataAvailable()) { hasTemp = true; tempSeen = now; temperature.clearDataAvailFlag(); }  // On a new temperature event, set validity, timestamp it and clear the event flag.
    if (now - tempSeen > RAW_MAX_AGE_MS) hasTemp = false;  // Invalidate temperature when the sample is older than the raw-data limit.
    if (humidity.dataAvailable()) { hasHum = true; humSeen = now; humidity.clearDataAvailFlag(); }  // On a new humidity event, set validity, timestamp it and clear the event flag.
    if (now - humSeen > RAW_MAX_AGE_MS) hasHum = false;  // Invalidate humidity when the sample is too old.
    if (pressure.dataAvailable()) { hasPress = true; pressSeen = now; pressure.clearDataAvailFlag(); }  // On a new pressure event, set validity, timestamp it and clear the event flag.
    if (now - pressSeen > RAW_MAX_AGE_MS) hasPress = false;  // Invalidate pressure if no update arrives within the age limit.
    if (gasResistance.dataAvailable()) { hasGas = true; gasSeen = now; gasResistance.clearDataAvailFlag(); }  // On a new gas-resistance event, set validity, timestamp it and clear its event flag.
    if (now - gasSeen > RAW_MAX_AGE_MS) hasGas = false;  // Invalidate gas resistance if it has not updated recently enough.
#if ENABLE_BSEC  // Compile BSEC event polling only when enabled.
    if (bsec.dataAvailable()) { hasBsec = true; bsecSeen = now; bsec.clearDataAvailFlag(); }  // On a BSEC event, record availability and time, then clear the event flag.
    if (now - bsecSeen > BSEC_MAX_AGE_MS) hasBsec = false;  // Invalidate derived BSEC data if it exceeds the separate 30-second age limit.
#endif  // End BSEC event polling code.
  }

  if (!bleInitialized) {  // Use USB serial fallback when BLE initialization was unsuccessful.
    if (now - lastSampleMillis >= SAMPLE_PUBLISH_INTERVAL_MS) {  // Check whether it is time to publish another sample.
      lastSampleMillis = now;  // Record the scheduled publication time.
      char serialJson[JSON_BUFFER_SIZE];  // Allocate a local buffer for the serial JSON reading.
      buildJsonPayload(serialJson, sizeof(serialJson));  // Build the same compact JSON payload for the Serial Monitor.
      Serial.print("[JSON - BLE unavailable] ");  // Label the output as a BLE-unavailable serial reading.
      Serial.println(serialJson);  // Print the payload to the Serial Monitor.
    }
    return;  // Skip the BLE-specific portion of this loop iteration.
  }

  BLE.poll();  // Poll ArduinoBLE to service connection and protocol events.
  BLEDevice central = BLE.central();  // Read the current central device.
  if (!bhy2Initialized) {  // Check whether the sensor hub failed initialization.
    nicla::leds.setColor(red);  // Use red LED status for sensor-hub failure.
  } else if (central && central.connected()) {  // Check for an active central connection.
    nicla::leds.setColor(green);  // Use green LED status when the hub is ready and BLE is connected.
  } else {  // Handle the disconnected state with a ready sensor hub.
    nicla::leds.setColor(blue);  // Use blue LED status while waiting for a BLE central.
  }

  // Finish any active multi-chunk BLE transfer one chunk per interval
  serviceChunkedBleTransmission(now);  // Attempt the next chunk if a transfer is active and due.

  // Start a new reading transmission on schedule (even to Serial if BLE disconnected)
  if (!txInProgress && (now - lastSampleMillis >= SAMPLE_PUBLISH_INTERVAL_MS)) {  // Start a new sample only when no transfer is active and the interval has elapsed.
    lastSampleMillis = now;  // Update the last sample time to schedule the next interval.
    if (central && central.connected()) {  // Check whether a BLE central is currently connected.
      startChunkedBleTransmission();  // Prepare a new JSON packet for chunked BLE transmission.
    } else {  // Use serial-only output if there is no connected central.
      // Still print JSON to Serial Monitor for USB bench verification
      char serialJson[JSON_BUFFER_SIZE];  // Allocate the local serial output buffer.
      buildJsonPayload(serialJson, sizeof(serialJson));  // Build the current JSON payload for USB serial output.
      Serial.print("[JSON - No BLE Central] ");  // Label this reading as having no BLE central.
      Serial.println(serialJson);  // Print the JSON to allow sensor verification in the Serial Monitor.
    }
  }
}
