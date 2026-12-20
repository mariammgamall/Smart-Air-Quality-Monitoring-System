"""Air quality classification module for the Smart Air Quality & Health Monitoring System.

Classifies Indoor Air Quality (IAQ) readings into four operational dashboard
categories (Good, Moderate, Poor, Very Poor) using documented Bosch BSEC IAQ
ranges, while validating IAQ accuracy (strictly integer 0..3) and handling
missing or invalid inputs safely.

Documented Bosch BSEC IAQ Scale (0 to 500):
    Bosch Sensortec's official BSEC documentation defines the IAQ index from
    0 (clean air) to 500 (heavily polluted air) using seven interpretation bands:
        -   0 -  50 : Excellent
        -  51 - 100 : Good / Average
        - 101 - 150 : Lightly polluted
        - 151 - 200 : Moderately polluted
        - 201 - 250 : Heavily polluted
        - 251 - 350 : Severely polluted
        - 351 - 500 : Extremely polluted

Project Four-Category Grouping (Dashboard Presentation Only):
    The dashboard presents a simplified four-tier grouping derived monotonically
    from the documented Bosch BSEC ranges (not original Bosch category names):
        - Good      :   0.0 <= IAQ <=  50.0  (Bosch BSEC: Excellent)
        - Moderate  :  50.0 <  IAQ <= 100.0  (Bosch BSEC: Good / Average)
        - Poor      : 100.0 <  IAQ <= 200.0  (Bosch BSEC: Lightly to Moderately polluted)
        - Very Poor : 200.0 <  IAQ <= 500.0  (Bosch BSEC: Heavily to Extremely polluted)

Documented Bosch BSEC IAQ Accuracy Scale (Strict Integer 0 to 3):
    - 0 : Unreliable (Stabilizing / No baseline yet; warm-up)
    - 1 : Low Confidence (Uncertain background history)
    - 2 : Moderate Confidence (Calibrating / Adjusting baseline)
    - 3 : High Confidence (Calibrated baseline)

    Accuracy values of 0 or 1 are never presented as reliable measurements
    (``is_confident`` is False). Non-integer values (e.g., floats such as 3.8
    or -0.5), booleans, strings, negative integers, or integers > 3 are rejected.

NOTE:
    IAQ, eCO2 equivalent, and bVOC equivalent are algorithm-derived indicators,
    NOT direct measurements of individual pollutants or medical metrics.
"""

from __future__ import annotations  # Import helpers to enable deferred evaluation of type annotations.

import math  # Import the module to validate finite numeric inputs.
from typing import Any  # Import helpers to provide type hints.


# Documented Bosch BSEC IAQ bounds (0..500)
IAQ_MIN = 0.0  # Set minimum valid IAQ to 0.0.
IAQ_MAX = 500.0  # Set maximum valid IAQ to 500.0.

# Mapping: (upper_bound, Bosch BSEC band name, Project dashboard category)
BSEC_BANDS: tuple[tuple[float, str, str], ...] = (  # Define ordered BSEC bands and dashboard groups using the listed values.
    (50.0, "Excellent", "Good"),  # Map this upper IAQ bound (50) to Excellent / Good.
    (100.0, "Good / Average", "Moderate"),  # Map this upper IAQ bound (100) to Good / Average / Moderate.
    (150.0, "Lightly Polluted", "Poor"),  # Map this upper IAQ bound (150) to Lightly Polluted / Poor.
    (200.0, "Moderately Polluted", "Poor"),  # Map this upper IAQ bound (200) to Moderately Polluted / Poor.
    (250.0, "Heavily Polluted", "Very Poor"),  # Map this upper IAQ bound (250) to Heavily Polluted / Very Poor.
    (350.0, "Severely Polluted", "Very Poor"),  # Map this upper IAQ bound (350) to Severely Polluted / Very Poor.
    (500.0, "Extremely Polluted", "Very Poor"),  # Map this upper IAQ bound (500) to Extremely Polluted / Very Poor.
)

