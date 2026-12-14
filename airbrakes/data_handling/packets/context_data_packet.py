"""Data produced by the coordinating flight context."""

import msgspec

from airbrakes.state import State  # noqa: TC001 (doesn't work with msgspec)


class ContextDataPacket(msgspec.Struct, array_like=True, kw_only=True):
    """Context state and IMU queue observability for a log row."""

    state: type[State]
    """
    Represents the stage of flight we are in.

    This is the state that the state machine is in.
    """

    retrieved_imu_packets: int
    """
    This is the number of packets we got from the IMU thread, in the main thread.

    This number will always be below constants.LOG_BUFFER_SIZE. If this number is on the high
    end, it indicates some performance issues with the main thread.
    """

    queued_imu_packets: int
    """
    The number of IMU data packets in the IMU queue, waiting to be fetched, by the main thread.
    """

    apogee_predictor_queue_size: int
    """
    The number of apogee predictor data packets in the apogee predictor queue, waiting to be fetched
    by the main thread.
    """

    imu_packets_per_cycle: int
    """
    The number of packets we directly fetch from the LORD IMU in the IMU thread.

    This is before we put the packets in the queue to the main thread.
    """

    update_timestamp_ns: int
    """
    The timestamp reported by the local computer at which we processed and logged this data packet.

    This is used to compare the time difference between what is reported by the IMU, and when we
    finished processing the data packet.
    """

    cpu_temperature_celsius: float | None = None
