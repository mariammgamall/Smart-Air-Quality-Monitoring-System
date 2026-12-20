"""Sensor data simulator for the Smart Air Quality & Health Monitoring System.

Generates smooth, stateful indoor environmental readings matching the unified
Smart Air Quality reading dictionary without requiring Bluetooth or physical
hardware.

IMPORTANT CLARIFICATIONS:
    1. Every reading generated here has ``data_source = "Simulation"`` and
       ``is_simulated = True``.
    2. Simulated ``iaq``, ``eco2_ppm``, and ``bvoc_ppm`` values are SYNTHETIC
       ESTIMATES created for UI development and demonstration. They are NOT
       real Bosch BSEC algorithm outputs or physical gas measurements.
    3. The simulated ``iaq_accuracy`` warm-up progression (0 -> 1 -> 2 -> 3 over
       the first several samples) is intentionally ACCELERATED for quick
       demonstration and does NOT represent real Bosch BSEC calibration time
       (which depends on sensor firmware and operating conditions).
"""

from __future__ import annotations  # Import helpers to enable deferred evaluation of type annotations.

from dataclasses import dataclass  # Import helpers to define data classes.
from datetime import datetime, timedelta  # Import helpers to work with timestamps and time intervals.
import random  # Import the module to generate reproducible synthetic variations.
from typing import Any  # Import helpers to provide type hints.


@dataclass(frozen=True)  # Set frozen to True.
class SimulatorBounds:  # Configurable inclusive numeric bounds for simulated environmental metrics.
    """Configurable inclusive numeric bounds for simulated environmental metrics."""

    temp_min_c: float = 15.0  # Set lower temperature limit (°C) to 15.0.
    temp_max_c: float = 35.0  # Set upper temperature limit (°C) to 35.0.
    humidity_min_pct: float = 20.0  # Set humidity min pct to 20.0.
    humidity_max_pct: float = 85.0  # Set humidity max pct to 85.0.
    pressure_min_hpa: float = 970.0  # Set pressure min hpa to 970.0.
    pressure_max_hpa: float = 1045.0  # Set pressure max hpa to 1045.0.
    gas_min_ohms: float = 10000.0  # Set gas min ohms to 10000.0.
    gas_max_ohms: float = 300000.0  # Set gas max ohms to 300000.0.
    iaq_min: float = 10.0  # Set iaq min to 10.0.
    iaq_max: float = 450.0  # Set iaq max to 450.0.


def _clamp(value: float, minimum: float, maximum: float) -> float:  # Restrict a numeric value to the inclusive range [minimum, maximum].
    """Restrict a numeric value to the inclusive range [minimum, maximum]."""
    return max(minimum, min(maximum, value))  # Return the result: choose the largest of minimum, choose the smallest of maximum, value.