# Valid BSEC integer accuracy values (0..3) -> (label, is_confident)
ACCURACY_DESCRIPTIONS: dict[int, tuple[str, bool]] = {  # Build accuracy labels and confidence flags from the specified fields.
    0: ("Unreliable (Stabilizing / No Baseline)", False),  # Map accuracy 0 to its confidence label and reliability flag.
    1: ("Low Confidence (Uncertain Baseline)", False),  # Map accuracy 1 to its confidence label and reliability flag.
    2: ("Moderate Confidence (Calibrating)", True),  # Map accuracy 2 to its confidence label and reliability flag.
    3: ("High Confidence (Calibrated)", True),  # Map accuracy 3 to its confidence label and reliability flag.
}

CLASSIFICATION_COLORS: dict[str, str] = {  # Build category-to-color map from the specified fields.
    "Good": "#16A34A",  # Set the display color for Good.
    "Moderate": "#D97706",  # Set the display color for Moderate.
    "Poor": "#EA580C",  # Set the display color for Poor.
    "Very Poor": "#DC2626",  # Set the display color for Very Poor.
    "Unavailable": "#6B7280",  # Set the display color for Unavailable.
}


def _is_valid_iaq_number(value: Any) -> bool:  # Return True if value is a finite real number (excluding bool and str).
    """Return True if value is a finite real number (excluding bool and str)."""
    if isinstance(value, (bool, str)) or value is None:  # Check whether value is of type (bool, str) or value is None.
        return False  # Return False.
    if not isinstance(value, (int, float)):  # Reject input that is not a numeric integer or float.
        return False  # Return False.
    try:  # Attempt the operation and handle failures below.
        return math.isfinite(float(value))  # Return the result: test whether the value is finite:.
    except (OverflowError, ValueError):  # Handle (OverflowError, ValueError) using the following failure path.
        return False  # Return False.


def validate_iaq_accuracy(iaq_accuracy: Any) -> tuple[int | None, str, bool, str | None]:  # Validate IAQ accuracy strictly as an integer in {0, 1, 2, 3}.
    """Validate IAQ accuracy strictly as an integer in {0, 1, 2, 3}.

    Rejects None, booleans, floats (e.g., 3.8, -0.5, 2.0), strings, negative
    integers, and integers > 3 without truncating or rounding.

    Returns:
        Tuple of (validated_int_or_none, confidence_label, is_confident, error_note).
    """
    if iaq_accuracy is None:  # Check whether BSEC accuracy level is None.
        return None, "Accuracy Unavailable", False, None  # Return tuple of None, “Accuracy Unavailable”, False, None.

    if isinstance(iaq_accuracy, bool) or not isinstance(iaq_accuracy, int):  # Return invalid-accuracy metadata when the input is not a strict integer.
        return (  # Return tuple of None, “Invalid Accuracy”, False, format text with the current values.
            None,  # None.
            "Invalid Accuracy",  # Report that accuracy has failed type validation.
            False,  # False.
            f"Rejected non-integer IAQ accuracy ({iaq_accuracy!r}); expected integer 0..3.",  # Format the displayed text using current values.
        )

    if iaq_accuracy not in ACCURACY_DESCRIPTIONS:  # Check whether BSEC accuracy level is not in accuracy labels and confidence flags.
        return (  # Return tuple of None, “Invalid Accuracy”, False, format text with the current values.
            None,  # None.
            "Invalid Accuracy",  # Report that accuracy has failed range validation.
            False,  # False.
            f"Rejected out-of-range IAQ accuracy ({iaq_accuracy}); expected integer 0..3.",  # Format the displayed text using current values.
        )

    label, is_confident = ACCURACY_DESCRIPTIONS[iaq_accuracy]  # Set label, is confident to ACCURACY_DESCRIPTIONS[iaq_accuracy].
    return iaq_accuracy, label, is_confident, None  # Return tuple of BSEC accuracy level, label, is confident, None.


