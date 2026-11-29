import ast
from pathlib import Path
import unittest
from tools.routine_sampling_release import patch_server, patch_detector


class ReleaseTests(unittest.TestCase):
    def test_detector_patch_binds_timestamp_to_the_consumed_camera_frame(self):
        current = Path(__file__).parent.joinpath('src/ascend_main_other.py').read_text(encoding='utf-8')
        original = '\n'.join(line for line in current.split('\n')
                             if 'self.latest_frame_captured_at =' not in line and 'self.last_inferred_frame_at =' not in line)
        patched = patch_detector(original)
        self.assertEqual(patched, current)
        with self.assertRaises(ValueError):
            patch_detector(patched)
    def test_patch_preserves_every_existing_statement_and_handles_deployed_signature(self):
        hooks = Path(__file__).parent.joinpath('src/ascend_board_server.py').read_text(encoding='utf-8')
        # Build a pre-hook variant without depending on shallow CI Git history.
        lines = hooks.splitlines(keepends=True)
        omitted = set()
        for node in ast.parse(hooks).body:
            if isinstance(node, ast.FunctionDef) and node.name in (
                    'start_routine_sampling', 'observe_routine_frame', 'stop_routine_sampling', 'routine_sampling_status'):
                omitted.update(range(node.lineno-1, node.end_lineno))
        original = ''.join(line for index,line in enumerate(lines) if index not in omitted
                           and not any(token in line for token in ('routine_sampler = None',
                               'start_routine_sampling()', 'stop_routine_sampling()',
                               'observe_routine_frame(alerts, frame.shape,', '"routine_sampling": routine_sampling_status()')))
        original = original.replace('def dispatch_care_detection(runtime, alerts, new_events):',
                                    'def dispatch_care_detection(runtime, alerts, new_events, frame_shape=None):')
        patched = patch_server(original, hooks)
        compile(patched, 'patched.py', 'exec')
        self.assertIn('frame_shape=None', patched)
        self.assertEqual(patched.count('observe_routine_frame(alerts, frame.shape,'), 1)
        with self.assertRaises(ValueError):
            patch_server(patched, hooks)
        with self.assertRaises(ValueError):
            patch_server(original.replace('care_last_poll = 0.0', ''), hooks)


if __name__ == '__main__':
    unittest.main()
