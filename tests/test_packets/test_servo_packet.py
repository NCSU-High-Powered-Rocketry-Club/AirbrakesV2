import pytest

from airbrakes.data_handling.packets.servo_data_packet import ServoDataPacket


@pytest.fixture
def servo_packet():
    return ServoDataPacket(
        servo_extension_degrees=0.5,
        servo_temperature_celsius=25.0,
        servo_voltage_volts=3.7,
        system_current_milliamps=500.0,
        battery_volts=3.7,
    )


class TestServoDataPacket:
    """Tests for the ServoDataPacket class."""

    def test_init(self, servo_packet):
        packet = servo_packet
        assert packet.servo_extension_degrees == 0.5
        assert packet.servo_temperature_celsius == 25.0
        assert packet.servo_voltage_volts == 3.7
        assert packet.system_current_milliamps == 500.0
        assert packet.battery_volts == 3.7

    def test_required_args(self):
        with pytest.raises(TypeError):
            ServoDataPacket()