def classify_air_quality(reading: dict[str, Any] | None) -> dict[str, Any]:  # Evaluate a sensor reading and return structured classification and confidence.
    """Evaluate a sensor reading and return structured classification and confidence.

    Args:
        reading: Sensor reading dictionary containing optional keys ``iaq`` and
            ``iaq_accuracy``.

    Returns:
        Dictionary containing:
            - classification: "Good", "Moderate", "Poor", "Very Poor", or "Unavailable"
            - bsec_category: Documented Bosch BSEC band name or "Unavailable"/"Invalid"
            - iaq_value: Validated float IAQ or None if missing/invalid
            - iaq_accuracy: Validated int accuracy (0..3) or None if missing/invalid
            - confidence_label: Human-readable calibration confidence description
            - is_confident: True only when IAQ is valid and iaq_accuracy is 2 or 3
            - color: Hex color associated with the classification
            - notes: Explanation of classification, accuracy status, and any rejections
    """
    if not isinstance(reading, dict):  # Require a valid reading dictionary before checking its fields.
        return {  # Return the structured result with the following fields.
            "classification": "Unavailable",  # Set project air-quality category to “Unavailable”.
            "bsec_category": "Unavailable",  # Set original BSEC band to “Unavailable”.
            "iaq_value": None,  # Set validated IAQ value to None.
            "iaq_accuracy": None,  # Set BSEC accuracy level to None.
            "confidence_label": "Accuracy Unavailable",  # Set confidence description to “Accuracy Unavailable”.
            "is_confident": False,  # Set is confident to False.
            "color": CLASSIFICATION_COLORS["Unavailable"],  # Set color to Unavailable.
            "notes": "No sensor reading dictionary provided.",  # Set explanatory notes to “No sensor reading dictionary provided.”.
        }

    raw_iaq = reading.get("iaq")  # Read IAQ index from sensor reading if present; store as unvalidated IAQ.
    acc_int, confidence_label, acc_confident, acc_error = validate_iaq_accuracy(  # Validate the integer accuracy metadata for; store as validated accuracy integer, confidence description, accuracy-based confidence flag, accuracy validation error.
        reading.get("iaq_accuracy")  # Read the raw accuracy metadata from the sensor reading.
    )

    if not _is_valid_iaq_number(raw_iaq):  # Reject missing, nonnumeric, Boolean or nonfinite IAQ values.
        note = (  # Set explanatory note to the supplied display text.
            "IAQ value is missing or invalid. Classification remains Unavailable "  # Supply “IAQ value is missing or invalid.…”.
            "until valid BSEC IAQ data is received."  # Explain that classification waits for valid BSEC IAQ.
        )
        if acc_error:  # Check whether accuracy validation error.
            note = f"{note} {acc_error}"  # Format explanatory note using the interpolated values.
        return {  # Return the structured result with the following fields.
            "classification": "Unavailable",  # Set project air-quality category to “Unavailable”.
            "bsec_category": "Unavailable",  # Set original BSEC band to “Unavailable”.
            "iaq_value": None,  # Set validated IAQ value to None.
            "iaq_accuracy": acc_int,  # Set BSEC accuracy level to validated accuracy integer.
            "confidence_label": confidence_label,  # Include the current confidence description in the result.
            "is_confident": False,  # Set is confident to False.
            "color": CLASSIFICATION_COLORS["Unavailable"],  # Set color to Unavailable.
            "notes": note,  # Set explanatory notes to explanatory note.
        }

    iaq_val = float(raw_iaq)  # Convert to a decimal number from unvalidated IAQ; store as validated IAQ.
    if iaq_val < IAQ_MIN or iaq_val > IAQ_MAX:  # Check whether validated IAQ is below minimum valid IAQ or validated IAQ exceeds maximum valid IAQ.
        note = (  # Format explanatory note using the interpolated values.
            f"IAQ value ({iaq_val:.1f}) is outside the documented Bosch BSEC range "  # Format the displayed text using current values.
            f"({IAQ_MIN:.0f} to {IAQ_MAX:.0f})."  # Include the supported IAQ range in the error explanation.
        )
        if acc_error:  # Check whether accuracy validation error.
            note = f"{note} {acc_error}"  # Format explanatory note using the interpolated values.
        return {  # Return the structured result with the following fields.
            "classification": "Unavailable",  # Set project air-quality category to “Unavailable”.
            "bsec_category": "Out of Range",  # Set original BSEC band to “Out of Range”.
            "iaq_value": None,  # Set validated IAQ value to None.
            "iaq_accuracy": acc_int,  # Set BSEC accuracy level to validated accuracy integer.
            "confidence_label": confidence_label,  # Include the current confidence description in the result.
            "is_confident": False,  # Set is confident to False.
            "color": CLASSIFICATION_COLORS["Unavailable"],  # Set color to Unavailable.
            "notes": note,  # Set explanatory notes to explanatory note.
        }

    bsec_category = "Extremely Polluted"  # Set original BSEC band to “Extremely Polluted”.
    classification = "Very Poor"  # Set project air-quality category to “Very Poor”.
    for upper_bound, band_label, group_label in BSEC_BANDS:  # Examine BSEC ranges in ascending order to select the first matching band.
        if iaq_val <= upper_bound:  # Match IAQ inclusively to the current band upper limit.
            bsec_category = band_label  # Set original BSEC band to band label.
            classification = group_label  # Set project air-quality category to group label.
            break  # Leave the loop after this condition is met.

    if acc_error:  # Check whether accuracy validation error.
        notes = (  # Format explanatory notes using the interpolated values.
            f"Classified as {classification} (Bosch BSEC band: {bsec_category}), "  # Format the displayed text using current values.
            f"but confidence is unverified: {acc_error}"  # {acc_error}.
        )
    elif acc_int == 0:  # Check whether validated accuracy integer equals 0.
        notes = (  # Set explanatory notes to the supplied display text.
            "Sensor is stabilizing (IAQ accuracy = 0). Displayed IAQ and "  # Supply “Sensor is stabilizing (IAQ accuracy = 0).…”.
            "classification are provisional and NOT reliable yet."  # Explicitly label values as unreliable during sensor stabilization.
        )
    elif acc_int == 1:  # Check whether validated accuracy integer equals 1.
        notes = (  # Set explanatory notes to “IAQ accuracy is low (1). Background…”.
            "IAQ accuracy is low (1). Background baseline is uncertain; "  # Supply “IAQ accuracy is low (1). Background…”.
            "measurement is NOT yet reliable."  # Explain that the uncertain background baseline is not reliable yet.
        )
    elif acc_int in (2, 3):  # Check whether validated accuracy integer is in tuple of 2, 3.
        notes = (  # Format explanatory notes using the interpolated values.
            f"Classified as {classification} (Bosch BSEC band: {bsec_category}) "  # Format the displayed text using current values.
            f"with {confidence_label.lower()}."  # Convert to lowercase confidence description.
        )
    else:  # Handle a valid IAQ reading with missing accuracy metadata.
        notes = (  # Format explanatory notes using the interpolated values.
            f"Classified as {classification} (Bosch BSEC band: {bsec_category}), "  # Format the displayed text using current values.
            "but IAQ accuracy metadata is unavailable."  # Explain that accuracy metadata is unavailable.
        )

    return {  # Return the structured result with the following fields.
        "classification": classification,  # Include the current project air-quality category in the result.
        "bsec_category": bsec_category,  # Include the current original BSEC band in the result.
        "iaq_value": iaq_val,  # Set validated IAQ value to validated IAQ.
        "iaq_accuracy": acc_int,  # Set BSEC accuracy level to validated accuracy integer.
        "confidence_label": confidence_label,  # Include the current confidence description in the result.
        "is_confident": bool(acc_confident),  # Provide is confident using convert to a Boolean flag from accuracy-based confidence flag.
        "color": CLASSIFICATION_COLORS[classification],  # Set color to CLASSIFICATION_COLORS[classification].
        "notes": notes,  # Include the current explanatory notes in the result.
    }