class SensorSimulator:  # Stateful indoor environmental simulator producing gradual reading changes.
    """Stateful indoor environmental simulator producing gradual reading changes.

    Completely independent of BLE and physical hardware. Uses microsecond-level
    strictly monotonic ISO-8601 timestamps so consecutive readings within the
    same second are always distinguishable.
    """

    def __init__(  # Initialize the simulator with comfortable indoor baseline conditions.
        self,  # Accept the current object as a parameter.
        seed: int | None = None,  # Accept seed as a parameter.
        simulate_warmup: bool = True,  # Accept simulate warmup as a parameter.
        bounds: SimulatorBounds | None = None,  # Accept simulation bounds as a parameter.
    ) -> None:  # Complete the function signature and specify its return type.
        """Initialize the simulator with comfortable indoor baseline conditions.

        Args:
            seed: Optional RNG seed for reproducible test runs.
            simulate_warmup: If True, runs an accelerated demo warm-up sequence
                (0 -> 1 -> 2 -> 3) over the first 9 samples. This does NOT
                represent real hardware BSEC calibration duration.
            bounds: Optional SimulatorBounds specifying min/max limits.
        """
        self._rng = random.Random(seed)  # Create a dedicated random generator so a supplied seed reproduces the simulation.
        self._step_count = 0  # Start the sample counter before generating any readings.
        self._simulate_warmup = simulate_warmup  # Set demo warm-up flag to simulate warmup.
        self.bounds = bounds or SimulatorBounds()  # Set simulation bounds to simulation bounds or create the configured numeric simulation bounds.
        self._last_dt: datetime | None = None  # Clear or initialize previous generated datetime as unavailable (None).

        # Baseline indoor room conditions (e.g., classroom or laboratory)
        self.temperature_c: float = _clamp(22.8, self.bounds.temp_min_c, self.bounds.temp_max_c)  # Restrict the value to the supplied numeric bounds; store as temperature (°C).
        self.humidity_pct: float = _clamp(46.5, self.bounds.humidity_min_pct, self.bounds.humidity_max_pct)  # Restrict the value to the supplied numeric bounds; store as relative humidity (%).
        self.pressure_hpa: float = _clamp(1013.2, self.bounds.pressure_min_hpa, self.bounds.pressure_max_hpa)  # Restrict the value to the supplied numeric bounds; store as atmospheric pressure (hPa).
        self.gas_resistance_ohms: float = _clamp(165000.0, self.bounds.gas_min_ohms, self.bounds.gas_max_ohms)  # Restrict the value to the supplied numeric bounds; store as gas resistance (ohms).
        self.iaq: float = _clamp(42.0, self.bounds.iaq_min, self.bounds.iaq_max)  # Restrict the value to the supplied numeric bounds; store as IAQ index.
        self.iaq_accuracy: int = 0 if simulate_warmup else 3  # Start at accuracy 0 for demo warm-up, otherwise use 3 immediately.

        self._target_iaq: float = 45.0  # Set target synthetic IAQ to 45.0.
        self._target_humidity: float = 47.0  # Set target synthetic humidity to 47.0.
        self._target_temp: float = 23.0  # Set target synthetic temperature to 23.0.

    def _next_timestamp(self) -> str:  # Return a strictly increasing microsecond-precision ISO timestamp.
        """Return a strictly increasing microsecond-precision ISO timestamp."""
        now = datetime.now()  # Read the current local date and time; store as now.
        if self._last_dt is not None and now <= self._last_dt:  # Ensure a new sample never reuses or precedes the previous timestamp.
            now = self._last_dt + timedelta(microseconds=1)  # Advance by one microsecond if the wall clock has not moved forward.
        self._last_dt = now  # Remember this timestamp to keep later reading times strictly increasing.
        return now.isoformat(timespec="microseconds")  # Return the result: format datetime as ISO text.

    def _maybe_shift_room_targets(self) -> None:  # Periodically adjust slow indoor target conditions to exercise alerts.
        """Periodically adjust slow indoor target conditions to exercise alerts."""
        if self._step_count % 20 == 0 and self._step_count > 0:  # Select a new indoor scenario every 20 generated samples.
            scenario = self._rng.choices(  # Choose one weighted indoor scenario to vary the target conditions.
                population=["clean", "moderate", "stuffy", "poor"],  # Set possible indoor scenarios to list of “clean”, “moderate”, “stuffy”, “poor”.
                weights=[0.45, 0.30, 0.15, 0.10],  # Set relative scenario probabilities to list of 0.45, 0.3, 0.15, 0.1.
                k=1,  # Set number of selected scenarios to 1.
            )[0]  # Select the first item from the returned sequence.
            if scenario == "clean":  # Check whether scenario equals “clean”.
                self._target_iaq = self._rng.uniform(25.0, 48.0)  # Randomly select target synthetic IAQ within the scenario range.
                self._target_humidity = self._rng.uniform(40.0, 52.0)  # Randomly select target synthetic humidity within the scenario range.
                self._target_temp = self._rng.uniform(21.5, 24.0)  # Randomly select target synthetic temperature within the scenario range.
            elif scenario == "moderate":  # Check whether scenario equals “moderate”.
                self._target_iaq = self._rng.uniform(60.0, 95.0)  # Randomly select target synthetic IAQ within the scenario range.
                self._target_humidity = self._rng.uniform(48.0, 58.0)  # Randomly select target synthetic humidity within the scenario range.
                self._target_temp = self._rng.uniform(23.0, 25.5)  # Randomly select target synthetic temperature within the scenario range.
            elif scenario == "stuffy":  # Check whether scenario equals “stuffy”.
                self._target_iaq = self._rng.uniform(115.0, 175.0)  # Randomly select target synthetic IAQ within the scenario range.
                self._target_humidity = self._rng.uniform(56.0, 66.0)  # Randomly select target synthetic humidity within the scenario range.
                self._target_temp = self._rng.uniform(24.5, 27.0)  # Randomly select target synthetic temperature within the scenario range.
            else:  # Otherwise, use the alternative branch.
                self._target_iaq = self._rng.uniform(205.0, 260.0)  # Randomly select target synthetic IAQ within the scenario range.
                self._target_humidity = self._rng.uniform(60.0, 72.0)  # Randomly select target synthetic humidity within the scenario range.
                self._target_temp = self._rng.uniform(25.5, 28.0)  # Randomly select target synthetic temperature within the scenario range.

    def _update_accuracy(self) -> int:  # Accelerated demonstration warm-up progression (NOT real BSEC timing).
        """Accelerated demonstration warm-up progression (NOT real BSEC timing)."""
        if not self._simulate_warmup:  # Skip accelerated demonstration warm-up when disabled.
            return 3  # Return the demo high-confidence accuracy level.
        if self._step_count <= 2:  # Check whether simulation sample counter is at most 2.
            return 0  # Demo: Stabilizing
        if self._step_count <= 5:  # Check whether simulation sample counter is at most 5.
            return 1  # Demo: Uncertain
        if self._step_count <= 8:  # Check whether simulation sample counter is at most 8.
            return 2  # Demo: Calibrating
        return 3      # Demo: Calibrated

    def next_reading(self) -> dict[str, Any]:  # Advance the simulation by one step and return a structured reading dict.
        """Advance the simulation by one step and return a structured reading dict."""
        self._step_count += 1  # Advance the simulation by one sample.
        self._maybe_shift_room_targets()  # Periodically choose new environmental targets.

        self.temperature_c = _clamp(  # Move simulated temperature toward its target and enforce bounds.
            self.temperature_c  # Temperature (°C) plus 0.08 times target synthetic temperature minus temperature (°C) plus sample uniformly between negative 0.12 and 0.12.
            + 0.08 * (self._target_temp - self.temperature_c)  # Move 8% of the difference toward the target.
            + self._rng.uniform(-0.12, 0.12),  # Add a small uniformly distributed random variation.
            self.bounds.temp_min_c,  # Use the configured lower temperature limit (°C) as a limit.
            self.bounds.temp_max_c,  # Use the configured upper temperature limit (°C) as a limit.
        )
        self.humidity_pct = _clamp(  # Move simulated humidity toward its target and enforce bounds.
            self.humidity_pct  # Relative humidity (%) plus 0.1 times target synthetic humidity minus relative humidity (%) plus sample uniformly between negative 0.45 and 0.45.
            + 0.10 * (self._target_humidity - self.humidity_pct)  # Move 10% of the difference toward the target.
            + self._rng.uniform(-0.45, 0.45),  # Add a small uniformly distributed random variation.
            self.bounds.humidity_min_pct,  # Use the configured humidity min pct as a limit.
            self.bounds.humidity_max_pct,  # Use the configured humidity max pct as a limit.
        )
        self.pressure_hpa = _clamp(  # Apply a small bounded random walk to atmospheric pressure.
            self.pressure_hpa + self._rng.uniform(-0.15, 0.15),  # Sample uniformly between negative 0.15 and 0.15.
            self.bounds.pressure_min_hpa,  # Use the configured pressure min hpa as a limit.
            self.bounds.pressure_max_hpa,  # Use the configured pressure max hpa as a limit.
        )
        self.iaq = _clamp(  # Move simulated IAQ toward the scenario target and enforce bounds.
            self.iaq  # IAQ index plus 0.18 times target synthetic IAQ minus IAQ index plus sample uniformly between negative 3.0 and 3.0.
            + 0.18 * (self._target_iaq - self.iaq)  # Move 18% of the difference toward the target.
            + self._rng.uniform(-3.0, 3.0),  # Add a small uniformly distributed random variation.
            self.bounds.iaq_min,  # Use the configured iaq min as a limit.
            self.bounds.iaq_max,  # Use the configured iaq max as a limit.
        )

        target_gas = _clamp(  # Calculate a bounded synthetic gas-resistance target inversely related to IAQ.
            230000.0 - (self.iaq * 650.0),  # Lower the simulated gas-resistance target as IAQ worsens.
            max(18000.0, self.bounds.gas_min_ohms),  # Choose the largest of 18000.0, gas min ohms.
            min(260000.0, self.bounds.gas_max_ohms),  # Choose the smallest of 260000.0, gas max ohms.
        )
        self.gas_resistance_ohms = _clamp(  # Smooth gas resistance toward its synthetic target and enforce bounds.
            self.gas_resistance_ohms  # Gas resistance (ohms) plus 0.22 times target synthetic gas resistance minus gas resistance (ohms) plus sample uniformly between negative 1800.0 and 1800.0.
            + 0.22 * (target_gas - self.gas_resistance_ohms)  # Move 22% of the difference toward the target.
            + self._rng.uniform(-1800.0, 1800.0),  # Add a small uniformly distributed random variation.
            self.bounds.gas_min_ohms,  # Use the configured gas min ohms as a limit.
            self.bounds.gas_max_ohms,  # Use the configured gas max ohms as a limit.
        )

        self.iaq_accuracy = self._update_accuracy()  # Update the accelerated demo confidence level, not physical calibration.

        # Synthetic estimates only — NOT real Bosch BSEC outputs
        eco2_ppm = _clamp(  # Calculate a bounded synthetic eCO2-equivalent estimate, not a measured gas concentration.
            400.0 + (self.iaq * 4.5) + self._rng.uniform(-12.0, 12.0),  # Model synthetic eCO2 as an IAQ-dependent value with small random noise.
            400.0,  # 400.0.
            3000.0,  # 3000.0.
        )
        bvoc_ppm = _clamp(  # Calculate a bounded synthetic breath-VOC estimate, not a BSEC measurement.
            0.45 + (self.iaq * 0.012) + self._rng.uniform(-0.04, 0.04),  # Model synthetic bVOC as an IAQ-dependent value with small random noise.
            0.3,  # 0.3.
            15.0,  # 15.0.
        )

        return {  # Return the structured result with the following fields.
            "timestamp": self._next_timestamp(),  # Record the local acquisition time at microsecond precision.
            "temperature_c": round(self.temperature_c, 2),  # Include temperature (°C) with the specified rounding.
            "humidity_pct": round(self.humidity_pct, 2),  # Include relative humidity (%) with the specified rounding.
            "pressure_hpa": round(self.pressure_hpa, 2),  # Include atmospheric pressure (hPa) with the specified rounding.
            "gas_resistance_ohms": round(self.gas_resistance_ohms, 1),  # Include gas resistance (ohms) with the specified rounding.
            "iaq": round(self.iaq, 1),  # Include IAQ index with the specified rounding.
            "iaq_accuracy": int(self.iaq_accuracy),  # Provide BSEC accuracy level using convert to an integer from BSEC accuracy level.
            "eco2_ppm": round(eco2_ppm, 1),  # Include estimated CO2 equivalent (ppm eq) with the specified rounding.
            "bvoc_ppm": round(bvoc_ppm, 2),  # Include estimated breath VOC equivalent (ppm eq) with the specified rounding.
            "data_source": "Simulation",  # Label the measurement source as “Simulation”.
            "is_simulated": True,  # Mark whether the reading is synthetic.
            "notes": (  # Set explanatory notes to “Synthetic simulation reading (NOT physical…”.
                "Synthetic simulation reading (NOT physical Nicla Sense ME data; "  # Supply “Synthetic simulation reading (NOT physical…”.
                "IAQ/eCO2/bVOC are synthetic estimates and warm-up is accelerated)."  # Explain that all equivalent indicators and warm-up are synthetic.
            ),
        }


_default_simulator = SensorSimulator()  # Create a stateful synthetic sensor simulator; store as default simulator.


def get_simulated_reading(simulator: SensorSimulator | None = None) -> dict[str, Any]:  # Return a single simulated sensor reading dictionary.
    """Return a single simulated sensor reading dictionary."""
    active_sim = simulator if simulator is not None else _default_simulator  # Use the caller-provided simulator or the reusable module default.
    return active_sim.next_reading()  # Return the result: advance the simulator and generate a reading.


if __name__ == "__main__":  # Run this block only when the file is executed directly.
    sim = SensorSimulator(seed=42, simulate_warmup=True)  # Create a stateful synthetic sensor simulator; store as sim.
    readings = [get_simulated_reading(sim) for _ in range(5)]  # Generate five sequential readings from the same simulator.
    timestamps = [r["timestamp"] for r in readings]  # Set timestamps to collect acquisition timestamp from readings.
    assert len(set(timestamps)) == 5, "Timestamps must be unique within the same second."  # Verify that all five generated timestamps are unique.
    for idx, sample in enumerate(readings, start=1):  # Iterate over pair items with an index using idx, sample.
        print(f"Sample {idx}:", sample)  # Print to the console format text with the current values.
