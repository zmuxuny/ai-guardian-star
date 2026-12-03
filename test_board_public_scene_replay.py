import unittest
from tools.board_public_scene_replay import input_contract, read_indexed_frame


class BoardInputTests(unittest.TestCase):
    def test_refused_seek_never_reads_and_mislabels_a_different_frame(self):
        class Capture:
            def set(self, prop, frame): return False
            def read(self): raise AssertionError('must not read a wrongly positioned frame')
        with self.assertRaisesRegex(ValueError, 'refused'):
            read_indexed_frame(Capture(), 42)

    def test_metadata_determines_layout_and_dtype_before_execute(self):
        layout, dtype = input_contract([1, 640, 640, 3], 1, 1, 2457600)
        self.assertEqual(layout, 'NHWC')
        self.assertEqual(dtype.__name__, 'float16')
        layout, dtype = input_contract([1, 3, 640, 640], 0, 0, 4915200)
        self.assertEqual((layout, dtype.__name__), ('NCHW', 'float32'))

    def test_reject_mismatched_bytes_format_dynamic_or_unknown_dtype(self):
        for dims, dtype, fmt, size in [([1,3,640,640],0,0,2457600),
                                       ([1,640,640,3],1,0,2457600),
                                       ([-1,3,640,640],0,0,4915200),
                                       ([1,3,640,640],2,0,4915200)]:
            with self.assertRaises(ValueError):
                input_contract(dims, dtype, fmt, size)


if __name__ == '__main__':
    unittest.main()
