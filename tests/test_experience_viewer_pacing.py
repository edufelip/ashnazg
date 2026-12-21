import unittest

from tests.fixtures.experience.support import FakeClock, FakeFrameSource, Frame
from scripts.experience.viewer_pacing import FramePacer


class ViewerPacingTests(unittest.TestCase):
    def test_slow_source_does_not_backfill_missed_ticks_or_sample_after_deadline(self):
        clock = FakeClock()
        requests = []

        class SlowSource:
            def latest(self, *, now):
                requests.append(now)
                clock.sleep(.26)
                return Frame(len(requests), now)

        frames = list(FramePacer(SlowSource(), fps=10, clock=clock).sample_until(.75))
        self.assertEqual([round(t, 2) for t in requests], [0, .3, .6])
        self.assertEqual([frame.seq for frame in frames], [1, 2])
        self.assertAlmostEqual(frames[0].age, .26)

    def test_pacer_emits_newest_frame_at_fixed_cadence_without_input_dispatch(self):
        source = FakeFrameSource([(1, 0.00), (2, 0.01), (3, 0.02), (4, 0.05)])
        pacer = FramePacer(source, fps=20, clock=FakeClock())
        frames = list(pacer.sample_until(0.11))
        self.assertEqual([frame.seq for frame in frames], [1, 3, 4])
        self.assertEqual(source.input_calls, [])

    def test_pacer_refuses_non_monotonic_sequence(self):
        with self.assertRaisesRegex(ValueError, "monotonic"):
            list(FramePacer(FakeFrameSource([(2, 0), (1, 0.1)]), fps=30,
                            clock=FakeClock()).sample_until(0.2))

    def test_pacer_refuses_timestamp_regression_without_sequence_reset(self):
        class SequenceSource:
            def __init__(self):
                self.frames = [Frame(1, 0.1), Frame(2, 0.0)]

            def latest(self, *, now=None):
                return self.frames.pop(0) if self.frames else None

        with self.assertRaisesRegex(ValueError, "timestamp is not monotonic"):
            list(FramePacer(SequenceSource(), fps=10,
                            clock=FakeClock(now=0.2)).sample_until(0.2))

    def test_missing_source_frame_is_not_converted_to_a_frame_or_action(self):
        source = FakeFrameSource([])
        frames = list(FramePacer(source, fps=30, clock=FakeClock()).sample_until(0.1))
        self.assertEqual(frames, [])

    def test_source_sequence_reset_with_clock_reset_is_observable_not_stale(self):
        class RestartingSource:
            def __init__(self):
                self.frames = [(2, 1.0), (1, 0.5)]

            def latest(self, *, now=None):
                if not self.frames:
                    return None
                return Frame(*self.frames.pop(0))

        source = RestartingSource()
        frames = list(FramePacer(source, fps=10, clock=FakeClock(now=1.0)).sample_until(0.3))
        self.assertTrue(any(frame.reset for frame in frames))

    def test_missing_or_future_frame_timestamp_is_not_reported_as_available(self):
        class OneFrame:
            def __init__(self, frame):
                self.frame = frame

            def latest(self, *, now=None):
                frame, self.frame = self.frame, None
                return frame

        missing = OneFrame(Frame(1, None))
        pacer = FramePacer(missing, fps=10, clock=FakeClock())
        self.assertEqual(list(pacer.sample_until(0.2)), [])
        self.assertEqual(pacer.status, "unavailable")

        future = OneFrame(Frame(1, 10.0))
        pacer = FramePacer(future, fps=10, clock=FakeClock())
        self.assertEqual(list(pacer.sample_until(0.2)), [])
        self.assertEqual(pacer.status, "stale")

