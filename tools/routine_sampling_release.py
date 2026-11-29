"""Produce a minimal, anchor-checked server patch; never replace deployed features."""
import argparse
import ast
from pathlib import Path

HOOKS = ('start_routine_sampling', 'observe_routine_frame', 'stop_routine_sampling', 'routine_sampling_status')


def patch_detector(source):
    if 'self.latest_frame_captured_at =' in source or 'self.last_inferred_frame_at =' in source:
        raise ValueError('capture timestamp hooks already present')
    pairs = (
        ('        self.last_successful_inference_at = 0.0\n',
         '        self.last_successful_inference_at = 0.0\n'
         '        self.latest_frame_captured_at = 0.0\n        self.last_inferred_frame_at = 0.0\n'),
        ('                with self.frame_lock:\n                    self.latest_frame = frame.copy()\n',
         '                with self.frame_lock:\n                    self.latest_frame = frame.copy()\n'
         '                    self.latest_frame_captured_at = self.last_camera_frame_at\n'),
        ('                if self.latest_frame is not None:\n                    frame = self.latest_frame.copy()\n',
         '                if self.latest_frame is not None:\n                    frame = self.latest_frame.copy()\n'
         '                    self.last_inferred_frame_at = self.latest_frame_captured_at\n'),
    )
    for before,after in pairs:
        if source.count(before) != 1:
            raise ValueError('deployed capture timestamp anchor mismatch')
        source = source.replace(before, after, 1)
    compile(source, 'ascend_main_other.py', 'exec')
    return source


def patch_server(source, hook_source):
    if 'routine_sampler' in source or 'observe_routine_frame' in source:
        raise ValueError('routine hooks already present; inspect before updating')
    tree = ast.parse(hook_source)
    lines = hook_source.splitlines(keepends=True)
    definitions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in HOOKS]
    if tuple(node.name for node in definitions) != HOOKS:
        raise ValueError('expected four reviewed hook definitions')
    helpers = '\n\n\n'.join(''.join(lines[node.lineno-1:node.end_lineno]).rstrip() for node in definitions)
    pairs = (
        ('care_last_poll = 0.0\n', 'care_last_poll = 0.0\nroutine_sampler = None\n'),
        ('\ndef dispatch_care_detection(', '\n'+helpers+'\n\n\ndef dispatch_care_detection('),
        ('        "faces":           s.get("faces", []),    # 多人人脸数组\n',
         '        "faces":           s.get("faces", []),    # 多人人脸数组\n        "routine_sampling": routine_sampling_status(),\n'),
        ('    global care_audio_player\n', '    start_routine_sampling()\n\n    global care_audio_player\n'),
        ('                    if not detector.last_frame_inferred:\n'
         '                        poll_care_without_observation(care_runtime)\n                        continue\n',
         '                    if not detector.last_frame_inferred:\n'
         '                        poll_care_without_observation(care_runtime)\n                        continue\n'
         '                    observe_routine_frame(alerts, frame.shape, detector.last_inferred_frame_at)\n'),
        ('    async def shutdown_event():\n        global mic_broadcast_handle\n',
         '    async def shutdown_event():\n        global mic_broadcast_handle\n        stop_routine_sampling()\n'),
    )
    for before, after in pairs:
        if source.count(before) != 1:
            raise ValueError('deployed anchor mismatch; manual review required')
        source = source.replace(before, after, 1)
    compile(source, 'ascend_board_server.py', 'exec')
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--original', type=Path, required=True)
    parser.add_argument('--hooks', type=Path)
    parser.add_argument('--detector', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not args.detector and args.hooks is None:
        parser.error('--hooks required for server patch')
    original = args.original.read_text(encoding='utf-8')
    patched = patch_detector(original) if args.detector else patch_server(original, args.hooks.read_text(encoding='utf-8'))
    with args.output.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(patched)


if __name__ == '__main__':
    main()
