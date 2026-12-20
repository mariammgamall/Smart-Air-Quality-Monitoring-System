"""SQLite database persistence layer for the Smart Air Quality & Health Monitoring System.

Supports:
    - Safe non-destructive schema initialization and migration (preserves existing data).
    - Microsecond-precision timestamps so rapid distinct readings within the same
      second are stored separately rather than falsely discarded as duplicates.
    - Duplicate prevention on identical (timestamp, data_source) pairs.
    - SQL NULL preservation for unavailable measurements.
    - Separation of Simulation and Hardware records and CSV-compatible querying.
"""

from __future__ import annotations  # Import helpers to enable deferred evaluation of type annotations.

from contextlib import closing  # Import helpers to close database resources automatically.
from datetime import datetime  # Import helpers to work with timestamps and time intervals.
import math  # Import the module to validate finite numeric inputs.
import os  # Import the module to read environment settings or isolate test configuration.
from pathlib import Path  # Import helpers to work with portable filesystem paths.
import sqlite3  # Import the module to access the local SQLite database.
from typing import Any  # Import helpers to provide type hints.

from classification import classify_air_quality  # Import helpers to classify IAQ and validate accuracy.


DEFAULT_DB_PATH = Path(os.environ.get("AIR_QUALITY_DB_PATH", str(Path(__file__).resolve().parent / "air_quality.db")))  # Use AIR_QUALITY_DB_PATH if supplied, otherwise air_quality.db beside this file.


def _connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:  # Create a SQLite connection with row dictionary access enabled.
    """Create a SQLite connection with row dictionary access enabled."""
    conn = sqlite3.connect(str(db_path))  # Open a connection to the selected local SQLite file.
    conn.row_factory = sqlite3.Row  # Enable column-name access to query rows.
    return conn  # Return SQLite connection.


def _migrate_schema(conn: sqlite3.Connection) -> None:  # Safely apply backward-compatible schema additions without deleting data.
    """Safely apply backward-compatible schema additions without deleting data."""
    columns = {  # Collect existing database column names for a safe migration.
        row["name"]  # Extract each schema column name.
        for row in conn.execute("PRAGMA table_info(sensor_readings)").fetchall()  # Inspect the current sensor_readings table schema.
    }
    if "notes" not in columns:  # Check whether “notes” is not in columns.
        conn.execute("ALTER TABLE sensor_readings ADD COLUMN notes TEXT")  # Add the missing notes column without deleting existing records.

    conn.execute(  # Create the timestamp index if it does not exist.
        """
        CREATE INDEX IF NOT EXISTS idx_readings_timestamp
        ON sensor_readings (timestamp DESC)
        """
    )
    conn.execute(  # Create a source-and-ID index to accelerate filtered history queries.
        """
        CREATE INDEX IF NOT EXISTS idx_readings_source_id
        ON sensor_readings (data_source, id DESC)
        """
    )


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> None:  # Create the sensor_readings table and apply non-destructive migrations.
    """Create the sensor_readings table and apply non-destructive migrations."""
    with closing(_connect(db_path)) as conn:  # Open the database and ensure its connection is closed afterward.
        with conn:  # Use a transaction that commits or rolls back automatically.
            # The original SQL declares raw and derived fields, source, notes, creation time and the unique (timestamp, data_source) constraint.
            conn.execute(  # Create the readings table if absent, with nullable values and unique source/timestamp pairs.
                """
                CREATE TABLE IF NOT EXISTS sensor_readings (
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
                    notes TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    UNIQUE (timestamp, data_source)
                )
                """
            )
            _migrate_schema(conn)  # Apply safe database schema changes.


def _to_float_or_none(value: Any) -> float | None:  # Safely convert a value to finite float, else None (stored as SQL NULL).
    """Safely convert a value to finite float, else None (stored as SQL NULL)."""
    if value is None or isinstance(value, (bool, str)):  # Reject missing values, Booleans and numeric-looking strings.
        return None  # Return None to indicate no usable result.
    if not isinstance(value, (int, float)):  # Reject input that is not a numeric integer or float.
        return None  # Return None to indicate no usable result.
    try:  # Attempt the operation and handle failures below.
        num = float(value)  # Convert to a decimal number from value; store as num.
    except (OverflowError, ValueError):  # Handle (OverflowError, ValueError) using the following failure path.
        return None  # Return None to indicate no usable result.
    return num if math.isfinite(num) else None  # Return the numeric value only when finite; otherwise None.


def _to_int_or_none(value: Any) -> int | None:  # Safely convert a strict integer to int, else None (stored as SQL NULL).
    """Safely convert a strict integer to int, else None (stored as SQL NULL)."""
    if value is None or isinstance(value, bool):  # Reject missing data and Boolean values rather than converting them to numbers.
        return None  # Return None to indicate no usable result.
    if not isinstance(value, int):  # Require a genuine integer instead of truncating a float.
        return None  # Return None to indicate no usable result.
    return value  # Return value.


