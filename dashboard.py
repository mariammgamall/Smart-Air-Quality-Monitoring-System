"""Streamlit web dashboard for the Smart Air Quality & Health Monitoring System.

Supports two explicit operating modes:
    1. Simulation Mode: Generates smooth, synthetic indoor readings locally via
       ``simulator.py`` (no BLE or physical Nicla Sense ME hardware required).
    2. Hardware Mode (BLE): Receives live readings from an Arduino Nicla Sense
       ME over Bluetooth Low Energy via ``bluetooth_receiver.py``.

Theme Architecture:
    Uses Streamlit's native theme selector (three-dot menu -> Settings -> Theme:
    System / Light / Dark) as the single source of truth via ``st.context.theme``,
    CSS ``light-dark()`` paired with Streamlit's live ``color-scheme``, and
    Plotly templates and modebar colors selected from that active theme.

Refresh Architecture:
    - Live monitoring (header, status, alerts, metric cards, recommendations)
      runs inside a ``@st.fragment(run_every=...)`` block so live metrics can
      update automatically without blocking with ``time.sleep()``.
    - Interactive Plotly charts and historical records render in a separate
      ``@st.fragment`` without ``run_every``, paired with a **Refresh Charts**
      button. This prevents frequent rerenders from interrupting Plotly zoom,
      pan, autoscale, reset axes, fullscreen, and PNG export interactions.
"""

from __future__ import annotations  # Import helpers to enable deferred evaluation of type annotations.

from datetime import datetime, timedelta  # Import helpers to work with timestamps and time intervals.
import html  # Import the module to escape dynamic text before inserting into HTML.
import math  # Import the module to validate finite numeric inputs.
import time  # Import the module to measure elapsed time without wall-clock jumps.
from typing import Any  # Import helpers to provide type hints.

import pandas as pd  # Import the module to work with tabular data and CSV.
import plotly.graph_objects as go  # Import the module to build interactive time-series charts.
import streamlit as st  # Import the module to build and test the dashboard.

from bluetooth_receiver import (  # Import helpers to configure and receive BLE data.
    BLEAK_AVAILABLE,  # Import Bleak availability flag for use in this module.
    BLE_ENV_CHAR_UUID,  # Import shared BLE data characteristic UUID for use in this module.
    BLE_SERVICE_UUID,  # Import shared BLE service UUID for use in this module.
    DEFAULT_DEVICE_NAME,  # Import advertised device name for use in this module.
    NiclaBLEReceiver,  # Import NiclaBLEReceiver for use in this module.
    is_ble_configured,  # Import is ble configured for use in this module.
    scan_devices_sync,  # Import scan devices sync for use in this module.
)
from classification import classify_air_quality  # Import helpers to classify IAQ and validate accuracy.
from database import (  # Import helpers to persist and retrieve source-labelled readings.
    DEFAULT_DB_PATH,  # Import default database path for use in this module.
    clear_readings,  # Import clear readings for use in this module.
    get_historical_readings,  # Import get historical readings for use in this module.
    get_recent_readings,  # Import get recent readings for use in this module.
    init_db,  # Import init db for use in this module.
    insert_reading,  # Import insert reading for use in this module.
)
from recommendations import (  # Import helpers to generate environmental alerts and guidance.
    DEFAULT_TEMP_MAX_C,  # Import default upper temperature limit (°C) for use in this module.
    DEFAULT_TEMP_MIN_C,  # Import default lower temperature limit (°C) for use in this module.
    generate_recommendations,  # Import generate recommendations for use in this module.
)
from simulator import SensorSimulator  # Import helpers to generate synthetic environmental data.


DEFAULT_STALE_TIMEOUT_SEC = 10.0  # Set default live-packet timeout (seconds) to 10.0.

PLOTLY_CONFIG: dict[str, Any] = {  # Build Plotly interaction settings from the specified fields.
    "displayModeBar": True,  # Set Plotly toolbar visibility to True.
    "responsive": True,  # Set responsive resize flag to True.
    "displaylogo": False,  # Set Plotly logo visibility to False.
}

HISTORY_DISPLAY_COLUMNS: list[str] = [  # Define ordered history and CSV columns using the listed values.
    "timestamp",  # Display the acquisition timestamp first.
    "data_source",  # Include provenance: Simulation or Hardware.
    "classification",  # Include the simplified project IAQ category.
    "iaq",  # Include the IAQ index.
    "iaq_accuracy",  # Include the BSEC accuracy level.
    "temperature_c",  # Include temperature in degrees Celsius.
    "humidity_pct",  # Include relative humidity as a percentage.
    "pressure_hpa",  # Include barometric pressure in hPa.
    "gas_resistance_ohms",  # Include gas resistance in ohms.
    "eco2_ppm",  # Include the estimated CO2 equivalent.
    "bvoc_ppm",  # Include the estimated breath VOC equivalent.
]


def format_metric(value: Any, decimals: int = 1, suffix: str = "") -> str:  # Format a numeric measurement or return 'N/A' when unavailable.
    """Format a numeric measurement or return 'N/A' when unavailable."""
    if value is None or isinstance(value, bool):  # Reject missing data and Boolean values rather than converting them to numbers.
        return "N/A"  # Return “N/A”.
    try:  # Attempt the operation and handle failures below.
        num = float(value)  # Convert to a decimal number from value; store as num.
    except (TypeError, ValueError):  # Handle (TypeError, ValueError) using the following failure path.
        return "N/A"  # Return “N/A”.
    if not math.isfinite(num):  # Check whether not test whether the value is finite:.
        return "N/A"  # Return “N/A”.
    if decimals == 0:  # Check whether decimals equals 0.
        return f"{num:,.0f}{suffix}"  # Return format text with the current values.
    return f"{num:,.{decimals}f}{suffix}"  # Return format text with the current values.


def _get_context_theme_type() -> str | None:  # Read Streamlit's active native theme type ('light', 'dark', or None).
    """Read Streamlit's active native theme type ('light', 'dark', or None)."""
    try:  # Attempt the operation and handle failures below.
        theme_type = getattr(st.context.theme, "type", None)  # Read an attribute with a fallback from theme; store as theme type.
    except Exception:  # Handle Exception using the following failure path.
        return None  # Return None to indicate no usable result.
    if isinstance(theme_type, str) and theme_type.lower() in ("light", "dark"):  # Check whether theme type is of type str and convert to lowercase theme type is in tuple of “light”, “dark”.
        return theme_type.lower()  # Return the result: convert to lowercase theme type.
    return None  # Return None to indicate no usable result.


def resolve_effective_theme(context_theme_type: str | None = None) -> str:  # Resolve Streamlit's native theme context to 'light' or 'dark'.
    """Resolve Streamlit's native theme context to 'light' or 'dark'."""
    if isinstance(context_theme_type, str) and context_theme_type.lower() == "dark":  # Check whether native Streamlit theme is of type str and convert to lowercase native Streamlit theme equals “dark”.
        return "dark"  # Return “dark”.
    return "light"  # Return “light”.


def evaluate_hardware_freshness(  # Evaluate BLE connection state and whether hardware data is live or stale.
    rx_status: dict[str, Any] | None,  # Accept receiver status as a parameter.
    last_known_reading: dict[str, Any] | None,  # Accept last known reading as a parameter.
    stale_timeout_sec: float = DEFAULT_STALE_TIMEOUT_SEC,  # Accept maximum live packet age (seconds) as a parameter.
    now_monotonic: float | None = None,  # Accept optional monotonic time override as a parameter.
) -> dict[str, Any]:  # Complete the function signature and specify its return type.
    """Evaluate BLE connection state and whether hardware data is live or stale.

    Distinguishes four states explicitly:
        - ``connected_live``  : Connected and received a packet within ``stale_timeout_sec``
        - ``connected_stale`` : Connected, but no packet yet or older than ``stale_timeout_sec``
        - ``connecting``      : Actively scanning, connecting, or retrying
        - ``disconnected``    : Receiver stopped or disconnected
    """
    status = rx_status or {}  # Set status information to receiver status or a dictionary of.
    conn_state = str(status.get("connection_state") or "disconnected")  # Convert to text; store as connection state.
    is_connected = bool(status.get("connected"))  # Convert to a Boolean flag; store as connection flag.
    last_pkt_mono = status.get("last_packet_monotonic")  # Read monotonic last-packet time from status information if present; store as monotonic time of last packet.
    last_pkt_time = status.get("last_packet_time")  # Read last-packet timestamp from status information if present; store as timestamp of last packet.
    last_error = status.get("last_error")  # Read most recent error from status information if present; store as most recent error.
    now = time.monotonic() if now_monotonic is None else float(now_monotonic)  # Select now according to the stated condition.

    age_sec: float | None = None  # Clear or initialize packet age in seconds as unavailable (None).
    if last_pkt_mono is not None:  # Check whether monotonic time of last packet is not None.
        age_sec = max(0.0, now - float(last_pkt_mono))  # Calculate a nonnegative age for the last received BLE packet.

    if is_connected:  # Check whether connection flag.
        if last_known_reading is not None and age_sec is not None and age_sec <= stale_timeout_sec:  # Mark hardware data live only if a reading exists and its packet is recent.
            return {  # Return the structured result with the following fields.
                "hardware_state": "connected_live",  # Set hardware status code to “connected_live”.
                "status_label": "Connected (Receiving Data)",  # Set readable connection status to “Connected (Receiving Data)”.
                "is_live": True,  # Set live status flag to True.
                "is_stale": False,  # Set stale status flag to False.
                "age_sec": age_sec,  # Include the current packet age in seconds in the result.
                "last_received_time": last_pkt_time,  # Set time of latest packet to timestamp of last packet.
                "banner_message": (  # Construct the live status banner with packet age and optional MTU.
                    f"Receiving live BLE data (last packet {age_sec:.1f}s ago"  # Format the displayed text using current values.
                    + (f", MTU {status['negotiated_mtu']}" if status.get("negotiated_mtu") else "")  # Add MTU to the message only if the receiver reports it.
                    + ")."  # Close the status message.
                ),
            }

        stale_detail = (  # Select stale detail according to the stated condition.
            f"Last packet received {age_sec:.1f}s ago (exceeds {stale_timeout_sec:.0f}s threshold)."  # Format the displayed text using current values.
            if age_sec is not None  # Packet age in seconds is not None.
            else "Connected to Nicla Sense ME, waiting for first complete BLE packet."  # Explain that the connected receiver is still waiting for data.
        )
        return {  # Return the structured result with the following fields.
            "hardware_state": "connected_stale",  # Set hardware status code to “connected_stale”.
            "status_label": "Connected (No Recent Data)",  # Set readable connection status to “Connected (No Recent Data)”.
            "is_live": False,  # Set live status flag to False.
            "is_stale": True,  # Set stale status flag to True.
            "age_sec": age_sec,  # Include the current packet age in seconds in the result.
            "last_received_time": last_pkt_time,  # Set time of latest packet to timestamp of last packet.
            "banner_message": stale_detail,  # Set connection banner text to stale detail.
        }

    if conn_state == "connecting" or status.get("running"):  # Check whether connection state equals “connecting” or read worker running flag from status information if present.
        detail = status.get("status_message") or "Connecting to Nicla Sense ME..."  # Set detail to read status text from status information if present or “Connecting to Nicla Sense ME...”.
        if last_error:  # Check whether most recent error.
            detail = f"{detail} ({last_error})"  # Format detail using the interpolated values.
        return {  # Return the structured result with the following fields.
            "hardware_state": "connecting",  # Set hardware status code to “connecting”.
            "status_label": "Connecting",  # Set readable connection status to “Connecting”.
            "is_live": False,  # Set live status flag to False.
            "is_stale": last_known_reading is not None,  # Provide stale status flag using last known reading is not None.
            "age_sec": age_sec,  # Include the current packet age in seconds in the result.
            "last_received_time": last_pkt_time,  # Set time of latest packet to timestamp of last packet.
            "banner_message": detail,  # Set connection banner text to detail.
        }

    disconnect_msg = status.get("status_message") or "BLE Disconnected"  # Set disconnect msg to read status text from status information if present or “BLE Disconnected”.
    if last_error:  # Check whether most recent error.
        disconnect_msg = f"{disconnect_msg} ({last_error})"  # Format disconnect msg using the interpolated values.
    return {  # Return the structured result with the following fields.
        "hardware_state": "disconnected",  # Set hardware status code to “disconnected”.
        "status_label": "Disconnected",  # Set readable connection status to “Disconnected”.
        "is_live": False,  # Set live status flag to False.
        "is_stale": last_known_reading is not None,  # Provide stale status flag using last known reading is not None.
        "age_sec": age_sec,  # Include the current packet age in seconds in the result.
        "last_received_time": last_pkt_time,  # Set time of latest packet to timestamp of last packet.
        "banner_message": disconnect_msg,  # Set connection banner text to disconnect msg.
    }


