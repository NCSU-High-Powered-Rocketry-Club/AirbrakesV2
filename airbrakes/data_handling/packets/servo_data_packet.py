"""Data packet containing telemetry from the servo."""

import msgspec


class ServoDataPacket(msgspec.Struct, tag=True, array_like=True):
    """
    A data packet containing information about the servo's current state.
    """

    servo_extension_degrees: float
    """
    The current position of the servo.
    """
    servo_temperature_celsius: float
    """
    The current temperature of the servo.
    """
    servo_voltage_volts: float
    """
    The voltage of the servo.
    """
    system_current_milliamps: float
    """
    The current system current draw.
    """
    battery_volts: float
    """
    The battery voltage.
    """