def _normalize_timestamp(raw_ts: Any) -> str | None:  # Normalize an ISO timestamp string, preserving sub-second precision.
    """Normalize an ISO timestamp string, preserving sub-second precision."""
    if raw_ts is None:  # Check whether incoming timestamp is None.
        return None  # Return None to indicate no usable result.
    ts_str = str(raw_ts).strip()  # Trim surrounding whitespace from str(raw_ts); store as trimmed timestamp string.
    if not ts_str:  # Check whether not trimmed timestamp string.
        return None  # Return None to indicate no usable result.
    try:  # Attempt the operation and handle failures below.
        parsed = datetime.fromisoformat(ts_str)  # Parse the ISO timestamp; store as parsed.
        return parsed.isoformat(timespec="microseconds")  # Return the result: format datetime as ISO text.
    except ValueError:  # Handle ValueError using the following failure path.
        return None  # Return None to indicate no usable result.


def insert_reading(  # Insert a sensor reading into SQLite, skipping duplicate (timestamp, data_source).
    reading: dict[str, Any],  # Accept sensor reading as a parameter.
    classification: str | None = None,  # Accept project air-quality category as a parameter.
    db_path: str | Path = DEFAULT_DB_PATH,  # Accept database file path as a parameter.
) -> bool:  # Complete the function signature and specify its return type.
    """Insert a sensor reading into SQLite, skipping duplicate (timestamp, data_source).

    Args:
        reading: Sensor reading dictionary matching the unified schema.
        classification: Optional precomputed classification label.
        db_path: Path to the SQLite database file.

    Returns:
        True if a new row was inserted, False if skipped as duplicate or invalid.
    """
    if not isinstance(reading, dict):  # Reject anything other than a reading dictionary.
        return False  # Return False because no database row was inserted.

    timestamp = _normalize_timestamp(reading.get("timestamp"))  # Normalize the acquisition timestamp before writing a record.
    if not timestamp:  # Do not store readings with invalid or missing timestamps.
        return False  # Return False because an invalid timestamp cannot identify a reading.

    init_db(db_path)  # Initialize and migrate the SQLite database.

    label = classification  # Set label to project air-quality category.
    if not label:  # Check whether the caller omitted a classification.
        label = classify_air_quality(reading)["classification"]  # Calculate the classification if the caller supplied no label.

    data_source = str(reading.get("data_source") or "Unknown")  # Preserve the source label and use Unknown only when none was provided.
    notes = str(reading["notes"]) if reading.get("notes") is not None else None  # Preserve optional notes as text or store NULL when absent.

    with closing(_connect(db_path)) as conn:  # Ensure automatic resource cleanup for open a row-aware SQLite connection for this block as SQLite connection.
        with conn:  # Wrap the database write in a transaction for automatic commit or rollback.
            cursor = conn.execute(  # Execute the parameterized INSERT or DELETE statement.
                # The SQL string and its placeholders remain untouched; the tuple below supplies the values in order.
                """
                INSERT OR IGNORE INTO sensor_readings (
                    timestamp,
                    temperature_c,
                    humidity_pct,
                    pressure_hpa,
                    gas_resistance_ohms,
                    iaq,
                    iaq_accuracy,
                    eco2_ppm,
                    bvoc_ppm,
                    classification,
                    data_source,
                    notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (  # Bind the twelve values to the corresponding SQL placeholders.
                    timestamp,  # Acquisition timestamp.
                    _to_float_or_none(reading.get("temperature_c")),  # Convert a valid number or preserve missing data as None for read temperature (°C) from sensor reading if present.
                    _to_float_or_none(reading.get("humidity_pct")),  # Bind relative humidity, preserving missing data as SQL NULL.
                    _to_float_or_none(reading.get("pressure_hpa")),  # Bind atmospheric pressure, preserving missing data as SQL NULL.
                    _to_float_or_none(reading.get("gas_resistance_ohms")),  # Bind gas resistance, preserving missing data as SQL NULL.
                    _to_float_or_none(reading.get("iaq")),  # Bind IAQ, preserving missing data as SQL NULL.
                    _to_int_or_none(reading.get("iaq_accuracy")),  # Bind accuracy as an integer or SQL NULL.
                    _to_float_or_none(reading.get("eco2_ppm")),  # Bind estimated CO2 equivalent or SQL NULL.
                    _to_float_or_none(reading.get("bvoc_ppm")),  # Bind estimated breath VOC equivalent or SQL NULL.
                    str(label),  # Convert to text from label.
                    data_source,  # Reading source.
                    notes,  # Explanatory notes.
                ),
            )
            return cursor.rowcount > 0  # Return whether SQLite actually inserted a new row.


def get_recent_readings(  # Retrieve the most recent readings ordered chronologically (oldest -> newest).
    limit: int = 100,  # Accept record limit as a parameter.
    data_source: str | None = None,  # Accept reading source as a parameter.
    db_path: str | Path = DEFAULT_DB_PATH,  # Accept database file path as a parameter.
) -> list[dict[str, Any]]:  # Complete the function signature and specify its return type.
    """Retrieve the most recent readings ordered chronologically (oldest -> newest)."""
    init_db(db_path)  # Initialize and migrate the SQLite database.
    safe_limit = max(1, int(limit))  # Clamp the query limit to at least one row.

    query = "SELECT * FROM sensor_readings"  # Set query to “SELECT * FROM sensor_readings”.
    params: list[Any] = []  # Initialize SQL parameter values as an empty list.
    if data_source in ("Simulation", "Hardware"):  # Check whether reading source is in tuple of “Simulation”, “Hardware”.
        query += " WHERE data_source = ?"  # Restrict the SQL query to the selected source using a placeholder.
        params.append(data_source)  # Add reading source to SQL parameter values.
    query += " ORDER BY id DESC LIMIT ?"  # Retrieve the latest records first and enforce the requested limit.
    params.append(safe_limit)  # Add positive record limit to SQL parameter values.

    with closing(_connect(db_path)) as conn:  # Ensure automatic resource cleanup for open a row-aware SQLite connection for this block as SQLite connection.
        rows = conn.execute(query, params).fetchall()  # Execute the parameterized query and collect all selected rows.

    return [dict(row) for row in reversed(rows)]  # Return rows as dictionaries ordered oldest to newest for time-series plots.


def get_historical_readings(  # Retrieve historical readings ordered newest-first for table inspection.
    start_time: str | None = None,  # Accept inclusive start timestamp as a parameter.
    end_time: str | None = None,  # Accept inclusive end timestamp as a parameter.
    data_source: str | None = None,  # Accept reading source as a parameter.
    limit: int = 1000,  # Accept record limit as a parameter.
    db_path: str | Path = DEFAULT_DB_PATH,  # Accept database file path as a parameter.
) -> list[dict[str, Any]]:  # Complete the function signature and specify its return type.
    """Retrieve historical readings ordered newest-first for table inspection."""
    init_db(db_path)  # Initialize and migrate the SQLite database.
    safe_limit = max(1, int(limit))  # Clamp the query limit to at least one row.

    clauses: list[str] = []  # Initialize SQL filter conditions as an empty list.
    params: list[Any] = []  # Initialize SQL parameter values as an empty list.

    if start_time:  # Check whether inclusive start timestamp.
        clauses.append("timestamp >= ?")  # Add timestamp >= ? to SQL filter conditions.
        params.append(start_time)  # Add inclusive start timestamp to SQL parameter values.
    if end_time:  # Check whether inclusive end timestamp.
        clauses.append("timestamp <= ?")  # Add timestamp <= ? to SQL filter conditions.
        params.append(end_time)  # Add inclusive end timestamp to SQL parameter values.
    if data_source in ("Simulation", "Hardware"):  # Check whether reading source is in tuple of “Simulation”, “Hardware”.
        clauses.append("data_source = ?")  # Add data_source = ? to SQL filter conditions.
        params.append(data_source)  # Add reading source to SQL parameter values.

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""  # Combine optional filter conditions with AND only when filters exist.
    query = f"SELECT * FROM sensor_readings {where_sql} ORDER BY id DESC LIMIT ?"  # Format query using the interpolated values.
    params.append(safe_limit)  # Add positive record limit to SQL parameter values.

    with closing(_connect(db_path)) as conn:  # Ensure automatic resource cleanup for open a row-aware SQLite connection for this block as SQLite connection.
        rows = conn.execute(query, params).fetchall()  # Execute the parameterized query and collect all selected rows.

    return [dict(row) for row in rows]  # Convert SQLite rows to dictionaries without changing newest-first order.


def clear_readings(  # Delete stored readings (optionally filtered by data_source). Returns deleted count.
    data_source: str | None = None,  # Accept reading source as a parameter.
    db_path: str | Path = DEFAULT_DB_PATH,  # Accept database file path as a parameter.
) -> int:  # Complete the function signature and specify its return type.
    """Delete stored readings (optionally filtered by data_source). Returns deleted count."""
    init_db(db_path)  # Initialize and migrate the SQLite database.
    with closing(_connect(db_path)) as conn:  # Ensure automatic resource cleanup for open a row-aware SQLite connection for this block as SQLite connection.
        with conn:  # Use a transaction that commits or rolls back automatically.
            if data_source in ("Simulation", "Hardware"):  # Check whether reading source is in tuple of “Simulation”, “Hardware”.
                cursor = conn.execute(  # Execute the parameterized INSERT or DELETE statement.
                    "DELETE FROM sensor_readings WHERE data_source = ?",  # Supply “DELETE FROM sensor_readings WHERE…”.
                    (data_source,),  # Tuple of reading source.
                )
            else:  # Otherwise, use the alternative branch.
                cursor = conn.execute("DELETE FROM sensor_readings")  # Execute the SQL statement on “DELETE FROM sensor_readings”; store as SQL result cursor.
            return cursor.rowcount  # Return rowcount.