def resolve_mode_transition(  # Ensure mode transitions never leak Simulation data into Hardware or vice versa.
    prev_mode: str,  # Accept previous mode as a parameter.
    new_mode: str,  # Accept new mode as a parameter.
    latest_reading: dict[str, Any] | None,  # Accept latest sensor reading as a parameter.
) -> dict[str, Any] | None:  # Complete the function signature and specify its return type.
    """Ensure mode transitions never leak Simulation data into Hardware or vice versa."""
    if prev_mode == new_mode or latest_reading is None:  # Keep the existing value if the mode is unchanged or there is no reading.
        return latest_reading  # Return latest sensor reading.
    if new_mode == "Hardware" and latest_reading.get("is_simulated"):  # Discard simulated readings before switching into hardware mode.
        return None  # Return None to indicate no usable result.
    if new_mode == "Simulation" and not latest_reading.get("is_simulated"):  # Discard hardware readings before switching into simulation mode.
        return None  # Return None to indicate no usable result.
    return latest_reading  # Return latest sensor reading.


def build_history_csv_bytes(rows: list[dict[str, Any]]) -> bytes:  # Serialize historical reading rows to UTF-8 CSV bytes for download.
    """Serialize historical reading rows to UTF-8 CSV bytes for download."""
    if not rows:  # Check whether not rows.
        return b""  # Return b''.
    df = pd.DataFrame(rows)  # Build a pandas table from rows; store as pandas table.
    cols = [col for col in HISTORY_DISPLAY_COLUMNS if col in df.columns]  # Set available export columns to collect col from ordered history and CSV columns that satisfy the filter.
    return df[cols].to_csv(index=False).encode("utf-8")  # Return the result: encode as bytes “utf-8”.


def _hex_to_rgba(hex_color: str, alpha: float) -> str:  # Convert a #RRGGBB hex color into an rgba(...) string for Plotly fills.
    """Convert a #RRGGBB hex color into an rgba(...) string for Plotly fills."""
    cleaned = hex_color.lstrip("#")  # Strip leading characters from hex color; store as cleaned text.
    if len(cleaned) != 6:  # Check whether count items in cleaned text differs from 6.
        return f"rgba(13, 148, 136, {alpha})"  # Return format text with the current values.
    r = int(cleaned[0:2], 16)  # Convert to an integer from cleaned[0:2]; store as reading.
    g = int(cleaned[2:4], 16)  # Convert to an integer from cleaned[2:4]; store as g.
    b = int(cleaned[4:6], 16)  # Convert to an integer from cleaned[4:6]; store as b.
    return f"rgba({r}, {g}, {b}, {alpha})"  # Return format text with the current values.


def build_line_chart(  # Create a responsive Plotly time-series chart synchronized with Streamlit's native theme.
    df: pd.DataFrame,  # Accept pandas table as a parameter.
    y_col: str,  # Accept measurement column as a parameter.
    title: str,  # Accept title as a parameter.
    y_label: str,  # Accept vertical-axis label as a parameter.
    line_color: str,  # Accept line color as a parameter.
    theme_mode: str | None = None,  # Accept chart theme as a parameter.
) -> go.Figure:  # Complete the function signature and specify its return type.
    """Create a responsive Plotly time-series chart synchronized with Streamlit's native theme.

    Uses transparent paper/plot backgrounds so the chart shares its outer card
    surface without creating nested boxes.
    """
    fig = go.Figure()  # Create an empty Plotly figure; store as Plotly figure.

    if not df.empty and y_col in df.columns and "timestamp" in df.columns:  # Check whether not empty and measurement column is in columns and “timestamp” is in columns.
        valid_df = df.dropna(subset=[y_col]).copy()  # Copy only rows with an available value for the selected measurement.
        if not valid_df.empty:  # Plot the trace only when at least one valid measurement remains.
            parsed_ts = pd.to_datetime(  # Parse ISO timestamps for a consistent chart time axis.
                valid_df["timestamp"], format="ISO8601", errors="coerce"  # Set date/time format to “ISO8601”.
            )
            x_values = parsed_ts.where(parsed_ts.notna(), valid_df["timestamp"])  # Use parsed times where valid and preserve original timestamp text otherwise.
            fig.add_trace(  # Add a line and marker trace to the Plotly figure.
                go.Scatter(  # Create the Plotly line/marker trace.
                    x=x_values,  # Set horizontal-axis values to chart timestamps.
                    y=valid_df[y_col],  # Set vertical-axis values to valid_df[y_col].
                    mode="lines+markers",  # Set plot line and marker mode to “lines+markers”.
                    name=y_label,  # Set display or thread name to vertical-axis label.
                    line={"color": line_color, "width": 2.4},  # Set the trace color and line width.
                    marker={"size": 5, "color": line_color},  # Set marker sizing and color to match the line.
                    fill="tozeroy",  # Set fill area under the line to “tozeroy”.
                    fillcolor=_hex_to_rgba(line_color, 0.10),  # Set area fill color to convert a hex color to translucent RGBA.
                    hovertemplate="%{x|%Y-%m-%d %H:%M:%S}<br><b>%{y}</b> "  # Set hover tooltip format to “%{x|%Y-%m-%d %H:%M:%S}<br><b>%{y}</b>” plus vertical-axis label plus “<extra></extra>”.
                    + y_label  # Vertical-axis label.
                    + "<extra></extra>",  # Remove the extra trace-name box from the hover tooltip.
                )
            )

    layout_kwargs: dict[str, Any] = {  # Collect title, axes, dimensions, toolbar and background settings.
        "title": {  # Configure title appearance.
            "text": f"<b>{html.escape(title)}</b>",  # Provide text using format text with the current values.
            "font": {  # Configure font appearance.
                "size": 15,  # Set size to 15.
                "family": "Inter, Segoe UI, sans-serif",  # Set family to “Inter, Segoe UI, sans-serif”.
            },
            "x": 0.01,  # Set x to 0.01.
            "xanchor": "left",  # Set xanchor to “left”.
            "y": 0.84,  # Set y to 0.84.
            "yanchor": "top",  # Set yanchor to “top”.
        },
        "xaxis": {  # Configure xaxis appearance.
            "title": {"text": "Time", "font": {"size": 12}},  # Configure title appearance.
            "tickfont": {"size": 11},  # Group the configuration for tickfont.
            "nticks": 5,  # Set nticks to 5.
            "tickangle": -20,  # Provide tickangle using negative 20.
            "automargin": True,  # Set automargin to True.
        },
        "yaxis": {  # Configure yaxis appearance.
            "title": {"text": y_label, "font": {"size": 12}},  # Configure title appearance.
            "tickfont": {"size": 11},  # Group the configuration for tickfont.
            "automargin": True,  # Set automargin to True.
        },
        "autosize": True,  # Set autosize to True.
        "height": 350,  # Set height to 350.
        "margin": {"l": 46, "r": 14, "t": 92, "b": 48},  # Reserve pixel margins for axes, title and toolbar.
        "modebar": {  # Configure modebar appearance.
            "bgcolor": (  # Provide bgcolor using “rgba(17, 25, 44, 0.92)” if chart theme equals “dark”; otherwise “rgba(248, 250, 252, 0.96)”.
                "rgba(17, 25, 44, 0.92)"  # Supply “rgba(17, 25, 44, 0.92)” if chart theme equals “dark”; otherwise “rgba(248, 250, 252, 0.96)”.
                if theme_mode == "dark"  # Chart theme equals “dark”.
                else "rgba(248, 250, 252, 0.96)"  # Supply “rgba(248, 250, 252, 0.96)”.
            ),
            "color": "#94A3B8" if theme_mode == "dark" else "#475569",  # Provide color using “#94A3B8” if chart theme equals “dark”; otherwise “#475569”.
            "activecolor": "#5EEAD4" if theme_mode == "dark" else "#0D9488",  # Provide activecolor using “#5EEAD4” if chart theme equals “dark”; otherwise “#0D9488”.
        },
        "paper_bgcolor": "rgba(0,0,0,0)",  # Set paper bgcolor to “rgba(0,0,0,0)”.
        "plot_bgcolor": "rgba(0,0,0,0)",  # Set plot bgcolor to “rgba(0,0,0,0)”.
        "hovermode": "x unified",  # Set hovermode to “x unified”.
        "showlegend": False,  # Set showlegend to False.
    }

    layout_kwargs["template"] = "plotly_dark" if theme_mode == "dark" else "plotly_white"  # Select a Plotly template matching the native Streamlit theme.

    fig.update_layout(**layout_kwargs)  # Apply the figure layout settings.
    return fig  # Return Plotly figure.


