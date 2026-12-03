import tempfile
from pathlib import Path
import unittest

import numpy as np

from tools import public_scene_replay as replay


class ReplayTests(unittest.TestCase):
    def test_urfd_crop_requires_exact_combined_geometry(self):
        image = np.zeros((240, 640, 3), dtype=np.uint8)
        image[:, 320:] = 123
        self.assertTrue(np.all(replay.crop_urfd_rgb(image) == 123))
        with self.assertRaises(ValueError):
            replay.crop_urfd_rgb(image[:, :320])

    def test_letterbox_coordinates_restore_without_clipping(self):
        det = {'box': [-2, 80, 640, 560], 'score': .9,
               'keypoints': np.array([[200, 280, .8]] * 17)}
        actual = replay.undo_coordinates(det, {'scale': 2., 'pad_x': 0, 'pad_y': 80})
        self.assertEqual(actual['box'], [-1., 0., 320., 240.])
        np.testing.assert_allclose(actual['kpts'][0], [100, 100, .8])

    def test_labels_and_split_never_reach_inference(self):
        class Engine:
            def __init__(self): self.inputs = []
            def infer(self, rgb):
                self.inputs.append(rgb.copy())
                return []
        image = np.zeros((240, 640, 3), dtype=np.uint8)
        engine = Engine()
        with tempfile.TemporaryDirectory() as directory:
            a = replay.evaluate_frame(engine, image, Path(directory), 0)
            b = replay.evaluate_frame(engine, image, Path(directory), 1)
        self.assertEqual(a['pred'], 'unknown')
        self.assertEqual(a['quality'], 'no_person')
        np.testing.assert_array_equal(engine.inputs[0], engine.inputs[1])
        # Metadata attaches only AFTER the image-only evaluation call.
        self.assertEqual(replay.attach_metadata(a, {'clip': 'a', 'frame': 0,
                         'expected': 'standing', 'split': 'test'})['expected'], 'standing')
        self.assertEqual(b['quality'], 'no_person')

    def test_ast_loader_does_not_execute_top_level(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.py'
            production = replay.PRODUCTION_SOURCE.read_text(encoding='utf-8')
            source.write_text('raise RuntimeError("side effect")\n' + production, encoding='utf-8')
            functions = replay.load_pure_functions(source)
            tensor, params = functions['pre_process_stream'](np.zeros((240, 320, 3), dtype=np.uint8))
            self.assertEqual(tensor.shape, (1, 3, 640, 640))
            self.assertEqual(params['pad_y'], 80)

    def test_sampler_uses_real_geometry_and_rejects_multiple_people(self):
        points = [[0., 0., 0.] for _ in range(17)]
        for indices, x in (((5, 11, 13, 15), 100), ((6, 12, 14, 16), 140)):
            for index, y in zip(indices, (20, 90, 145, 200)):
                points[index] = [x, y, .95]
        alert = {'box': [80, 10, 180, 220], 'kpts': points, 'fall_structure': False}

        class Engine:
            def __init__(self, count): self.count = count
            def infer(self, rgb): return [alert] * self.count

        with tempfile.TemporaryDirectory() as directory:
            image = np.zeros((240, 640, 3), dtype=np.uint8)
            valid = replay.evaluate_frame(Engine(1), image, Path(directory), 0)
            multiple = replay.evaluate_frame(Engine(2), image, Path(directory), 1)
        self.assertEqual((valid['pred'], valid['quality']), ('standing', 'ok'))
        self.assertEqual((multiple['pred'], multiple['quality']), ('unknown', 'multiple_people'))

    def test_manifest_does_not_escape_dataset_or_accept_negative_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with self.assertRaises(ValueError):
                replay.dataset_clip(root, '../outside.mp4')
            manifest = root / 'manifest.json'
            manifest.write_text('[{"clip":"a.mp4","frame":-1,"expected":"standing","split":"test"}]',
                                encoding='utf-8')
            with self.assertRaises(ValueError):
                replay.load_manifest(manifest)

    def test_unvalidated_lying_is_observed_but_not_accepted_prediction(self):
        points = [[0., 0., 0.] for _ in range(17)]
        for indices, y in (((5, 11, 13, 15), 100), ((6, 12, 14, 16), 140)):
            for index, x in zip(indices, (30, 100, 160, 220)):
                points[index] = [x, y, .95]

        class Engine:
            def infer(self, rgb):
                return [{'box': [20, 80, 240, 160], 'kpts': points, 'fall_structure': False}]

        with tempfile.TemporaryDirectory() as directory:
            result = replay.evaluate_frame(Engine(), np.zeros((240, 640, 3), dtype=np.uint8),
                                           Path(directory), 0)
        self.assertEqual(result['quality'], 'pose_unvalidated')
        self.assertEqual(result['observed_state'], 'lying')
        self.assertEqual(result['pred'], 'unknown')


if __name__ == '__main__':
    unittest.main()
