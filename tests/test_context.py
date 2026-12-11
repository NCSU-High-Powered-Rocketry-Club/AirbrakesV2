import contextlib
import queue
import threading
import time
from typing import TYPE_CHECKING

import pytest

from airbrakes.constants import (
    IMU_TIMEOUT_SECONDS,
    SERVO_DELAY_SECONDS,
    SERVO_MAX_EXTENSION,
    SERVO_MIN_EXTENSION,
)
from airbrakes.data_handling.apogee_predictor import ApogeePredictor
from airbrakes.data_handling.data_processor import DataProcessor
from airbrakes.data_handling.packets.apogee_predictor_data_packet import ApogeePredictorDataPacket
from airbrakes.data_handling.packets.context_data_packet import ContextDataPacket
from airbrakes.mock.display import FlightDisplay
from airbrakes.state import CoastState, StandbyState
from tests.auxil.utils import (
    make_apogee_predictor_data_packet,
    make_est_data_packet,
    make_processor_data_packet,
    make_raw_data_packet,
)

if TYPE_CHECKING:
    from airbrakes.context import Context


class TestContext:
    """Tests the Context class."""

    def test_slots(self, context):
        inst = context
        for attr in inst.__slots__:
            assert getattr(inst, attr, "err") != "err", f"got extra slot '{attr}'"

    def test_init(self, context):
        assert context.servo.servo_extension == SERVO_MIN_EXTENSION
        assert isinstance(context.data_processor, DataProcessor)
        assert isinstance(context.state, StandbyState)
        assert isinstance(context.apogee_predictor, ApogeePredictor)
        assert not context.shutdown_requested
        assert not context.est_data_packets

    def test_cpu_temperature_sampling(self, context, tmp_path, monkeypatch):
        sensor = tmp_path / "temp"
        monkeypatch.setattr("airbrakes.context.CPU_TEMPERATURE_PATH", sensor)
        sensor.write_text("42750")
        context.generate_data_packets()
        assert context.context_data_packet.cpu_temperature_celsius == 42.75

        sensor.unlink()
        context.generate_data_packets()
        assert context.context_data_packet.cpu_temperature_celsius == 42.75

        context._next_temperature_sample = 0.0
        context.generate_data_packets()
        assert context.context_data_packet.cpu_temperature_celsius is None

    def test_set_extension(self, context):
        # Hardcoded calculated values, based on MIN_EXTENSION and MAX_EXTENSION in constants.py
        context.extend_airbrakes(0.0)
        time.sleep(SERVO_DELAY_SECONDS + 0.1)  # wait for servo to extend
        assert context.servo.servo_extension == SERVO_MAX_EXTENSION
        context.retract_airbrakes()
        time.sleep(SERVO_DELAY_SECONDS + 0.1)  # wait for servo to retract
        assert context.servo.servo_extension == SERVO_MIN_EXTENSION

    def test_start(self, context):
        """
        Tests that start() brings up all subsystems, including activating the
        servo PWM and retracting the airbrakes.
        """
        context.start(wait_for_start=True)
        assert context.imu.is_running
        assert context.logger.is_running
        assert context.apogee_predictor.is_running
        assert context.servo.is_powered
        # Servo should be at MIN_EXTENSION after start()
        assert context.servo.servo_extension == SERVO_MIN_EXTENSION
        context.stop()

    def test_stop_simple(self, context):
        """
        Tests that stop() shuts down all subsystems and zeroes the servo PWM
        duty cycle (i.e. the PWM signal is stopped).
        """
        context.start()
        context.stop()
        assert not context.logger.is_running
        assert not context.logger._log_thread.is_alive()
        assert not context.apogee_predictor.is_running
        assert context.servo.servo_extension == SERVO_MIN_EXTENSION  # set to "0"
        # Servo should be powered off after stop()
        assert not context.servo.is_powered
        assert context.shutdown_requested
        context.stop()  # Stop again to test idempotency

    def test_airbrakes_ctrl_c_clean_exit_simple(self, context):
        """Tests whether the Context handles ctrl+c events correctly."""
        context.start()

        try:
            raise KeyboardInterrupt  # send a KeyboardInterrupt to test __exit__
        except KeyboardInterrupt:
            context.stop()

        assert not context.imu.requested_to_run
        assert not context.logger.is_running
        assert not context.apogee_predictor.is_running
        assert context.shutdown_requested

    def test_airbrakes_ctrl_c_exception(self, context):
        """Tests whether the AirbrakesContext handles unknown exceptions."""
        context.start()
        try:
            raise ValueError("some error in main loop")
        except KeyboardInterrupt, ValueError:
            pass
        finally:
            context.stop()

        assert not context.imu.requested_to_run
        assert not context.logger.is_running
        assert not context.apogee_predictor.is_running
        assert context.shutdown_requested

    def test_airbrakes_update(
        self,
        monkeypatch,
        random_data_mock_imu,
        context,
    ):
        """
        Tests whether the Airbrakes update method works correctly by calling
        the relevant methods.

        1. Mock fetching of data packets
        2. Test whether the data processor gets only estimated data packets
        3. Test whether the state machine is updated
        4. Test whether the logger logs the correct data (with correct number and order of packets)
        """
        calls = []
        asserts = []

        def data_processor_update(self, est_data_packets):
            # monkeypatched method of DataProcessor
            calls.append("update called")
            self._data_packets = est_data_packets
            # Length of these lists must be equal to the number of estimated data packets for
            # get_processed_data() to work correctly
            self._current_altitudes = [0.0] * len(est_data_packets)
            self._vertical_velocities = [0.0] * len(est_data_packets)
            self._vertical_accelerations = [0.0] * len(est_data_packets)
            self._integrating_for_altitudes = ["F"] * len(est_data_packets)

        def state_update(self):
            # monkeypatched method of State
            calls.append("state update called")
            if isinstance(self.context.state, CoastState):
                self.context.predict_apogee()
                self.context.servo.extend_airbrakes(0.0)

        def log(self, ctx_dp, servo_dp, imu_data_packets, processor_data_packets, apg_dps):
            # monkeypatched method of Logger
            calls.append("log called")
            asserts.append(len(imu_data_packets) > 10)
            # It will be equal to the number of est packets, which is less than the number of imu
            # packets
            asserts.append(0 < len(processor_data_packets) < len(imu_data_packets))
            asserts.append(
                all(packet.integrating_for_altitude == "F" for packet in processor_data_packets)
            )
            asserts.append(isinstance(ctx_dp, ContextDataPacket))
            asserts.append(ctx_dp.state == CoastState)
            asserts.append(ctx_dp.retrieved_imu_packets >= 1)
            asserts.append(ctx_dp.queued_imu_packets >= 0)
            asserts.append(ctx_dp.apogee_predictor_queue_size >= 0)
            asserts.append(ctx_dp.update_timestamp_ns == pytest.approx(time.time_ns(), rel=1e9))
            asserts.append(servo_dp.servo_extension_degrees == SERVO_MAX_EXTENSION)
            asserts.append(imu_data_packets[0].timestamp == pytest.approx(time.time_ns(), rel=1e9))
            asserts.append(apg_dps is not None)
            asserts.append(apg_dps == make_apogee_predictor_data_packet())
            # More testing of whether we got ApogeePredictorDataPackets is done in
            # `test_airbrakes_receives_apogee_predictor_packets`. The reason why it wasn't tested
            # here is because state.update() is called before apogee_predictor.update(), so the
            # packets aren't sent to the apogee predictor for prediction.

        def apogee_update(self, processor_data_packets):
            calls.append("apogee update called")

        def get_prediction_data_packet(self):
            calls.append("get_prediction_data_packet called")
            return make_apogee_predictor_data_packet()

        mocked_airbrakes = context
        mocked_airbrakes.imu = random_data_mock_imu
        mocked_airbrakes.state = CoastState(
            mocked_airbrakes
        )  # Set to coast state to test apogee update
        mocked_airbrakes.start(wait_for_start=True)

        time.sleep(0.7)  # Sleep a bit so that the IMU queue is being filled

        # Just testing that the mocked imu is working here
        assert mocked_airbrakes.imu._queued_imu_packets.qsize() > 0
        assert mocked_airbrakes.state.name == "CoastState"
        assert mocked_airbrakes.data_processor._last_data_packet is None

        monkeypatch.setattr(context.data_processor.__class__, "update", data_processor_update)
        monkeypatch.setattr(context.apogee_predictor.__class__, "update", apogee_update)
        monkeypatch.setattr(mocked_airbrakes.state.__class__, "update", state_update)
        monkeypatch.setattr(context.logger.__class__, "log", log)
        monkeypatch.setattr(
            context.apogee_predictor.__class__,
            "get_prediction_data_packet",
            get_prediction_data_packet,
        )

        # Let's call .update() and check if stuff was called and/or changed:
        mocked_airbrakes.update()

        assert len(calls) == 5
        assert calls == [
            "update called",
            "get_prediction_data_packet called",
            "state update called",
            "apogee update called",
            "log called",
        ]
        assert all(asserts)
        assert (
            mocked_airbrakes.most_recent_apogee_predictor_data_packet
            == make_apogee_predictor_data_packet()
        )

        mocked_airbrakes.stop()

    def test_stop_with_random_data_imu_and_update(self, context: Context, random_data_mock_imu):
        """
        Tests stopping of the airbrakes system while we are using the IMU
        and calling airbrakes.update().
        """
        context.imu = random_data_mock_imu
        has_airbrakes_stopped = threading.Event()
        started_thread = False

        def stop_airbrakes():
            context.stop()  # Happens when LandedState requests shutdown in the real flight
            has_airbrakes_stopped.set()

        context.start(wait_for_start=True)

        while not context.shutdown_requested:
            with contextlib.suppress(queue.Empty):
                context.update()

            if not started_thread:
                started_thread = True
                stop_airbrakes_thread = threading.Timer(0.3, stop_airbrakes)
                stop_airbrakes_thread.start()

        # Wait for the airbrakes to stop. If the stopping took too long, that means something is
        # wrong with the stopping thread. We don't want to hit the "just in case" timeout
        # in `get_data_packets`.
        has_airbrakes_stopped.wait(IMU_TIMEOUT_SECONDS - 0.4)
        assert not context.imu.is_running
        assert not context.logger.is_running
        assert not context.apogee_predictor.is_running
        assert not context.logger._log_thread.is_alive()
        assert not context.apogee_predictor._prediction_thread.is_alive()
        assert not context.servo.is_powered
        assert context.servo.servo_extension == SERVO_MIN_EXTENSION

        # Open the file and check if we have a large number of lines:
        with context.logger.log_path.open() as file:
            lines = file.readlines()
            assert len(lines) > 20

    def test_stop_with_display_and_update_loop(
        self, context: Context, random_data_mock_imu, mocked_args_parser, capsys
    ):
        """
        Tests stopping of the airbrakes system while we are using the IMU,
        the flight display, and calling airbrakes.update().
        """
        context.imu = random_data_mock_imu
        fd = FlightDisplay(context=context, args=mocked_args_parser)
        has_airbrakes_stopped = threading.Event()
        started_thread = False

        def stop_airbrakes():
            fd.end_mock_interrupted.set()
            fd.stop()
            context.stop()  # Happens when LandedState requests shutdown in the real flight
            has_airbrakes_stopped.set()

        context.start()
        fd.start()

        while not context.shutdown_requested:
            context.update()

            if not started_thread:
                started_thread = True
                stop_airbrakes_thread = threading.Timer(0.75, stop_airbrakes)
                stop_airbrakes_thread.start()

        # Wait for the airbrakes to stop. If the stopping took too long, that means something is
        # wrong with the stopping thread. We don't want to hit the "just in case" timeout
        # in `get_data_packets`.
        has_airbrakes_stopped.wait(IMU_TIMEOUT_SECONDS - 0.4)
        assert not context.imu.is_running
        assert not context.logger.is_running
        assert not context.apogee_predictor.is_running
        assert not context.logger._log_thread.is_alive()
        assert not context.apogee_predictor._prediction_thread.is_alive()
        assert context.servo.servo_extension == SERVO_MIN_EXTENSION
        assert not context.servo.is_powered

        assert not fd._running

        # Open the file and check if we have a large number of lines:
        with context.logger.log_path.open() as file:
            lines = file.readlines()
            assert len(lines) > 20

        # Check display output:
        captured = capsys.readouterr()
        assert "REPLAY INFO" in captured.out

    def test_airbrakes_sends_packets_to_apogee_predictor(
        self,
        monkeypatch,
        idle_mock_imu,
        logger,
        context,
    ):
        """
        Tests whether the airbrakes predict_apogee method works correctly by
        calling the relevant methods.

        1. Mock fetching of data packets
        2. Test whether the apogee predictor gets only estimated data packets and not duplicated
            data.
        """
        calls = []
        packets = []

        def fake_log(self, *args, **kwargs):
            pass

        def apogee_update(self, processor_data_packets):
            packets.append(processor_data_packets)
            calls.append("apogee update called")

        context.imu = idle_mock_imu
        context.start()

        time.sleep(0.01)

        assert not context.imu._queued_imu_packets.qsize()
        assert context.state.name == "StandbyState"
        assert context.data_processor._last_data_packet is None
        assert not context.most_recent_apogee_predictor_data_packet

        monkeypatch.setattr(context.apogee_predictor.__class__, "update", apogee_update)
        monkeypatch.setattr(logger.__class__, "log", fake_log)

        # Insert 1 raw, then 2 estimated, then 1 raw data packet:
        raw_1 = make_raw_data_packet(timestamp=time.time_ns())
        context.imu._queued_imu_packets.put(raw_1)
        time.sleep(0.001)  # Wait for queue to be filled, and airbrakes.update to process it
        context.update()
        # Check if we processed the raw data packet:
        assert list(context.imu_data_packets) == [raw_1]
        assert not context.est_data_packets
        assert len(context.processor_data_packets) == 0
        assert not context.most_recent_apogee_predictor_data_packet
        # Let's call .predict_apogee() and check if stuff was called and/or changed:
        context.predict_apogee()
        assert not calls
        assert not packets

        # Insert 2 estimated data packet:
        # first_update():
        est_1 = make_est_data_packet(
            timestamp=int(1 + 1e9),
            estPressureAlt=20.0,
            estOrientQuaternionW=0.99,
            estOrientQuaternionX=0.1,
            estOrientQuaternionY=0.2,
            estOrientQuaternionZ=0.3,
        )
        est_2 = make_est_data_packet(timestamp=int(3 + 1e9), estPressureAlt=24.0)
        context.imu._queued_imu_packets.put(est_1)
        context.imu._queued_imu_packets.put(est_2)
        time.sleep(0.001)
        context.update()
        time.sleep(0.01)
        # Check if we processed the estimated data packet:
        assert list(context.imu_data_packets) == [est_1, est_2]
        assert context.est_data_packets == [est_1, est_2]
        assert len(context.processor_data_packets) == 2
        assert context.processor_data_packets[-1].current_altitude == 2.0

        # Let's call .predict_apogee() and check if stuff was called and/or changed:
        context.predict_apogee()
        assert len(calls) == 1
        assert calls == ["apogee update called"]
        # We only send over 1 packet at a time to the apogee predictor, so even though we had 2 new
        # estimated data packets, only 1 processor data packet is sent over:
        assert len(packets) == 1
        assert packets[-1].current_altitude == 2.0

        # Insert 1 raw data packet:
        raw_2 = make_raw_data_packet(timestamp=time.time_ns())
        context.imu._queued_imu_packets.put(raw_2)
        time.sleep(0.001)
        context.update()
        # Check if we processed the raw data packet:
        assert list(context.imu_data_packets) == [raw_2]
        assert not context.est_data_packets
        assert context.processor_data_packets[-1].current_altitude == 2.0

        # Let's call .predict_apogee() and check if stuff was called and/or changed:
        context.predict_apogee()
        assert len(calls) == 1
        assert calls == ["apogee update called"]
        assert len(packets) == 1
        assert packets[-1].current_altitude == 2.0
        # That ensures that we don't send duplicate data to the predictor.

        context.stop()

    def test_airbrakes_receives_apogee_predictor_packet(
        self, context: Context, monkeypatch, random_data_mock_imu
    ):
        """
        Tests whether the airbrakes receives packets from the apogee predictor and that the
        attribute `predicted_apogee` is updated correctly.
        """
        monkeypatch.setattr(context, "imu", random_data_mock_imu)

        context.start(wait_for_start=True)
        time.sleep(0.1)

        # Need to have at least 1 processor packet, which means 1 est data packet or else apogee
        # predictor won't run
        context.est_data_packets = [make_est_data_packet()]
        context.processor_data_packets = [make_processor_data_packet()]

        # Now we will have enough packets to run the apogee predictor:
        context.predict_apogee()

        # Nothing should be fetched yet:
        assert not context.most_recent_apogee_predictor_data_packet

        time.sleep(0.1)  # sleep so apogee prediction runs
        apg_packet = context.apogee_predictor.get_prediction_data_packet()
        context.most_recent_apogee_predictor_data_packet = apg_packet

        context.stop()

        assert context.most_recent_apogee_predictor_data_packet, (
            ApogeePredictorDataPacket is not None
        )

        assert context.most_recent_apogee_predictor_data_packet.predicted_apogee is not None
        assert (
            context.most_recent_apogee_predictor_data_packet.height_used_for_prediction is not None
        )
        assert (
            context.most_recent_apogee_predictor_data_packet.vertical_velocity_meters_per_s_used_for_prediction
            is not None
        )
        assert (
            context.most_recent_apogee_predictor_data_packet.horizontal_velocity_meters_per_s_used_for_prediction
            is not None
        )
        assert (
            context.most_recent_apogee_predictor_data_packet.tilt_angle_degrees_used_for_prediction
            is not None
        )
        assert (
            context.most_recent_apogee_predictor_data_packet.angular_rate_deg_per_s_used_for_prediction
            is not None
        )

    def test_generate_data_packets(self, context):
        """
        Tests whether the airbrakes generates the correct data packets for
        logging.
        """
        context.generate_data_packets()
        assert context.context_data_packet.state == StandbyState
        assert context.context_data_packet.retrieved_imu_packets == 0
        assert context.context_data_packet.apogee_predictor_queue_size >= 0
        assert context.context_data_packet.update_timestamp_ns == pytest.approx(
            time.time_ns(), rel=1e9
        )
        assert context.servo_data_packet.servo_extension_degrees == SERVO_MIN_EXTENSION

    def test_benchmark_airbrakes_update(self, context, benchmark, random_data_mock_imu):
        """Benchmark the update method of the airbrakes system."""
        # uv managed arm64 python is still not built with JIT, thus this is commented out.
        # if _testinternalcapi.get_optimizer() is None:
        #     pytest.fail("Please run benchmarks with PYTHON_JIT=1!")
        ab = context
        ab.imu = random_data_mock_imu
        ab.start()
        time.sleep(0.05)  # Sleep a bit so that the IMU queue is being filled
        benchmark(context.update)
        ab.stop()