def _inject_responsive_css(context_theme_type: str | None = None) -> None:  # Inject CSS synchronized to Streamlit's native theme and fixed-width mobile layout.
    """Inject CSS synchronized to Streamlit's native theme and fixed-width mobile layout.

    Uses ``light-dark(light, dark)`` tied to Streamlit's live ``color-scheme``
    (updated instantaneously by Streamlit's three-dot Settings menu) with a
    fallback derived from ``st.context.theme.type`` for older engines.
    """
    is_dark_fallback = context_theme_type == "dark"  # Set dark-theme fallback flag to native Streamlit theme equals “dark”.

    def _var(name: str, light_val: str, dark_val: str) -> str:  # Define var.
        fallback = dark_val if is_dark_fallback else light_val  # Set fallback to dark val if dark-theme fallback flag; otherwise light val.
        return f"{name}: {fallback}; {name}: light-dark({light_val}, {dark_val});"  # Return format text with the current values.

    vars_css = "\n".join(  # Join items using the separator; store as CSS theme variables.
        [  # Gather the light and dark design variables into one list.
            _var("--sam-bg-main", "#F5F7FB", "#0B1120"),  # Define light and dark CSS values for “--sam-bg-main”.
            _var("--sam-bg-sidebar", "#FFFFFF", "#070C17"),  # Define light and dark CSS values for “--sam-bg-sidebar”.
            _var("--sam-bg-header-bar", "rgba(245, 247, 251, 0.94)", "rgba(11, 17, 32, 0.92)"),  # Define light and dark CSS values for “--sam-bg-header-bar”.
            _var("--sam-bg-card", "#FFFFFF", "#11192C"),  # Define light and dark CSS values for “--sam-bg-card”.
            _var("--sam-bg-secondary", "#F8FAFC", "#0D1424"),  # Define light and dark CSS values for “--sam-bg-secondary”.
            _var("--sam-bg-input", "#FFFFFF", "#0D1424"),  # Define light and dark CSS values for “--sam-bg-input”.
            _var("--sam-bg-button", "#FFFFFF", "#16223A"),  # Define light and dark CSS values for “--sam-bg-button”.
            _var("--sam-bg-button-hover", "#F0FDFA", "rgba(20, 184, 166, 0.18)"),  # Define light and dark CSS values for “--sam-bg-button-hover”.
            _var("--sam-text-primary", "#172033", "#F1F5F9"),  # Define light and dark CSS values for “--sam-text-primary”.
            _var("--sam-text-body", "#334155", "#CBD5E1"),  # Define light and dark CSS values for “--sam-text-body”.
            _var("--sam-text-muted", "#64748B", "#94A3B8"),  # Define light and dark CSS values for “--sam-text-muted”.
            _var("--sam-border", "#E2E8F0", "rgba(148, 163, 184, 0.20)"),  # Define light and dark CSS values for “--sam-border”.
            _var("--sam-border-strong", "#CBD5E1", "rgba(148, 163, 184, 0.32)"),  # Define light and dark CSS values for “--sam-border-strong”.
            _var("--sam-teal", "#0D9488", "#14B8A6"),  # Define light and dark CSS values for “--sam-teal”.
            _var("--sam-teal-soft", "#F0FDFA", "rgba(20, 184, 166, 0.14)"),  # Define light and dark CSS values for “--sam-teal-soft”.
            _var("--sam-teal-border", "#99F6E4", "rgba(20, 184, 166, 0.42)"),  # Define light and dark CSS values for “--sam-teal-border”.
            _var("--sam-teal-text", "#0F766E", "#5EEAD4"),  # Define light and dark CSS values for “--sam-teal-text”.
            _var("--sam-emerald", "#10B981", "#10B981"),  # Define light and dark CSS values for “--sam-emerald”.
            _var("--sam-emerald-soft", "#ECFDF5", "rgba(16, 185, 129, 0.14)"),  # Define light and dark CSS values for “--sam-emerald-soft”.
            _var("--sam-emerald-border", "#A7F3D0", "rgba(16, 185, 129, 0.42)"),  # Define light and dark CSS values for “--sam-emerald-border”.
            _var("--sam-emerald-text", "#047857", "#6EE7B7"),  # Define light and dark CSS values for “--sam-emerald-text”.
            _var("--sam-amber-soft", "#FFFBEB", "rgba(245, 158, 11, 0.14)"),  # Define light and dark CSS values for “--sam-amber-soft”.
            _var("--sam-amber-border", "#FDE68A", "rgba(245, 158, 11, 0.42)"),  # Define light and dark CSS values for “--sam-amber-border”.
            _var("--sam-amber-text", "#B45309", "#FCD34D"),  # Define light and dark CSS values for “--sam-amber-text”.
            _var("--sam-red-soft", "#FEF2F2", "rgba(239, 68, 68, 0.14)"),  # Define light and dark CSS values for “--sam-red-soft”.
            _var("--sam-red-border", "#FECACA", "rgba(239, 68, 68, 0.42)"),  # Define light and dark CSS values for “--sam-red-border”.
            _var("--sam-red-text", "#B91C1C", "#FCA5A5"),  # Define light and dark CSS values for “--sam-red-text”.
            _var("--sam-success-bg", "#ECFDF5", "#0D2621"),  # Define light and dark CSS values for “--sam-success-bg”.
            _var("--sam-success-border", "#A7F3D0", "rgba(16, 185, 129, 0.45)"),  # Define light and dark CSS values for “--sam-success-border”.
            _var("--sam-success-text", "#065F46", "#A7F3D0"),  # Define light and dark CSS values for “--sam-success-text”.
            _var("--sam-warning-bg", "#FFFBEB", "#271E0C"),  # Define light and dark CSS values for “--sam-warning-bg”.
            _var("--sam-warning-border", "#FDE68A", "rgba(245, 158, 11, 0.45)"),  # Define light and dark CSS values for “--sam-warning-border”.
            _var("--sam-warning-text", "#92400E", "#FDE68A"),  # Define light and dark CSS values for “--sam-warning-text”.
            _var("--sam-error-bg", "#FEF2F2", "#2B1217"),  # Define light and dark CSS values for “--sam-error-bg”.
            _var("--sam-error-border", "#FECACA", "rgba(239, 68, 68, 0.45)"),  # Define light and dark CSS values for “--sam-error-border”.
            _var("--sam-error-text", "#991B1B", "#FECACA"),  # Define light and dark CSS values for “--sam-error-text”.
            _var("--sam-info-bg", "#F0FDFA", "#0D222B"),  # Define light and dark CSS values for “--sam-info-bg”.
            _var("--sam-info-border", "#99F6E4", "rgba(20, 184, 166, 0.45)"),  # Define light and dark CSS values for “--sam-info-border”.
            _var("--sam-info-text", "#115E59", "#99F6E4"),  # Define light and dark CSS values for “--sam-info-text”.
            _var("--sam-shadow", "0 4px 16px rgba(15, 23, 42, 0.06)", "0 8px 24px rgba(2, 6, 23, 0.35)"),  # Define light and dark CSS values for “--sam-shadow”.
            _var("--sam-shadow-sm", "0 2px 6px rgba(15, 23, 42, 0.04)", "0 4px 12px rgba(2, 6, 23, 0.22)"),  # Define light and dark CSS values for “--sam-shadow-sm”.
            _var("--sam-scale-track", "#E2E8F0", "rgba(148, 163, 184, 0.18)"),  # Define light and dark CSS values for “--sam-scale-track”.
        ]
    )

    # CSS is intentionally kept as the original string: theme variables, card styling, status badges, Plotly sizing and mobile breakpoints.
    st.markdown(  # Inject the original theme-aware responsive CSS into the dashboard.
        f"""
        <style>
        /* ==============================================================
           Theme Variables Bound to Streamlit's Native Theme Context
           ============================================================== */
        .stApp,
        [data-testid="stSidebar"],
        [data-testid="stFullScreenFrame"] {{
            {vars_css}
        }}

        /* Fixed-width viewport stability without disabling accessibility zoom */
        html, body {{
            max-width: 100%;
        }}
        .stApp,
        [data-testid="stAppViewContainer"],
        [data-testid="stMain"],
        [data-testid="stMainBlockContainer"] {{
            background-color: var(--sam-bg-main) !important;
            color: var(--sam-text-primary) !important;
            font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
            max-width: 100% !important;
            box-sizing: border-box !important;
        }}

        [data-testid="stHeader"] {{
            background-color: var(--sam-bg-header-bar) !important;
            backdrop-filter: blur(8px);
            border-bottom: 1px solid var(--sam-border);
        }}

        /* Hide only the version label in Streamlit 1.68's main-menu footer. */
        [data-testid="stMainMenuPopover"] > div > div:last-child > div > span:first-child {{
            display: none !important;
        }}

        .block-container {{
            max-width: 1360px !important;
            width: 100% !important;
            box-sizing: border-box !important;
            padding-top: 1.75rem !important;
            padding-bottom: 2.25rem !important;
        }}

        /* Ensure Streamlit flex/grid columns shrink cleanly (Streamlit 1.68 uses stColumn) */
        [data-testid="stHorizontalBlock"] {{
            max-width: 100% !important;
            box-sizing: border-box !important;
            gap: 0.85rem;
        }}
        [data-testid="stVerticalBlock"],
        [data-testid="stColumn"],
        [data-testid="column"],
        [data-testid="element-container"] {{
            min-width: 0 !important;
            max-width: 100% !important;
            box-sizing: border-box !important;
        }}

        /* Sidebar */
        [data-testid="stSidebar"],
        [data-testid="stSidebarContent"] {{
            background-color: var(--sam-bg-sidebar) !important;
            color: var(--sam-text-primary) !important;
        }}
        [data-testid="stSidebar"] {{
            border-right: 1px solid var(--sam-border) !important;
        }}
        [data-testid="stSidebar"] hr {{
            border-color: var(--sam-border) !important;
            margin: 0.85rem 0 !important;
        }}

        /* Typography & Wrapping */
        [data-testid="stMarkdownContainer"] h1,
        [data-testid="stMarkdownContainer"] h2,
        [data-testid="stMarkdownContainer"] h3 {{
            color: var(--sam-text-primary) !important;
            letter-spacing: -0.015em;
        }}
        [data-testid="stMarkdownContainer"] p,
        [data-testid="stMarkdownContainer"] li {{
            color: var(--sam-text-body);
            overflow-wrap: anywhere;
            word-break: break-word;
        }}
        [data-testid="stCaptionContainer"] p {{
            color: var(--sam-text-muted) !important;
            overflow-wrap: anywhere;
        }}
        hr {{
            border-color: var(--sam-border) !important;
            margin: 1rem 0 !important;
        }}

        /* Sidebar Brand Card */
        .sam-brand-card {{
            background: var(--sam-bg-secondary);
            border: 1px solid var(--sam-border);
            border-top: 3px solid var(--sam-teal);
            border-radius: 12px;
            padding: 12px 13px;
            margin-bottom: 0.75rem;
            box-shadow: var(--sam-shadow-sm);
        }}
        .sam-brand-row {{
            display: flex;
            align-items: center;
            gap: 10px;
        }}
        .sam-brand-icon {{
            width: 34px;
            height: 34px;
            border-radius: 10px;
            background: var(--sam-teal-soft);
            border: 1px solid var(--sam-teal-border);
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1.1rem;
            flex-shrink: 0;
        }}
        .sam-brand-title {{
            font-size: 1rem;
            font-weight: 700;
            color: var(--sam-text-primary);
            line-height: 1.2;
        }}
        .sam-brand-sub {{
            font-size: 0.75rem;
            color: var(--sam-text-muted);
            margin-top: 2px;
        }}
        .sam-sidebar-status {{
            margin-top: 9px;
            padding-top: 8px;
            border-top: 1px solid var(--sam-border);
            font-size: 0.75rem;
            color: var(--sam-text-body);
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 6px;
            flex-wrap: wrap;
        }}
        .sam-sidebar-badge {{
            color: var(--sam-teal-text);
            font-weight: 600;
        }}

        /* Main Header Card */
        .sam-header-shell {{
            background: var(--sam-bg-card);
            border: 1px solid var(--sam-border);
            border-radius: 14px;
            padding: 16px 18px;
            margin-bottom: 12px;
            box-shadow: var(--sam-shadow);
            display: flex;
            flex-wrap: wrap;
            justify-content: space-between;
            align-items: flex-start;
            gap: 12px;
            width: 100%;
            box-sizing: border-box;
        }}
        .sam-header-title {{
            font-size: clamp(1.35rem, 2.4vw, 1.95rem);
            font-weight: 700;
            color: var(--sam-text-primary);
            margin: 0;
            line-height: 1.2;
        }}
        .sam-header-subtitle {{
            font-size: 0.9rem;
            color: var(--sam-text-muted);
            margin: 5px 0 0 0;
            line-height: 1.45;
        }}
        .sam-header-badges {{
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
            align-items: center;
            max-width: 100%;
        }}
        .sam-pill {{
            display: inline-flex;
            align-items: center;
            gap: 5px;
            padding: 4px 10px;
            border-radius: 999px;
            font-size: 0.74rem;
            font-weight: 600;
            letter-spacing: 0.02em;
            border: 1px solid var(--sam-border);
            background: var(--sam-bg-secondary);
            color: var(--sam-text-primary);
            max-width: 100%;
            line-height: 1.3;
        }}
        .sam-pill-teal {{
            border-color: var(--sam-teal-border);
            background: var(--sam-teal-soft);
            color: var(--sam-teal-text);
        }}
        .sam-pill-emerald {{
            border-color: var(--sam-emerald-border);
            background: var(--sam-emerald-soft);
            color: var(--sam-emerald-text);
        }}
        .sam-pill-amber {{
            border-color: var(--sam-amber-border);
            background: var(--sam-amber-soft);
            color: var(--sam-amber-text);
        }}
        .sam-pill-red {{
            border-color: var(--sam-red-border);
            background: var(--sam-red-soft);
            color: var(--sam-red-text);
        }}

        /* Metadata Cards */
        .sam-meta-card {{
            background: var(--sam-bg-card);
            border: 1px solid var(--sam-border);
            border-radius: 12px;
            padding: 10px 13px;
            box-shadow: var(--sam-shadow-sm);
            box-sizing: border-box;
        }}
        .sam-meta-label {{
            font-size: 0.71rem;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: var(--sam-text-muted);
            font-weight: 600;
        }}
        .sam-meta-value {{
            font-size: 0.87rem;
            color: var(--sam-text-primary);
            font-weight: 600;
            margin-top: 3px;
            overflow-wrap: anywhere;
            font-variant-numeric: tabular-nums;
        }}

        /* Section Headings */
        .sam-section-heading {{
            display: flex;
            align-items: center;
            gap: 8px;
            font-size: 1.05rem;
            font-weight: 700;
            color: var(--sam-text-primary);
            margin: 2px 0 6px 0;
        }}
        .sam-section-dot {{
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background: var(--sam-teal);
            display: inline-block;
            flex-shrink: 0;
        }}

        /* Air Quality Hero Card */
        .sam-status-hero {{
            background: var(--sam-bg-card);
            border: 1px solid var(--sam-border);
            border-radius: 12px;
            padding: 15px 17px;
            box-shadow: var(--sam-shadow);
            box-sizing: border-box;
        }}
        .sam-status-eyebrow {{
            font-size: 0.73rem;
            color: var(--sam-text-muted);
            font-weight: 700;
            letter-spacing: 0.04em;
            overflow-wrap: anywhere;
        }}
        .sam-status-band {{
            font-size: 0.89rem;
            color: var(--sam-text-body);
        }}
        .sam-status-band strong {{
            color: var(--sam-text-primary);
        }}
        .sam-scale-track {{
            width: 100%;
            height: 8px;
            background: var(--sam-scale-track);
            border-radius: 999px;
            overflow: hidden;
            margin-top: 11px;
        }}
        .sam-scale-fill {{
            height: 100%;
            border-radius: 999px;
            transition: width 0.3s ease;
        }}
        .sam-scale-labels {{
            display: flex;
            justify-content: space-between;
            gap: 6px;
            font-size: 0.7rem;
            color: var(--sam-text-muted);
            margin-top: 5px;
            font-variant-numeric: tabular-nums;
            flex-wrap: wrap;
        }}

        /* Recommendations Card (single non-nested box) */
        .sam-rec-card {{
            background: var(--sam-bg-card);
            border: 1px solid var(--sam-border);
            border-left: 4px solid var(--sam-teal);
            border-radius: 12px;
            padding: 10px 16px;
            box-shadow: var(--sam-shadow-sm);
            margin-top: 4px;
        }}
        .sam-rec-item {{
            padding: 7px 0;
            border-bottom: 1px solid var(--sam-border);
            color: var(--sam-text-body);
            font-size: 0.91rem;
            line-height: 1.48;
            overflow-wrap: anywhere;
        }}
        .sam-rec-item:last-child {{
            border-bottom: none;
        }}

        /* Native Streamlit Metric Cards */
        [data-testid="stMetric"] {{
            background: var(--sam-bg-card) !important;
            border: 1px solid var(--sam-border) !important;
            border-top: 3px solid var(--sam-teal) !important;
            border-radius: 12px !important;
            padding: 13px 15px !important;
            box-shadow: var(--sam-shadow-sm);
            box-sizing: border-box;
        }}
        [data-testid="stMetricLabel"] p {{
            color: var(--sam-text-muted) !important;
            font-size: 0.81rem !important;
            font-weight: 600 !important;
        }}
        [data-testid="stMetricValue"] {{
            color: var(--sam-text-primary) !important;
            font-weight: 700 !important;
            font-variant-numeric: tabular-nums;
        }}
        [data-testid="stMetricDelta"] {{
            color: var(--sam-teal-text) !important;
            font-size: 0.77rem !important;
        }}
        [data-testid="stMetricDelta"] svg {{
            display: none;
        }}

        /* Native Alerts: style ONLY outer stAlert (avoid double-nested alert boxes) */
        [data-testid="stAlert"] {{
            border-radius: 12px !important;
            border-width: 1px !important;
            box-shadow: var(--sam-shadow-sm);
        }}
        [data-testid="stAlert"]:has([data-testid="stNotificationContentInfo"]) {{
            background-color: var(--sam-info-bg) !important;
            border-color: var(--sam-info-border) !important;
            color: var(--sam-info-text) !important;
        }}
        [data-testid="stAlert"]:has([data-testid="stNotificationContentSuccess"]) {{
            background-color: var(--sam-success-bg) !important;
            border-color: var(--sam-success-border) !important;
            color: var(--sam-success-text) !important;
        }}
        [data-testid="stAlert"]:has([data-testid="stNotificationContentWarning"]) {{
            background-color: var(--sam-warning-bg) !important;
            border-color: var(--sam-warning-border) !important;
            color: var(--sam-warning-text) !important;
        }}
        [data-testid="stAlert"]:has([data-testid="stNotificationContentError"]) {{
            background-color: var(--sam-error-bg) !important;
            border-color: var(--sam-error-border) !important;
            color: var(--sam-error-text) !important;
        }}
        [data-testid="stAlert"] p,
        [data-testid="stAlert"] strong {{
            color: inherit !important;
        }}

        /* Touch-friendly Buttons */
        .stButton > button,
        .stDownloadButton > button {{
            min-height: 44px;
            border-radius: 10px !important;
            font-weight: 600 !important;
            background-color: var(--sam-bg-button) !important;
            color: var(--sam-text-primary) !important;
            border: 1px solid var(--sam-teal-border) !important;
            box-shadow: var(--sam-shadow-sm);
        }}
        .stButton > button:hover,
        .stDownloadButton > button:hover {{
            background-color: var(--sam-bg-button-hover) !important;
            border-color: var(--sam-teal) !important;
            color: var(--sam-teal-text) !important;
        }}
        .stButton > button:disabled {{
            opacity: 0.48 !important;
            border-color: var(--sam-border) !important;
            color: var(--sam-text-muted) !important;
        }}

        /* Tabs (if rendered by Streamlit components) */
        [data-baseweb="tab-list"] {{
            display: flex !important;
            flex-wrap: wrap !important;
            gap: 6px !important;
            max-width: 100% !important;
        }}
        [data-baseweb="tab"] {{
            min-height: 40px !important;
            padding: 6px 12px !important;
            white-space: normal !important;
            line-height: 1.25 !important;
        }}

        /* Expander & DataFrame */
        [data-testid="stExpander"] {{
            background-color: var(--sam-bg-card) !important;
            border: 1px solid var(--sam-border) !important;
            border-radius: 12px !important;
            box-shadow: var(--sam-shadow-sm);
        }}
        [data-testid="stDataFrame"] {{
            border: 1px solid var(--sam-border) !important;
            border-radius: 12px !important;
            max-width: 100% !important;
            box-shadow: var(--sam-shadow-sm);
        }}
        [data-testid="stDataFrame"] [data-testid="stDataFrameResizable"],
        [data-testid="stDataFrame"] .dvn-scroller {{
            width: 100% !important;
            min-width: 0 !important;
            max-width: 100% !important;
            box-sizing: border-box !important;
        }}

        /* Single Card Wrapper Around Transparent Plotly SVG */
        [data-testid="stPlotlyChart"] {{
            background-color: var(--sam-bg-card) !important;
            border: 1px solid var(--sam-border) !important;
            border-radius: 12px !important;
            padding: 10px 10px 6px 10px !important;
            box-shadow: var(--sam-shadow-sm);
            max-width: 100% !important;
            box-sizing: border-box !important;
        }}
        [data-testid="stFullScreenFrame"] {{
            background-color: var(--sam-bg-card) !important;
            padding: 12px !important;
            box-sizing: border-box !important;
        }}
        [data-testid="stFullScreenFrame"] [data-testid="stPlotlyChart"] {{
            border: none !important;
            box-shadow: none !important;
            padding: 4px !important;
        }}
        /* Tablet responsiveness (<= 900px) */
        @media (max-width: 900px) {{
            .block-container {{
                padding-top: 1.4rem !important;
                padding-left: 0.85rem !important;
                padding-right: 0.85rem !important;
            }}
            [data-testid="stHorizontalBlock"] {{
                flex-wrap: wrap !important;
                gap: 0.7rem !important;
            }}
            [data-testid="stHorizontalBlock"] > [data-testid="stColumn"],
            [data-testid="stHorizontalBlock"] > [data-testid="column"] {{
                flex: 1 1 calc(50% - 0.5rem) !important;
                min-width: 150px !important;
            }}
        }}

        /* Mobile smartphone responsiveness (<= 640px: 375px, 390px, 430px) */
        @media (max-width: 640px) {{
            .block-container {{
                padding-top: 1rem !important;
                padding-left: 0.65rem !important;
                padding-right: 0.65rem !important;
            }}
            .sam-header-shell,
            .sam-status-hero {{
                padding: 13px 14px;
            }}
            [data-testid="stHorizontalBlock"] {{
                flex-direction: column !important;
                gap: 0.65rem !important;
            }}
            [data-testid="stHorizontalBlock"] > [data-testid="stColumn"],
            [data-testid="stHorizontalBlock"] > [data-testid="column"] {{
                flex: 1 1 100% !important;
                width: 100% !important;
                min-width: 0 !important;
                max-width: 100% !important;
            }}
            [data-testid="stMetric"] {{
                padding: 12px 14px !important;
            }}
            [data-testid="stMetricValue"] {{
                font-size: 1.35rem !important;
            }}
            [data-testid="stPlotlyChart"] {{
                padding: 6px 6px 4px 6px !important;
            }}
        }}
        </style>
        """,
        unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
    )


