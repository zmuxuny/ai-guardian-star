"""Exercise actual server helpers without importing hardware or opening camera."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from src.routine_sampling import sampler_from_env

SOURCE = Path(__file__).parent/'src/ascend_board_server.py'


class IntegrationTests(unittest.TestCase):
    def helpers(self):
        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        names = {'start_routine_sampling', 'observe_routine_frame', 'stop_routine_sampling', 'routine_sampling_status'}
        definitions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        self.assertEqual(len(definitions), len(names), 'sampling hooks missing')
        namespace = {'routine_sampler': None}
        exec(compile(ast.Module(body=definitions, type_ignores=[]), str(SOURCE), 'exec'), namespace)
        return namespace

    def test_disabled_default_never_creates_store(self):
        self.assertIsNone(sampler_from_env({}))
        helpers = self.helpers()
        self.assertEqual(helpers['routine_sampling_status'](), {'enabled': False})
        helpers['observe_routine_frame']([], (480,640), 1.)
        helpers['stop_routine_sampling']()

    def test_helpers_isolate_init_observe_close_and_status_failures(self):
        helpers = self.helpers()
        # Server uses a flat deployment import, tests supply that module explicitly.
        import src.routine_sampling as module
        with patch.dict('sys.modules', {'routine_sampling': module}):
            with patch.object(module, 'sampler_from_env', side_effect=ValueError('bad private config')):
                helpers['start_routine_sampling']()
        self.assertEqual(helpers['routine_sampling_status'](), {'enabled': False, 'failed': True})
        sampler = Mock()
        helpers['routine_sampler'] = sampler
        helpers['observe_routine_frame']([], (480,640), 1.)
        sampler.observe.assert_called_once_with([], (480,640), monotonic_at=1.)
        sampler.observe.side_effect = OSError('private path')
        sampler.close.side_effect = OSError('private path')
        sampler.snapshot.side_effect = OSError('private path')
        helpers['observe_routine_frame']([], (480,640), 1.)
        helpers['stop_routine_sampling']()
        self.assertEqual(helpers['routine_sampling_status'](), {'enabled': True, 'failed': True})

    def test_actual_detection_hook_only_after_fresh_inference(self):
        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == 'observe_routine_frame']
        self.assertEqual(len(calls), 1)
        lines = SOURCE.read_text(encoding='utf-8').splitlines()
        preceding = '\n'.join(lines[calls[0].lineno-17:calls[0].lineno])
        self.assertIn('if not detector.last_frame_inferred:', preceding)
        self.assertIn('continue', preceding)
        self.assertIn('detector.last_inferred_frame_at', ast.unparse(calls[0]))
        self.assertIn('start_routine_sampling()', '\n'.join(lines))
        self.assertIn('stop_routine_sampling()', '\n'.join(lines))
        self.assertIn('"routine_sampling": routine_sampling_status()', '\n'.join(lines))


if __name__ == '__main__':
    unittest.main()