def run_self_tests() -> None:  # Run independent classification and accuracy validation unit checks.
    """Run independent classification and accuracy validation unit checks."""
    # Valid IAQ boundaries + valid accuracy
    assert classify_air_quality({"iaq": 0, "iaq_accuracy": 3})["classification"] == "Good"  # Verify project air-quality category equals “Good”.
    assert classify_air_quality({"iaq": 50.0, "iaq_accuracy": 3})["classification"] == "Good"  # Verify project air-quality category equals “Good”.
    assert classify_air_quality({"iaq": 50.1, "iaq_accuracy": 2})["classification"] == "Moderate"  # Verify project air-quality category equals “Moderate”.
    assert classify_air_quality({"iaq": 100.0, "iaq_accuracy": 2})["classification"] == "Moderate"  # Verify project air-quality category equals “Moderate”.
    assert classify_air_quality({"iaq": 150.0, "iaq_accuracy": 3})["classification"] == "Poor"  # Verify project air-quality category equals “Poor”.
    assert classify_air_quality({"iaq": 200.0, "iaq_accuracy": 3})["classification"] == "Poor"  # Verify project air-quality category equals “Poor”.
    assert classify_air_quality({"iaq": 201.0, "iaq_accuracy": 3})["classification"] == "Very Poor"  # Verify project air-quality category equals “Very Poor”.
    assert classify_air_quality({"iaq": 500.0, "iaq_accuracy": 3})["classification"] == "Very Poor"  # Verify project air-quality category equals “Very Poor”.

    # Accuracy 0 and 1 must NOT be marked reliable/confident
    low_acc_0 = classify_air_quality({"iaq": 30.0, "iaq_accuracy": 0})  # Validate IAQ and determine category/confidence for; store as low acc 0.
    assert low_acc_0["classification"] == "Good"  # Verify project air-quality category equals “Good”.
    assert low_acc_0["iaq_accuracy"] == 0  # Verify BSEC accuracy level equals 0.
    assert low_acc_0["is_confident"] is False  # Verify is confident is False.

    low_acc_1 = classify_air_quality({"iaq": 30.0, "iaq_accuracy": 1})  # Validate IAQ and determine category/confidence for; store as low acc 1.
    assert low_acc_1["iaq_accuracy"] == 1  # Verify BSEC accuracy level equals 1.
    assert low_acc_1["is_confident"] is False  # Verify is confident is False.

    # Invalid accuracy inputs (floats, strings, bools, negative, out-of-range)
    for bad_acc in (3.8, -0.5, 2.0, "3", "abc", True, False, -1, 4, 99):  # Iterate over tuple of 3.8, negative 0.5, 2.0, “3” and more using bad acc.
        res = classify_air_quality({"iaq": 42.0, "iaq_accuracy": bad_acc})  # Validate IAQ and determine category/confidence for; store as result.
        assert res["iaq_accuracy"] is None, f"Failed to reject {bad_acc!r}"  # Verify BSEC accuracy level is None.
        assert res["is_confident"] is False  # Verify is confident is False.
        assert res["confidence_label"] == "Invalid Accuracy"  # Verify confidence description equals “Invalid Accuracy”.

    # Invalid or missing IAQ inputs
    for bad_iaq in (None, -1.0, 500.1, float("nan"), float("inf"), "45", True):  # Iterate over tuple of None, negative 1.0, 500.1, convert to a decimal number from “nan” and more using bad iaq.
        res = classify_air_quality({"iaq": bad_iaq, "iaq_accuracy": 3})  # Validate IAQ and determine category/confidence for; store as result.
        assert res["classification"] == "Unavailable", f"Failed on IAQ {bad_iaq!r}"  # Verify project air-quality category equals “Unavailable”.
        assert res["iaq_value"] is None  # Verify validated IAQ value is None.
        assert res["is_confident"] is False  # Verify is confident is False.


if __name__ == "__main__":  # Run this block only when the file is executed directly.
    run_self_tests()  # Run the classification assertions.
    print("classification.py self-tests passed.")  # Print to the console “classification.py self-tests passed.”.