def _init_session_state() -> None:  # Initialize persistent Streamlit session state objects.
    """Initialize persistent Streamlit session state objects."""
    init_db(DEFAULT_DB_PATH)  # Initialize and migrate the SQLite database.

    if "simulator" not in st.session_state:  # Check whether “simulator” is not in session state.
        st.session_state.simulator = SensorSimulator(simulate_warmup=True)  # Create one persistent simulator per dashboard user session.
    if "latest_sim_reading" not in st.session_state:  # Check whether “latest_sim_reading” is not in session state.
        st.session_state.latest_sim_reading = None  # Clear or initialize session latest simulated reading as unavailable (None).
    if "latest_hw_reading" not in st.session_state:  # Check whether “latest_hw_reading” is not in session state.
        st.session_state.latest_hw_reading = None  # Clear the cached hardware reading so old data cannot appear as new.
    if "ble_receiver" not in st.session_state:  # Check whether “ble_receiver” is not in session state.
        st.session_state.ble_receiver = None  # Store no active BLE receiver until the user connects.
    if "scanned_devices" not in st.session_state:  # Check whether “scanned_devices” is not in session state.
        st.session_state.scanned_devices = []  # Initialize session discovered BLE device list as an empty list.
    if "ble_scan_error" not in st.session_state:  # Check whether “ble_scan_error” is not in session state.
        st.session_state.ble_scan_error = None  # Clear or initialize session BLE scan error as unavailable (None).
    if "operating_mode" not in st.session_state:  # Check whether “operating_mode” is not in session state.
        st.session_state.operating_mode = "Simulation"  # Make Simulation the initial operating mode.


def _stop_ble_if_running() -> None:  # Safely stop any active BLE receiver thread.
    """Safely stop any active BLE receiver thread."""
    receiver: NiclaBLEReceiver | None = st.session_state.get("ble_receiver")  # Read ble receiver from session state if present; store as BLE receiver.
    if receiver is not None:  # Check whether BLE receiver is not None.
        if receiver.stop():  # Release the receiver reference only if its worker stopped successfully.
            st.session_state.ble_receiver = None  # Store no active BLE receiver until the user connects.


def _handle_operating_mode_change(previous_mode: str) -> None:  # Apply mode-transition cleanup before the dashboard reruns.
    """Apply mode-transition cleanup before the dashboard reruns."""
    selected_mode = st.session_state.operating_mode  # Set selected operating mode to operating mode.
    if selected_mode == previous_mode:  # Check whether selected operating mode equals previous operating mode.
        return  # Exit the function early without producing a value.

    if selected_mode == "Simulation":  # Follow the synthetic-data branch rather than accessing the board.
        _stop_ble_if_running()  # Stop and release the active BLE receiver.
        st.session_state.latest_hw_reading = resolve_mode_transition(  # Discard readings from the wrong operating mode; store as session latest hardware reading.
            previous_mode, selected_mode, st.session_state.latest_hw_reading  # Previous operating mode.
        )
    else:  # Otherwise, use the alternative branch.
        st.session_state.latest_sim_reading = resolve_mode_transition(  # Discard readings from the wrong operating mode; store as session latest simulated reading.
            previous_mode, selected_mode, st.session_state.latest_sim_reading  # Previous operating mode.
        )


def _acquire_simulation_reading(generate_new: bool) -> tuple[dict[str, Any], str]:  # Return current or newly generated Simulation reading and persist to SQLite.
    """Return current or newly generated Simulation reading and persist to SQLite."""
    if st.session_state.latest_sim_reading is None or generate_new:  # Generate a new simulated sample only when requested or none exists.
        reading = st.session_state.simulator.next_reading()  # Advance the simulator and generate a reading; store as sensor reading.
        st.session_state.latest_sim_reading = reading  # Set session latest simulated reading to sensor reading.
        cls_result = classify_air_quality(reading)  # Validate IAQ and determine category/confidence for sensor reading; store as classification result.
        insert_reading(reading, classification=cls_result["classification"])  # Save the new synthetic sample with its computed category.
        status = "Simulator Active (Generating Synthetic Data)"  # Set status information to “Simulator Active (Generating Synthetic Data)”.
    else:  # Otherwise, use the alternative branch.
        reading = st.session_state.latest_sim_reading  # Reuse the previous simulated reading while refresh is paused.
        status = "Simulator Paused (Auto-Refresh Off)"  # Set status information to “Simulator Paused (Auto-Refresh Off)”.
    return reading, status  # Return tuple of sensor reading, status information.


def _acquire_hardware_reading(stale_timeout_sec: float) -> tuple[dict[str, Any] | None, dict[str, Any]]:  # Fetch latest hardware BLE reading (never substituting simulated data) and evaluate freshness.
    """Fetch latest hardware BLE reading (never substituting simulated data) and evaluate freshness."""
    receiver: NiclaBLEReceiver | None = st.session_state.get("ble_receiver")  # Read ble receiver from session state if present; store as BLE receiver.
    rx_status, ble_reading = receiver.get_snapshot() if receiver is not None else (None, None)  # Read status and latest hardware sample atomically when a receiver exists.

    if receiver is not None:  # Check whether BLE receiver is not None.
        if ble_reading is not None:  # Check whether ble reading is not None.
            st.session_state.latest_hw_reading = ble_reading  # Cache the latest accepted hardware sample without using simulated values.

    last_known_hw = st.session_state.latest_hw_reading  # Set last known hardware reading to latest hardware reading.
    freshness = evaluate_hardware_freshness(  # Derive BLE live/stale/connection status; store as hardware freshness result.
        rx_status=rx_status,  # Set receiver status to receiver status.
        last_known_reading=last_known_hw,  # Set last known reading to last known hardware reading.
        stale_timeout_sec=stale_timeout_sec,  # Set maximum live packet age (seconds) to maximum live packet age (seconds).
    )
    return last_known_hw, freshness  # Return tuple of last known hardware reading, hardware freshness result.


