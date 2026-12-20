"""Environmental recommendation engine for the Smart Air Quality & Health Monitoring System.

Generates practical, non-medical indoor environmental recommendations and
alert levels based on air quality classification, sensor calibration status,
temperature, and relative humidity.

IMPORTANT:
    This module provides general indoor comfort and ventilation guidance only.
    It does NOT provide medical advice, health diagnoses, or pollutant-specific
    exposure assessments.
"""

from __future__ import annotations  # Import helpers to enable deferred evaluation of type annotations.

from typing import Any  # Import helpers to provide type hints.
import math  # Import the module to validate finite numeric inputs.

from classification import classify_air_quality  # Import helpers to classify IAQ and validate accuracy.


# General indoor thermal and moisture comfort reference bounds (adjustable in UI)
DEFAULT_TEMP_MIN_C = 20.0  # Set default lower temperature limit (°C) to 20.0.
DEFAULT_TEMP_MAX_C = 26.0  # Set default upper temperature limit (°C) to 26.0.
DEFAULT_HUMIDITY_LOW_PCT = 30.0  # Set default lower humidity limit (%) to 30.0.
DEFAULT_HUMIDITY_HIGH_PCT = 60.0  # Set default upper humidity limit (%) to 60.0.


def generate_recommendations(  # Generate actionable indoor recommendations and an alert summary.
    reading: dict[str, Any] | None,  # Accept sensor reading as a parameter.
    classification_result: dict[str, Any] | None = None,  # Accept precomputed classification result as a parameter.
    temp_min_c: float = DEFAULT_TEMP_MIN_C,  # Accept lower temperature limit (°C) as a parameter.
    temp_max_c: float = DEFAULT_TEMP_MAX_C,  # Accept upper temperature limit (°C) as a parameter.
    humidity_low_pct: float = DEFAULT_HUMIDITY_LOW_PCT,  # Accept lower humidity limit (%) as a parameter.
    humidity_high_pct: float = DEFAULT_HUMIDITY_HIGH_PCT,  # Accept upper humidity limit (%) as a parameter.
) -> dict[str, Any]:  # Complete the function signature and specify its return type.
    """Generate actionable indoor recommendations and an alert summary.

    Args:
        reading: Sensor reading dictionary following the unified schema.
        classification_result: Optional precomputed output from
            ``classify_air_quality(reading)``. Computed automatically if omitted.
        temp_min_c: Lower bound of preferred indoor temperature range (°C).
        temp_max_c: Upper bound of preferred indoor temperature range (°C).
        humidity_low_pct: Lower bound of general indoor humidity comfort (%).
        humidity_high_pct: Upper bound of general indoor humidity comfort (%).

    Returns:
        Dictionary with keys:
            - alert_level: "none", "info", "warning", or "critical"
            - alert_title: Short summary banner title
            - alert_message: Concise alert explanation
            - recommendations: List of practical recommendation strings
            - disclaimer: Standard non-medical reminder
    """
    reading = reading if isinstance(reading, dict) else {}  # Use an empty dictionary when no valid reading was supplied.
    cls_res = (  # Reuse the supplied classification when valid; otherwise compute it for this reading.
        classification_result  # Use the optional precomputed result to avoid redundant classification.
        if isinstance(classification_result, dict)  # Check whether the optional classification is a dictionary.
        else classify_air_quality(reading)  # Compute classification when the optional result is absent or invalid.
    )

    classification = cls_res.get("classification", "Unavailable")  # Read the simplified category; default to Unavailable if missing.
    iaq_accuracy = cls_res.get("iaq_accuracy")  # Read the optional BSEC accuracy level.
    is_confident = bool(cls_res.get("is_confident", False))  # Treat absent or false confidence metadata as not confident.

    recommendations: list[str] = []  # Initialize list of recommendations as an empty list.
    alert_level = "none"  # Set alert severity to “none”.
    alert_title = "Indoor Conditions Normal"  # Set alert heading to “Indoor Conditions Normal”.
    alert_message = "Current environmental indicators are within expected indoor comfort ranges."  # Set alert explanation to “Current environmental indicators are within…”.

    # 1. Sensor warm-up / calibration reliability check
    if classification == "Unavailable":  # Check whether project air-quality category equals “Unavailable”.
        alert_level = "info"  # Set alert severity to “info”.
        alert_title = "IAQ Indicator Unavailable"  # Explain why no IAQ-based assessment is currently possible.
        alert_message = (  # Set alert explanation to the supplied display text.
            "Air quality index data is not currently available. Raw environmental "  # Supply “Air quality index data is not currently…”.
            "readings are shown where supported."  # Clarify that available raw measurements can still be shown.
        )
        recommendations.append(  # Add Verify that BSEC processing is enabled and allow the sensor time to initialize. to list of recommendations.
            "Verify that BSEC processing is enabled and allow the sensor time to initialize."  # Supply “Verify that BSEC processing is enabled and…”.
        )
    elif iaq_accuracy == 0:  # Check whether BSEC accuracy level equals 0.
        alert_level = "info"  # Use an informational alert during the initial stabilization state.
        alert_title = "Sensor Stabilizing (Warm-Up)"  # Set alert heading to “Sensor Stabilizing (Warm-Up)”.
        alert_message = (  # Set alert explanation to the supplied display text.
            "IAQ accuracy is 0 (stabilizing). Readings may not yet be reliable "  # Supply “IAQ accuracy is 0 (stabilizing). Readings…”.
            "until baseline calibration progresses."  # Explain that reliable results require baseline progression.
        )
        recommendations.append(  # Add Keep the sensor powered in normal ambient air for several minutes while BSEC… to list of recommendations.
            "Keep the sensor powered in normal ambient air for several minutes while BSEC establishes a baseline."  # Supply “Keep the sensor powered in normal ambient…”.
        )
    elif iaq_accuracy == 1:  # Check whether BSEC accuracy level equals 1.
        alert_level = "info"  # Use an informational alert for low confidence.
        alert_title = "Low Sensor Confidence"  # Set alert heading to “Low Sensor Confidence”.
        alert_message = (  # Set alert explanation to “IAQ accuracy is 1 (uncertain baseline).…”.
            "IAQ accuracy is 1 (uncertain baseline). Treat air quality "  # Supply “IAQ accuracy is 1 (uncertain baseline).…”.
            "trends as preliminary."  # Tell the user to treat these trends as preliminary.
        )
        recommendations.append(  # Add Allow additional operating time with natural air variation for BSEC calibration to… to list of recommendations.
            "Allow additional operating time with natural air variation for BSEC calibration to reach accuracy 2 or 3."  # Supply “Allow additional operating time with…”.
        )

    elif not is_confident:  # Handle missing or invalid IAQ confidence separately.
        alert_level = "info"  # Set alert severity to “info”.
        alert_title = "IAQ Confidence Unavailable"  # Set alert heading to “IAQ Confidence Unavailable”.
        alert_message = "Treat the IAQ category as provisional until valid accuracy metadata is received."  # Set alert explanation to “Treat the IAQ category as provisional until…”.
        recommendations.append("Check BSEC accuracy before relying on the IAQ indicator.")  # Add Check BSEC accuracy before relying on the IAQ indicator. to list of recommendations.

    # 2. IAQ classification guidance (only when confidence is sufficient)
    if not is_confident:  # Do not issue IAQ-specific guidance for unconfident readings.
        pass  # Leave severity unchanged here so independent comfort rules can still run.
    elif classification == "Very Poor":  # Issue critical project guidance for confident Very Poor IAQ.
        alert_level = "critical"  # Set alert severity to “critical”.
        alert_title = "Very Poor Air Quality Indicator"  # Set alert heading to “Very Poor Air Quality Indicator”.
        alert_message = (  # Set alert explanation to the supplied display text.
            "The IAQ indicator has reached a very poor level. Immediate "  # Supply “The IAQ indicator has reached a very poor…”.
            "ventilation improvement is recommended."  # Explain that ventilation improvement is suggested.
        )
        recommendations.append(  # Add Increase ventilation immediately by opening windows/doors or running mechanical… to list of recommendations.
            "Increase ventilation immediately by opening windows/doors or running mechanical exhaust/HVAC fresh-air intake."  # Supply “Increase ventilation immediately by opening…”.
        )
        recommendations.append(  # Add Check the room for strong volatile sources such as cleaning agents, adhesives,… to list of recommendations.
            "Check the room for strong volatile sources such as cleaning agents, adhesives, markers, or high occupancy."  # Supply “Check the room for strong volatile sources…”.
        )
    elif classification == "Poor":  # Issue a warning for confident Poor IAQ unless already critical.
        if alert_level != "critical":  # Do not replace an existing critical alert with a warning.
            alert_level = "warning"  # Set alert severity to “warning”.
            alert_title = "Poor Air Quality Indicator"  # Set alert heading to “Poor Air Quality Indicator”.
            alert_message = (  # Set alert explanation to “The IAQ indicator suggests degraded indoor…”.
                "The IAQ indicator suggests degraded indoor air quality. "  # Supply “The IAQ indicator suggests degraded indoor…”.
                "Consider ventilating the space."  # Complete the message suggesting ventilation.
            )
        recommendations.append(  # Add Improve air circulation by opening a window or increasing room ventilation. to list of recommendations.
            "Improve air circulation by opening a window or increasing room ventilation."  # Supply “Improve air circulation by opening a window…”.
        )
        recommendations.append(  # Add If the room is crowded (e.g., lab or classroom), schedule a short ventilation break. to list of recommendations.
            "If the room is crowded (e.g., lab or classroom), schedule a short ventilation break."  # Supply “If the room is crowded (e.g., lab or…”.
        )
    elif classification == "Moderate":  # Check whether project air-quality category equals “Moderate”.
        if alert_level == "none":  # Set informational guidance only when no prior alert exists.
            alert_level = "info"  # Set alert severity to “info”.
            alert_title = "Moderate Air Quality"  # Set alert heading to “Moderate Air Quality”.
            alert_message = (  # Set alert explanation to “Air quality is acceptable, though IAQ is…”.
                "Air quality is acceptable, though IAQ is above the optimal baseline."  # Supply “Air quality is acceptable, though IAQ is…”.
            )
        recommendations.append(  # Add Monitor the IAQ trend and introduce light ventilation if occupancy increases. to list of recommendations.
            "Monitor the IAQ trend and introduce light ventilation if occupancy increases."  # Supply “Monitor the IAQ trend and introduce light…”.
        )
    elif classification == "Good" and is_confident:  # Check whether project air-quality category equals “Good” and is confident.
        recommendations.append(  # Add Indoor air quality indicators look good. Maintain current ventilation practices. to list of recommendations.
            "Indoor air quality indicators look good. Maintain current ventilation practices."  # Supply “Indoor air quality indicators look good.…”.
        )

    # 3. Relative humidity guidance
    humidity = reading.get("humidity_pct")  # Read relative humidity (%) from sensor reading if present; store as relative humidity.
    if isinstance(humidity, (int, float)) and not isinstance(humidity, bool) and math.isfinite(humidity) and 0 <= humidity <= 100:  # Only apply humidity guidance to finite, numeric, non-Boolean percentages between 0 and 100.
        if humidity > humidity_high_pct:  # Check whether relative humidity exceeds upper humidity limit (%).
            if alert_level in ("none", "info"):  # Raise comfort severity only if no warning or critical alert already exists.
                alert_level = "warning"  # Set alert severity to “warning”.
                alert_title = "Elevated Indoor Humidity"  # Set alert heading to “Elevated Indoor Humidity”.
                alert_message = f"Relative humidity ({humidity:.1f}%) is above {humidity_high_pct:.0f}%."  # Format alert explanation using the interpolated values.
            recommendations.append(  # Add format text with the current values to list of recommendations.
                f"Humidity is high ({humidity:.1f}%). Check room ventilation, HVAC dehumidification, or nearby moisture sources."  # Format the displayed text using current values.
            )
        elif humidity < humidity_low_pct:  # Check whether relative humidity is below lower humidity limit (%).
            if alert_level == "none":  # Set informational guidance only when no prior alert exists.
                alert_level = "info"  # Set alert severity to “info”.
                alert_title = "Low Indoor Humidity"  # Set alert heading to “Low Indoor Humidity”.
                alert_message = f"Relative humidity ({humidity:.1f}%) is below {humidity_low_pct:.0f}%."  # Format alert explanation using the interpolated values.
            recommendations.append(  # Add format text with the current values to list of recommendations.
                f"Humidity is low ({humidity:.1f}%). Consider adjusting indoor humidification or airflow for room comfort."  # Format the displayed text using current values.
            )

    # 4. Temperature comfort guidance
    temp_c = reading.get("temperature_c")  # Read temperature (°C) from sensor reading if present; store as temperature (°C).
    if isinstance(temp_c, (int, float)) and not isinstance(temp_c, bool) and math.isfinite(temp_c):  # Only apply temperature guidance to finite, non-Boolean numeric values.
        if temp_c > temp_max_c:  # Check whether temperature (°C) exceeds upper temperature limit (°C).
            if alert_level in ("none", "info"):  # Raise comfort severity only if no warning or critical alert already exists.
                alert_level = "warning"  # Set alert severity to “warning”.
                alert_title = "Warm Indoor Temperature"  # Set alert heading to “Warm Indoor Temperature”.
                alert_message = f"Temperature ({temp_c:.1f} °C) exceeds the selected comfort limit ({temp_max_c:.1f} °C)."  # Format alert explanation using the interpolated values.
            recommendations.append(  # Add format text with the current values to list of recommendations.
                f"Room temperature ({temp_c:.1f} °C) is above {temp_max_c:.1f} °C. Consider increasing cooling, shading windows, or improving airflow."  # Format the displayed text using current values.
            )
        elif temp_c < temp_min_c:  # Check whether temperature (°C) is below lower temperature limit (°C).
            if alert_level == "none":  # Set informational guidance only when no prior alert exists.
                alert_level = "info"  # Set alert severity to “info”.
                alert_title = "Cool Indoor Temperature"  # Set alert heading to “Cool Indoor Temperature”.
                alert_message = f"Temperature ({temp_c:.1f} °C) is below the selected comfort limit ({temp_min_c:.1f} °C)."  # Format alert explanation using the interpolated values.
            recommendations.append(  # Add format text with the current values to list of recommendations.
                f"Room temperature ({temp_c:.1f} °C) is below {temp_min_c:.1f} °C. Consider adjusting heating or checking drafts."  # Format the displayed text using current values.
            )

    if not recommendations:  # Provide fallback guidance if no specific rule added a recommendation.
        recommendations.append(  # Add All available indoor environmental indicators appear stable. to list of recommendations.
            "All available indoor environmental indicators appear stable."  # Supply “All available indoor environmental…”.
        )

    return {  # Return the structured result with the following fields.
        "alert_level": alert_level,  # Include the current alert severity in the result.
        "alert_title": alert_title,  # Include the current alert heading in the result.
        "alert_message": alert_message,  # Include the current alert explanation in the result.
        "recommendations": recommendations,  # Include the current list of recommendations in the result.
        "disclaimer": (  # Set non-medical disclaimer to “Environmental comfort guidance only. This…”.
            "Environmental comfort guidance only. This system is not a medical "  # Supply “Environmental comfort guidance only. This…”.
            "device and does not diagnose health conditions or measure specific pollutants."  # Complete the preceding message text.
        ),
    }


if __name__ == "__main__":  # Run this block only when the file is executed directly.
    sample = {  # Build sample from the specified fields.
        "temperature_c": 27.5,  # Set temperature (°C) to 27.5.
        "humidity_pct": 66.0,  # Set relative humidity (%) to 66.0.
        "iaq": 165.0,  # Set IAQ index to 165.0.
        "iaq_accuracy": 3,  # Set BSEC accuracy level to 3.
    }
    print(generate_recommendations(sample))  # Print to the console calculate alerts and comfort advice from sample.
