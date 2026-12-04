from pathlib import Path
import tempfile
import unittest

import numpy as np

from tools import public_sequence_replay as replay


class StandingEngine:
    def infer(self, image):
        points = [[0., 0., 0.] for _ in range(17)]
        for indices, x in (((5, 11, 13, 15), 100), ((6, 12, 14, 16), 140)):
            for index, y in zip(indices, (20, 90, 145, 200)):
                points[index] = [x, y, .95]
        return [{'box': [80, 10, 180, 220], 'kpts': points, 'fall_structure': False}]


class SequenceTests(unittest.TestCase):
    def test_short_clip_does_not_stretch_time_or_invent_csv_boundary(self):
        frame = np.zeros((240, 640, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as directory:
            result = replay.replay_frames(StandingEngine(), iter([frame] * 12), 30., 2, Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(result['processed_frames'], 6)
        self.assertAlmostEqual(result['video_duration_seconds'], .4)
        self.assertEqual(result['sample_count'], 1)
        self.assertEqual(result['exported_csv_rows'], 0)
        self.assertEqual(result['last_processed_pts_seconds'], 10 / 30)

    def test_real_five_minute_boundary_exports_once_with_positive_clock(self):
        frame = np.zeros((240, 640, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as directory:
            result = replay.replay_frames(StandingEngine(), iter([frame] * 300), 1., 1, Path(directory))
        self.assertEqual(result['video_duration_seconds'], 300)
        self.assertEqual(result['sample_count'], 300)
        self.assertEqual(result['exported_csv_rows'], 1)
        self.assertEqual(result['quality_counts'], {'ok': 300})
        self.assertEqual(result['state_counts'], {'standing': 300})

    def test_invalid_fps_or_stride_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            for fps, stride in ((0, 6), (float('nan'), 6), (30, 0), (30, True)):
                with self.assertRaises(ValueError):
                    replay.replay_frames(StandingEngine(), iter([]), fps, stride, Path(directory))


if __name__ == '__main__':
    unittest.main()