def _render_live_monitoring_section(  # Render auto-refreshing live header, status, alerts, metrics, and recommendations.
    *,
    selected_mode: str,  # Accept selected operating mode as a parameter.
    auto_refresh: bool,  # Accept automatic refresh flag as a parameter.
    manual_refresh: bool,  # Accept manual refresh request as a parameter.
    temp_min_c: float,  # Accept lower temperature limit (°C) as a parameter.
    temp_max_c: float,  # Accept upper temperature limit (°C) as a parameter.
    stale_timeout_sec: float,  # Accept maximum live packet age (seconds) as a parameter.
) -> None:  # Complete the function signature and specify its return type.
    """Render auto-refreshing live header, status, alerts, metrics, and recommendations."""
    if selected_mode == "Simulation":  # Follow the synthetic-data branch rather than accessing the board.
        reading, connection_status = _acquire_simulation_reading(  # Get or generate a simulated reading and save it; store as sensor reading, connection status.
            generate_new=(auto_refresh or manual_refresh)  # Set new simulation sample flag to automatic refresh flag or manual refresh request.
        )
        freshness: dict[str, Any] | None = None  # Clear or initialize hardware freshness result as unavailable (None).
        is_live_data = True  # Set live-data flag to True.
        is_stale_data = False  # Set stale-data flag to False.
    else:  # Otherwise, use the alternative branch.
        reading, freshness = _acquire_hardware_reading(stale_timeout_sec)  # Retrieve hardware reading and freshness without simulation; store as sensor reading, hardware freshness result.
        connection_status = freshness["status_label"]  # Set connection status to readable connection status.
        is_live_data = freshness["is_live"]  # Set live-data flag to live status flag.
        is_stale_data = freshness["is_stale"]  # Set stale-data flag to stale status flag.

    # ------------------------------------------------------------------
    # Main Header
    # ------------------------------------------------------------------
    if selected_mode == "Simulation":  # Follow the synthetic-data branch rather than accessing the board.
        mode_pill = '<span class="sam-pill sam-pill-teal">🧪 SIMULATION MODE</span>'  # Set operating-mode badge to the supplied display text.
        source_pill = '<span class="sam-pill sam-pill-amber">SYNTHETIC ESTIMATES</span>'  # Set data-source badge to the supplied display text.
        conn_pill = '<span class="sam-pill sam-pill-emerald">● SIMULATOR ACTIVE</span>'  # Set connection badge to the supplied display text.
    else:  # Otherwise, use the alternative branch.
        assert freshness is not None  # Verify hardware freshness result is not None.
        hw_state = freshness["hardware_state"]  # Set hardware freshness state to hardware status code.
        mode_pill = '<span class="sam-pill sam-pill-teal">📡 HARDWARE MODE (BLE)</span>'  # Set operating-mode badge to the supplied display text.
        source_pill = '<span class="sam-pill sam-pill-emerald">NICLA SENSE ME</span>'  # Set data-source badge to the supplied display text.
        if hw_state == "connected_live":  # Check whether hardware freshness state equals “connected_live”.
            conn_pill = '<span class="sam-pill sam-pill-emerald">● LIVE TELEMETRY</span>'  # Set connection badge to the supplied display text.
        elif hw_state == "connected_stale":  # Check whether hardware freshness state equals “connected_stale”.
            conn_pill = '<span class="sam-pill sam-pill-amber">● STALE / NO RECENT DATA</span>'  # Set connection badge to the supplied display text.
        elif hw_state == "connecting":  # Check whether hardware freshness state equals “connecting”.
            conn_pill = '<span class="sam-pill sam-pill-amber">◐ CONNECTING</span>'  # Set connection badge to the supplied display text.
        else:  # Otherwise, use the alternative branch.
            conn_pill = '<span class="sam-pill sam-pill-red">○ DISCONNECTED</span>'  # Set connection badge to the supplied display text.

    # The HTML below inserts only the already selected badges and project heading.
    st.markdown(  # Render the header with mode, connection and source badges.
        f"""
        <div class="sam-header-shell">
            <div>
                <h1 class="sam-header-title">🌿 Smart Air Monitor</h1>
                <p class="sam-header-subtitle">
                    Real-time Indoor Air Quality &amp; Environmental Monitoring
                    &nbsp;·&nbsp; Arduino Nicla Sense ME / BME688
                    &nbsp;·&nbsp; <em>Environmental comfort indicators only (not a medical device)</em>
                </p>
            </div>
            <div class="sam-header-badges">
                {mode_pill}
                {conn_pill}
                {source_pill}
            </div>
        </div>
        """,
        unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
    )

    if selected_mode == "Simulation":  # Follow the synthetic-data branch rather than accessing the board.
        st.info(  # Show an informational banner for “**OPERATING MODE: SIMULATION** — Displayed…”.
            "**OPERATING MODE: SIMULATION** — Displayed values are synthetic estimates "  # Supply “**OPERATING MODE: SIMULATION** — Displayed…”.
            "generated by `simulator.py` for development and testing (not real hardware measurements)."  # Complete the preceding message text.
        )
    else:  # Otherwise, use the alternative branch.
        assert freshness is not None  # Verify hardware freshness result is not None.
        hw_state = freshness["hardware_state"]  # Set hardware freshness state to hardware status code.
        if hw_state == "connected_live":  # Check whether hardware freshness state equals “connected_live”.
            st.success(  # Show a success banner.
                f"**OPERATING MODE: HARDWARE (BLE — LIVE)** — {freshness['banner_message']}"  # Format the displayed text using current values.
            )
            rx = st.session_state.get("ble_receiver")  # Read ble receiver from session state if present; store as BLE receiver.
            if rx and rx.get_status().get("last_error"):  # Check whether BLE receiver and read most recent error from rx.get_status() if present.
                st.warning(str(rx.get_status()["last_error"]))  # Show a warning banner.
        elif hw_state == "connected_stale":  # Check whether hardware freshness state equals “connected_stale”.
            st.warning(  # Show a warning banner.
                f"**OPERATING MODE: HARDWARE (BLE — STALE / NO RECENT DATA)** — "  # Format the displayed text using current values.
                f"{freshness['banner_message']} Any values shown below are **last known** "  # Supply “Any values shown below are **last known**…”.
                "readings, not live measurements."  # Complete the preceding message text.
            )
        elif hw_state == "connecting":  # Check whether hardware freshness state equals “connecting”.
            st.info(  # Show an informational banner.
                f"**OPERATING MODE: HARDWARE (BLE — CONNECTING)** — {freshness['banner_message']}"  # Format the displayed text using current values.
            )
        else:  # Otherwise, use the alternative branch.
            st.error(  # Show an error banner.
                f"**OPERATING MODE: HARDWARE (BLE — DISCONNECTED)** — {freshness['banner_message']} "  # Format the displayed text using current values.
                "Live hardware data is unavailable."  # Complete the preceding message text.
            )

    last_ts = reading.get("timestamp", "N/A") if reading else "N/A"  # Set last ts to read acquisition timestamp from sensor reading with a default if sensor reading; otherwise “N/A”.
    if selected_mode == "Hardware" and freshness is not None:  # Check whether selected operating mode equals “Hardware” and hardware freshness result is not None.
        last_pkt_display = freshness["last_received_time"] or "Never"  # Set displayed last packet time to time of latest packet or “Never”.
        age_str = f" ({freshness['age_sec']:.1f}s ago)" if freshness["age_sec"] is not None else ""  # Set age str to format text with the current values if packet age in seconds is not None; otherwise “”.
        fourth_label = "Last BLE Packet"  # Set fourth label to “Last BLE Packet”.
        fourth_value = f"{last_pkt_display}{age_str}"  # Format fourth value using the interpolated values.
    else:  # Otherwise, use the alternative branch.
        fourth_label = "Data Source"  # Set fourth label to “Data Source”.
        fourth_value = "Simulation (Synthetic)"  # Set fourth value to “Simulation (Synthetic)”.

    header_col1, header_col2, header_col3, header_col4 = st.columns(4)  # Create a row of UI columns; store as header col1, header col2, header col3, header col4.
    for col, lbl, val in (  # Render four status cards using the corresponding label and value.
        (header_col1, "Active Mode", selected_mode),  # Show whether Simulation or Hardware mode is selected.
        (header_col2, "Connection Status", connection_status),  # Show the current BLE or simulator connection status.
        (header_col3, "Last Reading Timestamp", str(last_ts)),  # Show the timestamp of the displayed reading.
        (header_col4, fourth_label, fourth_value),  # Show last BLE packet time or the synthetic source label.
    ):
        col.markdown(  # Render each status card with escaped label and value.
            f"""
            <div class="sam-meta-card">
                <div class="sam-meta-label">{html.escape(lbl)}</div>
                <div class="sam-meta-value">{html.escape(val)}</div>
            </div>
            """,
            unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
        )

    st.divider()  # Draw a visual divider.

    # ------------------------------------------------------------------
    # Air Quality Status Overview
    # ------------------------------------------------------------------
    cls_result = classify_air_quality(reading)  # Validate IAQ and determine category/confidence for sensor reading; store as classification result.
    rec_result = generate_recommendations(  # Calculate alerts and comfort advice from sensor reading; store as recommendation result.
        reading,  # Sensor reading.
        classification_result=cls_result,  # Set precomputed classification result to classification result.
        temp_min_c=temp_min_c,  # Set lower temperature limit (°C) to lower temperature limit (°C).
        temp_max_c=temp_max_c,  # Set upper temperature limit (°C) to upper temperature limit (°C).
    )

    st.markdown(  # Render the heading for the air-quality overview.
        '<div class="sam-section-heading"><span class="sam-section-dot"></span>'  # Supply “<div class="sam-section-heading"><span…”.
        'Air Quality Status Overview</div>',  # Complete the preceding message text.
        unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
    )

    status_color = cls_result["color"] if cls_result["is_confident"] and (selected_mode == "Simulation" or is_live_data) else "#64748B"  # Use category color only for confident simulation or live hardware; otherwise gray.
    classification_label = html.escape(str(cls_result["classification"]))  # Escape HTML-sensitive characters in convert to text from project air-quality category; store as displayed classification label.
    if cls_result["classification"] != "Unavailable" and not cls_result["is_confident"]:  # Check whether project air-quality category differs from “Unavailable” and not is confident.
        classification_label += " (provisional)"  # Increase or extend displayed classification label by “(provisional)”.
    bsec_band = html.escape(str(cls_result["bsec_category"]))  # Escape HTML-sensitive characters in convert to text from original BSEC band; store as displayed BSEC band.
    confidence_label = html.escape(str(cls_result["confidence_label"]))  # Escape HTML-sensitive characters in convert to text from confidence description; store as confidence description.
    iaq_display = format_metric(cls_result["iaq_value"], decimals=1)  # Format the measurement for display validated IAQ value; store as formatted IAQ.
    acc_display = (  # Set formatted accuracy to convert to text from BSEC accuracy level if BSEC accuracy level is not None; otherwise “N/A”.
        str(cls_result["iaq_accuracy"])  # Convert to text from BSEC accuracy level.
        if cls_result["iaq_accuracy"] is not None  # BSEC accuracy level is not None.
        else "N/A"  # Supply “N/A”.
    )

    iaq_pct_fill = 0.0  # Set percentage of IAQ scale filled to 0.0.
    if cls_result["iaq_value"] is not None:  # Check whether validated IAQ value is not None.
        iaq_pct_fill = max(2.0, min(100.0, (float(cls_result["iaq_value"]) / 500.0) * 100.0))  # Scale IAQ to a bounded 2–100% visual bar width.

    if selected_mode == "Simulation":  # Follow the synthetic-data branch rather than accessing the board.
        source_tag = "SIMULATED DATA (SYNTHETIC)"  # Set source provenance label to “SIMULATED DATA (SYNTHETIC)”.
    elif is_live_data:  # Check whether live-data flag.
        source_tag = "HARDWARE BLE DATA (LIVE)"  # Set source provenance label to “HARDWARE BLE DATA (LIVE)”.
    elif reading is not None and is_stale_data:  # Check whether sensor reading is not None and stale-data flag.
        source_tag = "LAST KNOWN HARDWARE DATA (STALE — NOT LIVE)"  # Set source provenance label to “LAST KNOWN HARDWARE DATA (STALE — NOT LIVE)”.
    else:  # Otherwise, use the alternative branch.
        source_tag = "NO HARDWARE DATA AVAILABLE"  # Set source provenance label to “NO HARDWARE DATA AVAILABLE”.

    status_col, iaq_col, acc_col = st.columns([1.9, 1, 1])  # Create a row of UI columns; store as status col, iaq col, acc col.
    with status_col:  # Render or manage this block inside status col.
        # The HTML below keeps the original category colors, provenance and IAQ scale markup.
        st.markdown(  # Render category, BSEC band and normalized IAQ scale bar.
            f"""
            <div class="sam-status-hero" style="border-left: 6px solid {status_color};">
                <div class="sam-status-eyebrow">
                    AIR QUALITY CLASSIFICATION &nbsp;|&nbsp; {source_tag}
                </div>
                <div style="font-size: clamp(1.45rem, 4vw, 2.0rem); font-weight: 800; color: {status_color}; margin: 5px 0 3px 0;">
                    {classification_label}
                </div>
                <div class="sam-status-band">
                    Bosch BSEC Band: <strong>{bsec_band}</strong>
                </div>
                <div class="sam-scale-track">
                    <div class="sam-scale-fill" style="width: {iaq_pct_fill:.1f}%; background-color: {status_color};"></div>
                </div>
                <div class="sam-scale-labels">
                    <span>0 Good</span>
                    <span>50 Mod</span>
                    <span>100 Poor</span>
                    <span>200 Very Poor</span>
                    <span>500</span>
                </div>
            </div>
            """,
            unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
        )

    with iaq_col:  # Render or manage this block inside iaq col.
        st.metric(  # Display the value with its label and optional context.
            label="🌿 IAQ Index (0–500)",  # Set visible widget label to “🌿 IAQ Index (0–500)”.
            value=iaq_display,  # Set initial or displayed value to formatted IAQ.
            delta=bsec_band,  # Set secondary metric text to displayed BSEC band.
            delta_color="off",  # Set metric delta color convention to “off”.
            help="Bosch BSEC relative Indoor Air Quality index (lower is cleaner).",  # Set tooltip explaining the control to “Bosch BSEC relative Indoor Air Quality…”.
        )

    with acc_col:  # Render or manage this block inside acc col.
        st.metric(  # Display the value with its label and optional context.
            label="🎯 IAQ Accuracy (0–3)",  # Set visible widget label to “🎯 IAQ Accuracy (0–3)”.
            value=acc_display,  # Set initial or displayed value to formatted accuracy.
            delta=confidence_label,  # Set secondary metric text to confidence description.
            delta_color="off",  # Set metric delta color convention to “off”.
            help="0: Stabilizing, 1: Uncertain, 2: Calibrating, 3: Calibrated.",  # Set tooltip explaining the control to “0: Stabilizing, 1: Uncertain, 2:…”.
        )

    st.caption(  # Show explanatory text below the associated component.
        f"{cls_result['notes']} Dashboard categories (Good, Moderate, Poor, Very Poor) are "  # Format the displayed text using current values.
        "project-defined groupings of Bosch BSEC IAQ ranges, not a medical assessment or direct "  # Complete the preceding message text.
        "measurement of every individual pollutant."  # Complete the preceding message text.
    )

    # ------------------------------------------------------------------
    # Alerts
    # ------------------------------------------------------------------
    if selected_mode == "Hardware" and not is_live_data:  # Suppress current environmental guidance while hardware data is not live.
        rec_result = {**rec_result, "alert_level": "info", "alert_title": "Live data unavailable",  # Build recommendation result from the specified fields.
                      "alert_message": "Reconnect or wait for a fresh BLE packet before interpreting alerts.",  # Set alert explanation to “Reconnect or wait for a fresh BLE packet…”.
                      "recommendations": ["Restore the BLE live feed to receive current environmental guidance."]}  # Provide list of recommendations using list of “Restore the BLE live feed to receive…”.

    alert_level = rec_result["alert_level"]  # Set alert severity to alert severity.
    alert_text = f"**{rec_result['alert_title']}:** {rec_result['alert_message']}"  # Format formatted alert heading and message using the interpolated values.
    if alert_level == "critical":  # Check whether alert severity equals “critical”.
        st.error(alert_text)  # Show an error banner.
    elif alert_level == "warning":  # Check whether alert severity equals “warning”.
        st.warning(alert_text)  # Show a warning banner.
    elif alert_level == "info":  # Check whether alert severity equals “info”.
        st.info(alert_text)  # Show an informational banner.
    else:  # Otherwise, use the alternative branch.
        st.success(alert_text)  # Show a success banner.

    st.divider()  # Draw a visual divider.

    # ------------------------------------------------------------------
    # Live Environmental Measurements
    # ------------------------------------------------------------------
    section_title = (  # Select measurements section heading according to the stated condition.
        "Environmental Measurements"  # Supply “Environmental Measurements” if selected operating mode equals “Simulation” or live-data flag; otherwise “Environmental Measurements (Last Known —…”.
        if (selected_mode == "Simulation" or is_live_data)  # Selected operating mode equals “Simulation” or live-data flag.
        else "Environmental Measurements (Last Known — Stale / Not Live)"  # Supply “Environmental Measurements (Last Known —…”.
    )
    st.markdown(  # Render the live or stale measurement heading.
        f'<div class="sam-section-heading"><span class="sam-section-dot"></span>'  # Format the displayed text using current values.
        f'{html.escape(section_title)}</div>',  # Escape HTML-sensitive characters in measurements section heading.
        unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
    )
    st.caption(  # Show explanatory text below the associated component.
        "Raw BME688 sensor measurements vs. Bosch BSEC algorithm-derived indicators "  # Supply “Raw BME688 sensor measurements vs. Bosch…”.
        "(eCO₂ and bVOC are equivalent estimates, not direct gas-specific measurements)."  # Complete the preceding message text.
    )

    r = reading or {}  # Set reading to sensor reading or a dictionary of.
    raw_c1, raw_c2, raw_c3, raw_c4 = st.columns(4)  # Create a row of UI columns; store as raw c1, raw c2, raw c3, raw c4.
    raw_c1.metric("🌡️ Temperature (Raw)", format_metric(r.get("temperature_c"), 2, " °C"))  # Show a metric card for “🌡️ Temperature (Raw)”.
    raw_c2.metric("💧 Relative Humidity (Raw)", format_metric(r.get("humidity_pct"), 1, " %"))  # Show a metric card for “💧 Relative Humidity (Raw)”.
    raw_c3.metric("🌬️ Atmospheric Pressure (Raw)", format_metric(r.get("pressure_hpa"), 2, " hPa"))  # Show a metric card for “🌬️ Atmospheric Pressure (Raw)”.
    raw_c4.metric("🧪 Gas Resistance (Raw)", format_metric(r.get("gas_resistance_ohms"), 0, " Ω"))  # Show a metric card for “🧪 Gas Resistance (Raw)”.

    bsec_c1, bsec_c2, bsec_c3 = st.columns(3)  # Create a row of UI columns; store as bsec c1, bsec c2, bsec c3.
    bsec_c1.metric("🌿 IAQ (BSEC Indicator)", format_metric(r.get("iaq"), 1))  # Show a metric card for “🌿 IAQ (BSEC Indicator)”.
    bsec_c2.metric(  # Show a metric card for “🫧 eCO₂ Equivalent (Estimate)”.
        "🫧 eCO₂ Equivalent (Estimate)",  # Supply “🫧 eCO₂ Equivalent (Estimate)”.
        format_metric(r.get("eco2_ppm"), 0, " ppm eq"),  # Format the measurement for display read estimated CO2 equivalent (ppm eq) from reading if present.
        help="Algorithm-estimated CO₂ equivalent from BSEC, not a direct CO₂ NDIR sensor.",  # Set tooltip explaining the control to “Algorithm-estimated CO₂ equivalent from…”.
    )
    bsec_c3.metric(  # Show a metric card for “💨 bVOC Equivalent (Estimate)”.
        "💨 bVOC Equivalent (Estimate)",  # Supply “💨 bVOC Equivalent (Estimate)”.
        format_metric(r.get("bvoc_ppm"), 2, " ppm eq"),  # Format the measurement for display read estimated breath VOC equivalent (ppm eq) from reading if present.
        help="Algorithm-estimated breath VOC equivalent from BSEC.",  # Set tooltip explaining the control to “Algorithm-estimated breath VOC equivalent…”.
    )

    st.divider()  # Draw a visual divider.

    # ------------------------------------------------------------------
    # Recommendations
    # ------------------------------------------------------------------
    st.markdown(  # Render the environmental recommendations heading.
        '<div class="sam-section-heading"><span class="sam-section-dot"></span>'  # Supply “<div class="sam-section-heading"><span…”.
        'Environmental Recommendations</div>',  # Complete the preceding message text.
        unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
    )
    rec_items_html = "".join(  # Join items using the separator; store as escaped HTML recommendation items.
        f'<div class="sam-rec-item">• {html.escape(str(item))}</div>'  # Escape HTML-sensitive characters in convert to text from item.
        for item in rec_result["recommendations"]  # Render one escaped HTML item for every recommendation.
    )
    st.markdown(  # Render the generated list of recommendations inside the card.
        f'<div class="sam-rec-card">{rec_items_html}</div>',  # Format the displayed text using current values.
        unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
    )
    st.caption(rec_result["disclaimer"])  # Show supplementary explanatory text.


def _render_charts_and_history_section(  # Render stable interactive Plotly charts + history without periodic auto-rerender.
    *,
    selected_mode: str,  # Accept selected operating mode as a parameter.
    chart_points: int,  # Accept chart window size as a parameter.
    stale_timeout_sec: float,  # Accept maximum live packet age (seconds) as a parameter.
    effective_theme: str = "light",  # Accept resolved dashboard theme as a parameter.
) -> None:  # Complete the function signature and specify its return type.
    """Render stable interactive Plotly charts + history without periodic auto-rerender."""
    st.divider()  # Draw a visual divider.

    # ------------------------------------------------------------------
    # Interactive Plotly Charts (Manual Refresh to Preserve Toolbar)
    # ------------------------------------------------------------------
    header_left, header_right = st.columns([3, 1])  # Create a row of UI columns; store as header left, header right.
    with header_left:  # Render or manage this block inside header left.
        st.markdown(  # Render the trend heading for the selected source.
            f'<div class="sam-section-heading"><span class="sam-section-dot"></span>'  # Format the displayed text using current values.
            f'Environmental Trends ({html.escape(selected_mode)} History)</div>',  # Escape HTML-sensitive characters in selected operating mode.
            unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
        )
        st.caption(  # Show explanatory text below the associated component.
            f"Rendered at {datetime.now().strftime('%H:%M:%S')} — charts stay paused "  # Format the date/time for display “%H:%M:%S”.
            "during auto-refresh so Zoom, Pan, Autoscale, Reset Axes, Fullscreen, and PNG export "  # Complete the preceding message text.
            "work smoothly. Click **Refresh Charts** to pull the latest points."  # Complete the preceding message text.
        )
    with header_right:  # Render or manage this block inside header right.
        st.button(  # Render a button and detect its click for “🔄 Refresh Charts”.
            "🔄 Refresh Charts",  # Supply “🔄 Refresh Charts”.
            key="refresh_charts_btn",  # Set stable widget identifier to “refresh_charts_btn”.
            width="stretch",  # Set component width to “stretch”.
            help="Update Plotly charts and history from SQLite without resetting live monitoring.",  # Set tooltip explaining the control to “Update Plotly charts and history from…”.
        )

    recent_rows = get_recent_readings(limit=chart_points, data_source=selected_mode)  # Fetch recent rows in chronological order; store as latest stored rows.
    chart_df = pd.DataFrame(recent_rows)  # Build a pandas table from latest stored rows; store as chart data table.

    is_dark = effective_theme == "dark"  # Set dark-mode flag to resolved dashboard theme equals “dark”.
    temp_color = "#2DD4BF" if is_dark else "#0D9488"  # Set temperature chart color to “#2DD4BF” if dark-mode flag; otherwise “#0D9488”.
    hum_color = "#38BDF8" if is_dark else "#0284C7"  # Set humidity chart color to “#38BDF8” if dark-mode flag; otherwise “#0284C7”.
    iaq_color = "#FBBF24" if is_dark else "#D97706"  # Set IAQ chart color to “#FBBF24” if dark-mode flag; otherwise “#D97706”.
    gas_color = "#10B981" if is_dark else "#059669"  # Set gas-resistance chart color to “#10B981” if dark-mode flag; otherwise “#059669”.

    if chart_df.empty:  # Check whether empty.
        st.info(  # Show an informational banner.
            f"No {selected_mode.lower()} readings stored in SQLite yet for charting."  # Convert to lowercase selected operating mode.
        )
    else:  # Otherwise, use the alternative branch.
        chart_r1_c1, chart_r1_c2 = st.columns(2)  # Create a row of UI columns; store as chart r1 c1, chart r1 c2.
        with chart_r1_c1:  # Render or manage this block inside chart r1 c1.
            st.plotly_chart(  # Display an interactive Plotly chart with the specified configuration.
                build_line_chart(  # Construct a time-series Plotly figure.
                    chart_df,  # Chart data table.
                    "temperature_c",  # Supply “temperature_c”.
                    "Temperature Over Time",  # Supply “Temperature Over Time”.
                    "°C",  # Supply “°C”.
                    temp_color,  # Temperature chart color.
                    theme_mode=effective_theme,  # Set chart light/dark theme to resolved dashboard theme.
                ),
                width="stretch",  # Set component width to “stretch”.
                theme=None,  # Set Streamlit chart-theme setting to None.
                config=PLOTLY_CONFIG,  # Set Plotly toolbar and resize configuration to Plotly interaction settings.
                key=f"plotly_{selected_mode}_temperature_c",  # Set stable widget identifier to format text with the current values.
            )
        with chart_r1_c2:  # Render or manage this block inside chart r1 c2.
            st.plotly_chart(  # Display an interactive Plotly chart with the specified configuration.
                build_line_chart(  # Construct a time-series Plotly figure.
                    chart_df,  # Chart data table.
                    "humidity_pct",  # Supply “humidity_pct”.
                    "Relative Humidity Over Time",  # Supply “Relative Humidity Over Time”.
                    "%",  # Supply “%”.
                    hum_color,  # Humidity chart color.
                    theme_mode=effective_theme,  # Set chart light/dark theme to resolved dashboard theme.
                ),
                width="stretch",  # Set component width to “stretch”.
                theme=None,  # Set Streamlit chart-theme setting to None.
                config=PLOTLY_CONFIG,  # Set Plotly toolbar and resize configuration to Plotly interaction settings.
                key=f"plotly_{selected_mode}_humidity_pct",  # Set stable widget identifier to format text with the current values.
            )

        chart_r2_c1, chart_r2_c2 = st.columns(2)  # Create a row of UI columns; store as chart r2 c1, chart r2 c2.
        with chart_r2_c1:  # Render or manage this block inside chart r2 c1.
            st.plotly_chart(  # Display an interactive Plotly chart with the specified configuration.
                build_line_chart(  # Construct a time-series Plotly figure.
                    chart_df,  # Chart data table.
                    "iaq",  # Supply “iaq”.
                    "IAQ Index Over Time",  # Supply “IAQ Index Over Time”.
                    "IAQ",  # Supply “IAQ”.
                    iaq_color,  # IAQ chart color.
                    theme_mode=effective_theme,  # Set chart light/dark theme to resolved dashboard theme.
                ),
                width="stretch",  # Set component width to “stretch”.
                theme=None,  # Set Streamlit chart-theme setting to None.
                config=PLOTLY_CONFIG,  # Set Plotly toolbar and resize configuration to Plotly interaction settings.
                key=f"plotly_{selected_mode}_iaq",  # Set stable widget identifier to format text with the current values.
            )
        with chart_r2_c2:  # Render or manage this block inside chart r2 c2.
            st.plotly_chart(  # Display an interactive Plotly chart with the specified configuration.
                build_line_chart(  # Construct a time-series Plotly figure.
                    chart_df,  # Chart data table.
                    "gas_resistance_ohms",  # Supply “gas_resistance_ohms”.
                    "Gas Resistance Over Time",  # Supply “Gas Resistance Over Time”.
                    "Ohms",  # Supply “Ohms”.
                    gas_color,  # Gas-resistance chart color.
                    theme_mode=effective_theme,  # Set chart light/dark theme to resolved dashboard theme.
                ),
                width="stretch",  # Set component width to “stretch”.
                theme=None,  # Set Streamlit chart-theme setting to None.
                config=PLOTLY_CONFIG,  # Set Plotly toolbar and resize configuration to Plotly interaction settings.
                key=f"plotly_{selected_mode}_gas_resistance_ohms",  # Set stable widget identifier to format text with the current values.
            )

    st.divider()  # Draw a visual divider.

    # ------------------------------------------------------------------
    # Historical Data & Source Inspection
    # ------------------------------------------------------------------
    st.markdown(  # Introduce filtered historical records and source inspection.
        '<div class="sam-section-heading"><span class="sam-section-dot"></span>'  # Supply “<div class="sam-section-heading"><span…”.
        'Historical Data &amp; Source Inspector</div>',  # Complete the preceding message text.
        unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
    )

    hist_col1, hist_col2, hist_col3 = st.columns(  # Create a row of UI columns; store as hist col1, hist col2, hist col3.
        [2, 1, 1],  # 2.
        vertical_alignment="bottom",  # Set column vertical alignment to “bottom”.
    )
    with hist_col1:  # Render or manage this block inside hist col1.
        history_filter = st.selectbox(  # Render a drop-down selector for “Filter Historical Records by Data Source”; store as history source filter.
            "Filter Historical Records by Data Source",  # Supply “Filter Historical Records by Data Source”.
            options=["All", "Simulation", "Hardware"],  # Set available choices to list of “All”, “Simulation”, “Hardware”.
            index=0,  # Set initial option index to 0.
            key="history_filter_select",  # Set stable widget identifier to “history_filter_select”.
        )
    with hist_col2:  # Render or manage this block inside hist col2.
        history_limit = st.number_input(  # Render an integer/number input for “Max Rows”; store as maximum displayed history rows.
            "Max Rows",  # Supply “Max Rows”.
            min_value=10,  # Set minimum selectable value to 10.
            max_value=5000,  # Set maximum selectable value to 5000.
            value=200,  # Set initial or displayed value to 200.
            step=50,  # Set control increment to 50.
            key="history_limit_input",  # Set stable widget identifier to “history_limit_input”.
        )
    with hist_col3:  # Render or manage this block inside hist col3.
        confirm_clear = st.checkbox("Confirm history deletion", key="confirm_clear_history")  # Render a confirmation checkbox for “Confirm history deletion”; store as deletion confirmation flag.
        if st.button("🗑️ Clear Filtered History", width="stretch", key="clear_hist_btn", disabled=not confirm_clear):  # Check whether render a button and detect its click for “🗑️ Clear Filtered History”.
            source_to_clear = None if history_filter == "All" else history_filter  # Set source selected for deletion to None if history source filter equals “All”; otherwise history source filter.
            deleted = clear_readings(data_source=source_to_clear)  # Delete readings matching the selected source; store as deleted.
            st.success(f"Removed {deleted} record(s) from database.")  # Show a success banner.

    source_arg = None if history_filter == "All" else history_filter  # Set optional database source filter to None if history source filter equals “All”; otherwise history source filter.
    history_rows = get_historical_readings(  # Fetch filtered history in newest-first order; store as filtered history rows.
        data_source=source_arg,  # Set reading source to optional database source filter.
        limit=int(history_limit),  # Set record limit to convert to an integer from maximum displayed history rows.
    )
    history_df = pd.DataFrame(history_rows)  # Build a pandas table from filtered history rows; store as historical data table.

    if history_df.empty:  # Check whether empty.
        st.info("No historical readings found for the selected filter.")  # Show an informational banner for “No historical readings found for the…”.
    else:  # Otherwise, use the alternative branch.
        existing_cols = [col for col in HISTORY_DISPLAY_COLUMNS if col in history_df.columns]  # Set available history columns to collect col from ordered history and CSV columns that satisfy the filter.
        st.dataframe(  # Display the selected rows and columns in a table.
            history_df[existing_cols],  # History_df[existing_cols].
            width="stretch",  # Set component width to “stretch”.
            height=36 * (min(len(history_df), 10) + 1),  # Set component height to 36 times choose the smallest of count items in historical data table, 10 plus 1.
            hide_index=True,  # Set hide numeric table index to True.
            row_height=36,  # Set table row height to 36.
        )
        csv_bytes = build_history_csv_bytes(history_rows)  # Convert filtered history into CSV bytes; store as UTF-8 CSV data.
        st.download_button(  # Offer a downloadable CSV file.
            label="⬇️ Download Historical Data (CSV)",  # Set visible widget label to “⬇️ Download Historical Data (CSV)”.
            data=csv_bytes,  # Set download payload to UTF-8 CSV data.
            file_name="smart_air_quality_history.csv",  # Set download filename to “smart_air_quality_history.csv”.
            mime="text/csv",  # Set download MIME type to “text/csv”.
            key="download_csv_btn",  # Set stable widget identifier to “download_csv_btn”.
            width="stretch",  # Set component width to “stretch”.
        )

    rx: NiclaBLEReceiver | None = st.session_state.get("ble_receiver")  # Read ble receiver from session state if present; store as BLE receiver.
    rx_status = rx.get_status() if rx is not None else None  # Set receiver status to read a thread-safe receiver status snapshot if BLE receiver is not None; otherwise None.
    displayed_reading = (  # Set currently displayed source-specific reading to latest simulated reading if selected operating mode equals “Simulation”; otherwise latest hardware reading.
        st.session_state.latest_sim_reading  # Latest simulated reading if selected operating mode equals “Simulation”; otherwise latest hardware reading.
        if selected_mode == "Simulation"  # Selected operating mode equals “Simulation”.
        else st.session_state.latest_hw_reading  # Latest hardware reading.
    )
    freshness = (  # Select hardware freshness result according to the stated condition.
        evaluate_hardware_freshness(  # Derive BLE live/stale/connection status.
            rx_status=rx_status,  # Set receiver status to receiver status.
            last_known_reading=displayed_reading,  # Set last known reading to currently displayed source-specific reading.
            stale_timeout_sec=stale_timeout_sec,  # Set maximum live packet age (seconds) to maximum live packet age (seconds).
        )
        if selected_mode == "Hardware"  # Selected operating mode equals “Hardware”.
        else None  # None.
    )

    with st.expander("🔍 Inspect Current Data Source & Raw Payload"):  # Create a collapsible details panel for “🔍 Inspect Current Data Source & Raw Payload” for this block.
        st.write(  # Display the data source details.
            {  # A dictionary of operating mode, native theme, configured service uuid, configured char uuid and other fields.
                "operating_mode": selected_mode,  # Set operating mode to selected operating mode.
                "native_theme": effective_theme,  # Set native theme to resolved dashboard theme.
                "configured_service_uuid": BLE_SERVICE_UUID,  # Set configured service uuid to shared BLE service UUID.
                "configured_char_uuid": BLE_ENV_CHAR_UUID,  # Set configured char uuid to shared BLE data characteristic UUID.
                "freshness_state": freshness,  # Set freshness state to hardware freshness result.
                "database_path": str(DEFAULT_DB_PATH),  # Provide database path using convert to text from default database path.
                "bleak_installed": BLEAK_AVAILABLE,  # Set bleak installed to Bleak availability flag.
                "ble_receiver_status": (  # Provide ble receiver status using receiver status if receiver status is not None; otherwise “Not initialized (Simulation or Disconnected)”.
                    rx_status if rx_status is not None else "Not initialized (Simulation or Disconnected)"  # Receiver status if receiver status is not None; otherwise “Not initialized (Simulation or Disconnected)”.
                ),
                "displayed_reading": displayed_reading,  # Include the current currently displayed source-specific reading in the result.
            }
        )


def main() -> None:  # Configure page, render sidebar controls, and mount separate live & chart fragments.
    """Configure page, render sidebar controls, and mount separate live & chart fragments."""
    st.set_option("client.toolbarMode", "viewer")  # Configure the Streamlit toolbar for viewer mode.
    st.set_page_config(  # Configure the browser page and layout.
        page_title="Smart Air Monitor",  # Set browser tab title to “Smart Air Monitor”.
        page_icon="🌿",  # Set browser page icon to “🌿”.
        layout="wide",  # Set page width layout to “wide”.
        initial_sidebar_state="auto",  # Set initial sidebar visibility to “auto”.
    )
    _init_session_state()  # Initialize state and database for this session.
    if st.query_params.get("view") == "history":  # Open the read-only history view without initiating sensor acquisition.
        st.title("Smart Air Monitor — read-only history")  # Show the page title for “Smart Air Monitor — read-only history”.
        st.info("Refresh to read the laptop database. No sensor generation or BLE connection occurs in this view.")  # Show an informational banner for “Refresh to read the laptop database. No…”.
        source = st.radio("Data source", ["Hardware", "Simulation"], horizontal=True)  # Render a single-choice selector for “Data source”; store as source.
        st.button("Refresh history")  # Render a button and detect its click for “Refresh history”.
        rows = get_recent_readings(100, source)  # Fetch recent rows in chronological order; store as rows.
        if not rows:  # Check whether not rows.
            st.info("No stored readings for this source.")  # Show an informational banner for “No stored readings for this source.”.
        else:  # Otherwise, use the alternative branch.
            df = pd.DataFrame(rows)  # Build a pandas table from rows; store as pandas table.
            st.caption("Stored history, not a live connection. Latest: " + str(rows[-1]["timestamp"]))  # Show supplementary explanatory text.
            for field, title, unit, color in [("temperature_c", "Temperature", "°C", "#0D9488"), ("humidity_pct", "Humidity", "%", "#0284C7"), ("iaq", "IAQ", "IAQ", "#D97706"), ("gas_resistance_ohms", "Gas resistance", "Ohms", "#059669")]:  # Iterate over the four measurements and their chart titles, units and colors.
                st.plotly_chart(build_line_chart(df, field, title, unit, color), width="stretch")  # Display an interactive Plotly figure.
            st.dataframe(df[[c for c in HISTORY_DISPLAY_COLUMNS if c in df.columns]], width="stretch")  # Display the stored rows as a table.
        return  # Exit the function early without producing a value.
    if not st.session_state.get("_toolbar_mode_initialized"):  # Apply the toolbar setting once before rendering the main page.
        st.session_state._toolbar_mode_initialized = True  # Set session toolbar mode initialized to True.
        st.rerun()  # Rerun the page so updated session state appears immediately.

    context_theme_type = _get_context_theme_type()  # Read the native Streamlit theme; store as native Streamlit theme.
    effective_theme = resolve_effective_theme(context_theme_type)  # Select light or dark chart theme; store as resolved dashboard theme.
    _inject_responsive_css(context_theme_type)  # Apply responsive, theme-aware dashboard styles.

    with st.sidebar:  # Place these controls inside the sidebar.
        active_rx_sidebar: NiclaBLEReceiver | None = st.session_state.get("ble_receiver")  # Read ble receiver from session state if present; store as sidebar BLE receiver.
        rx_status_sidebar = active_rx_sidebar.get_status() if active_rx_sidebar else None  # Set sidebar connection status to read a thread-safe receiver status snapshot if sidebar BLE receiver; otherwise None.
        ble_badge_text = (  # Select sidebar BLE status text according to the stated condition.
            "Simulation Active"  # Supply “Simulation Active” if operating mode equals “Simulation”; otherwise status text if sidebar connection status; otherwise “BLE Disconnected”.
            if st.session_state.operating_mode == "Simulation"  # Operating mode equals “Simulation”.
            else (rx_status_sidebar["status_message"] if rx_status_sidebar else "BLE Disconnected")  # Status text if sidebar connection status; otherwise “BLE Disconnected”.
        )
        # The HTML below includes escaped operating mode and connection state.
        st.markdown(  # Render the sidebar project card and active source status.
            f"""
            <div class="sam-brand-card">
                <div class="sam-brand-row">
                    <div class="sam-brand-icon">🌿</div>
                    <div>
                        <div class="sam-brand-title">Smart Air Monitor</div>
                        <div class="sam-brand-sub">Indoor Environmental Monitoring</div>
                    </div>
                </div>
                <div class="sam-sidebar-status">
                    <span>Mode: <strong>{html.escape(st.session_state.operating_mode)}</strong></span>
                    <span class="sam-sidebar-badge">{html.escape(str(ble_badge_text))}</span>
                </div>
            </div>
            """,
            unsafe_allow_html=True,  # Let Streamlit render the supplied HTML/CSS rather than plain text.
        )

        st.subheader("System Controls")  # Show the section heading for “System Controls”.

        selected_mode = st.radio(  # Render a single-choice selector for “Operating Mode”; store as selected operating mode.
            "Operating Mode",  # Supply “Operating Mode”.
            options=["Simulation", "Hardware"],  # Set available choices to list of “Simulation”, “Hardware”.
            key="operating_mode",  # Set stable widget identifier to “operating_mode”.
            on_change=_handle_operating_mode_change,  # Set callback when selection changes to handle operating mode change.
            args=(st.session_state.operating_mode,),  # Set callback arguments to tuple of operating mode.
            help=(  # Set tooltip explaining the control to “Simulation Mode generates synthetic indoor…”.
                "Simulation Mode generates synthetic indoor readings locally without "  # Supply “Simulation Mode generates synthetic indoor…”.
                "BLE/hardware. Hardware Mode connects to the Arduino Nicla Sense ME via BLE."  # Complete the preceding message text.
            ),
        )

        st.divider()  # Draw a visual divider.
        st.subheader("Sampling & Refresh")  # Show the section heading for “Sampling & Refresh”.
        auto_refresh = st.toggle("Auto-Refresh Live Metrics", value=True)  # Render an on/off toggle for “Auto-Refresh Live Metrics”; store as automatic refresh flag.
        refresh_interval = st.slider(  # Render a slider for numeric settings for “Live Metrics Interval (seconds)”; store as live refresh interval (seconds).
            "Live Metrics Interval (seconds)",  # Supply “Live Metrics Interval (seconds)”.
            min_value=1,  # Set minimum selectable value to 1.
            max_value=15,  # Set maximum selectable value to 15.
            value=2,  # Set initial or displayed value to 2.
        )
        manual_refresh = st.button("🔄 Refresh All Now", width="stretch")  # Render a button and detect its click for “🔄 Refresh All Now”; store as manual refresh request.

        st.divider()  # Draw a visual divider.
        st.subheader("Comfort & Freshness Settings")  # Show the section heading for “Comfort & Freshness Settings”.
        temp_min_c, temp_max_c = st.slider(  # Render a slider for numeric settings for “Preferred Temperature Range (°C)”; store as lower temperature limit (°C), upper temperature limit (°C).
            "Preferred Temperature Range (°C)",  # Supply “Preferred Temperature Range (°C)”.
            min_value=15.0,  # Set minimum selectable value to 15.0.
            max_value=32.0,  # Set maximum selectable value to 32.0.
            value=(DEFAULT_TEMP_MIN_C, DEFAULT_TEMP_MAX_C),  # Set initial or displayed value to tuple of default lower temperature limit (°C), default upper temperature limit (°C).
            step=0.5,  # Set control increment to 0.5.
        )
        stale_timeout_sec = float(  # Convert to a decimal number; store as maximum live packet age (seconds).
            st.slider(  # Render a slider for numeric settings for “Hardware Stale Data Timeout (seconds)”.
                "Hardware Stale Data Timeout (seconds)",  # Supply “Hardware Stale Data Timeout (seconds)”.
                min_value=3,  # Set minimum selectable value to 3.
                max_value=60,  # Set maximum selectable value to 60.
                value=int(DEFAULT_STALE_TIMEOUT_SEC),  # Set initial or displayed value to convert to an integer from default live-packet timeout (seconds).
            )
        )
        chart_points = st.slider(  # Render a slider for numeric settings for “Chart Window (readings)”; store as chart window size.
            "Chart Window (readings)",  # Supply “Chart Window (readings)”.
            min_value=15,  # Set minimum selectable value to 15.
            max_value=200,  # Set maximum selectable value to 200.
            value=60,  # Set initial or displayed value to 60.
            step=5,  # Set control increment to 5.
        )

        if selected_mode == "Hardware":  # Show or process the physical BLE hardware mode.
            st.divider()  # Draw a visual divider.
            st.subheader("Nicla Sense ME (BLE)")  # Show the section heading for “Nicla Sense ME (BLE)”.

            if not BLEAK_AVAILABLE:  # Check whether not Bleak availability flag.
                st.error("`bleak` is not installed. Run `pip install bleak`.")  # Show an error banner for “`bleak` is not installed. Run `pip install…”.

            device_name = st.text_input("BLE Device Name", value=DEFAULT_DEVICE_NAME)  # Render an editable text field for “BLE Device Name”; store as BLE advertised device name.
            device_address = st.text_input(  # Render an editable text field for “BLE Address (optional, overrides name)”; store as explicit BLE device address.
                "BLE Address (optional, overrides name)",  # Supply “BLE Address (optional, overrides name)”.
                value="",  # Set initial or displayed value to “”.
                placeholder="e.g., AA:BB:CC:DD:EE:FF",  # Set placeholder to “e.g., AA:BB:CC:DD:EE:FF”.
            )
            service_uuid = st.text_input(  # Render an editable text field for “BLE Service UUID”; store as BLE service UUID.
                "BLE Service UUID",  # Supply “BLE Service UUID”.
                value=BLE_SERVICE_UUID,  # Set initial or displayed value to shared BLE service UUID.
            )
            char_uuid = st.text_input(  # Render an editable text field for “BLE Characteristic UUID”; store as BLE characteristic UUID.
                "BLE Characteristic UUID",  # Supply “BLE Characteristic UUID”.
                value=BLE_ENV_CHAR_UUID,  # Set initial or displayed value to shared BLE data characteristic UUID.
            )

            uuids_ready = is_ble_configured(service_uuid, char_uuid)  # Check that service and characteristic UUIDs are valid and distinct; store as UUID validity flag.
            if not uuids_ready:  # Check whether not UUID validity flag.
                st.warning(  # Show a warning banner for “Invalid BLE UUIDs detected. Enter matching…”.
                    "Invalid BLE UUIDs detected. Enter matching valid 128-bit UUIDs "  # Supply “Invalid BLE UUIDs detected. Enter matching…”.
                    "from `arduino/nicla_sensor/nicla_sensor.ino` before connecting."  # Complete the preceding message text.
                )

            col_scan, col_conn = st.columns(2)  # Create a row of UI columns; store as col scan, col conn.
            with col_scan:  # Render or manage this block inside col scan.
                if st.button("Scan BLE", width="stretch"):  # Check whether render a button and detect its click for “Scan BLE”.
                    try:  # Attempt the operation and handle failures below.
                        st.session_state.ble_scan_error = None  # Clear or initialize session BLE scan error as unavailable (None).
                        st.session_state.scanned_devices = scan_devices_sync(timeout=4.0)  # Scan for nearby BLE peripherals using a synchronous wrapper; store as session discovered BLE device list.
                    except Exception as exc:  # Handle Exception using the following failure path.
                        st.session_state.ble_scan_error = str(exc)  # Convert to text from exc; store as session BLE scan error.

            with col_conn:  # Render or manage this block inside col conn.
                active_rx: NiclaBLEReceiver | None = st.session_state.get("ble_receiver")  # Read ble receiver from session state if present; store as active receiver.
                is_running = bool(active_rx and active_rx.get_status().get("running"))  # Convert to a Boolean flag; store as is running.
                if not is_running:  # Check whether not is running.
                    if st.button(  # Check whether render a button and detect its click for “Connect BLE”.
                        "Connect BLE",  # Supply “Connect BLE”.
                        width="stretch",  # Set component width to “stretch”.
                        disabled=not (BLEAK_AVAILABLE and uuids_ready),  # Set disable control when condition is true to not Bleak availability flag and UUID validity flag.
                    ):
                        receiver = NiclaBLEReceiver(  # Create the BLE receiver with connection settings; store as BLE receiver.
                            device_address=device_address or None,  # Set explicit BLE device address to explicit BLE device address or None.
                            device_name=device_name,  # Set BLE advertised device name to BLE advertised device name.
                            service_uuid=service_uuid,  # Set BLE service UUID to BLE service UUID.
                            characteristic_uuid=char_uuid,  # Set BLE characteristic UUID to BLE characteristic UUID.
                            on_reading=insert_reading,  # Persist every valid BLE packet through the database callback.
                        )
                        st.session_state.latest_hw_reading = None  # Clear the cached hardware reading so old data cannot appear as new.
                        receiver.start()  # Start the worker.
                        st.session_state.ble_receiver = receiver  # Set session ble receiver to BLE receiver.
                        st.rerun()  # Rerun the page so updated session state appears immediately.
                else:  # Otherwise, use the alternative branch.
                    if st.button("Disconnect", width="stretch"):  # Check whether render a button and detect its click for “Disconnect”.
                        _stop_ble_if_running()  # Stop and release the active BLE receiver.
                        st.rerun()  # Rerun the page so updated session state appears immediately.

            if st.session_state.ble_scan_error:  # Check whether BLE scan error.
                st.error(f"Scan error: {st.session_state.ble_scan_error}")  # Show an error banner.
            elif st.session_state.scanned_devices:  # Check whether discovered BLE device list.
                st.caption("Discovered BLE Devices:")  # Show supplementary explanatory text for “Discovered BLE Devices:”.
                st.dataframe(  # Display the selected rows and columns in a table.
                    pd.DataFrame(st.session_state.scanned_devices),  # Build a pandas table from discovered BLE device list.
                    width="stretch",  # Set component width to “stretch”.
                    hide_index=True,  # Set hide numeric table index to True.
                )

    run_every = timedelta(seconds=refresh_interval) if auto_refresh else None  # Schedule only the live fragment when auto-refresh is enabled.

    @st.fragment(run_every=run_every)  # Refresh the live section at the configured interval without rerunning charts.
    def live_monitoring_fragment() -> None:  # Define live monitoring fragment.
        _render_live_monitoring_section(  # Render live readings, alerts and recommendations.
            selected_mode=selected_mode,  # Set selected operating mode to selected operating mode.
            auto_refresh=auto_refresh,  # Set automatic refresh flag to automatic refresh flag.
            manual_refresh=manual_refresh,  # Set manual refresh request to manual refresh request.
            temp_min_c=temp_min_c,  # Set lower temperature limit (°C) to lower temperature limit (°C).
            temp_max_c=temp_max_c,  # Set upper temperature limit (°C) to upper temperature limit (°C).
            stale_timeout_sec=stale_timeout_sec,  # Set maximum live packet age (seconds) to maximum live packet age (seconds).
        )

    @st.fragment  # Keep charts/history independently rerunnable with no periodic refresh.
    def charts_and_history_fragment() -> None:  # Define charts and history fragment.
        current_theme = resolve_effective_theme(_get_context_theme_type())  # Select light or dark chart theme; store as current theme.
        _render_charts_and_history_section(  # Render charts and stored history separately from live refresh.
            selected_mode=selected_mode,  # Set selected operating mode to selected operating mode.
            chart_points=chart_points,  # Set chart window size to chart window size.
            stale_timeout_sec=stale_timeout_sec,  # Set maximum live packet age (seconds) to maximum live packet age (seconds).
            effective_theme=current_theme,  # Set resolved dashboard theme to current theme.
        )

    live_monitoring_fragment()  # Render the independently refreshed live section.
    charts_and_history_fragment()  # Render the manually refreshed chart and history section.


if __name__ == "__main__":  # Run this block only when the file is executed directly.
    main()  # Launch the dashboard entry point.
