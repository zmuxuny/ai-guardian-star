"""Offline public URFD frame replay: ONNX Runtime CPU reference, not OM equivalence.

Manifest is a JSON list of {clip, frame, expected, split, variant?}; frame is
zero-based. Labels/splits attach to results only after image-only inference.
No production-module imports, network, camera, audio, images or keypoint export.
"""
import argparse
import ast
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_SOURCE = REPO_ROOT / 'src' / 'ascend_main_other.py'
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from src.routine_sampling import RoutineSampler, classify_pose

FUNCTIONS = {'pre_process_stream', 'parse_predictions', 'is_person_fallen'}
CONSTANTS = {'MODEL_WIDTH', 'MODEL_HEIGHT', 'FRAME_EDGE_MARGIN', 'FALL_ASPECT_RATIO_THRESHOLD'}
VARIANTS = {'original', 'blank', 'mask_lower', 'duplicate'}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def load_pure_functions(source=PRODUCTION_SOURCE):
    """Compile only named pure functions and an explicit literal-constant allowlist."""
    tree = ast.parse(Path(source).read_text(encoding='utf-8'))
    namespace = {'np': np, 'cv2': cv2}
    selected = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in CONSTANTS:
                    namespace[target.id] = ast.literal_eval(node.value)
        if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS:
            if node.decorator_list:
                raise ValueError('unexpected production function decorator')
            selected.append(node)
    if {node.name for node in selected} != FUNCTIONS or not CONSTANTS <= namespace.keys():
        raise ValueError('production pure-function contract changed')
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(source), 'exec'), namespace)
    return namespace


def crop_urfd_rgb(combined):
    if combined is None or combined.shape != (240, 640, 3) or combined.dtype != np.uint8:
        raise ValueError('URFD input must be uint8 combined depth/RGB 640x240 BGR')
    return np.ascontiguousarray(combined[:, 320:640])


def apply_variant(rgb, variant):
    if variant not in VARIANTS:
        raise ValueError('unsupported synthetic variant')
    result = rgb.copy()
    if variant == 'blank':
        result[:] = 0
    elif variant == 'mask_lower':
        result[result.shape[0] // 2:] = 114
    elif variant == 'duplicate':
        # Explicit synthetic montage: shrink horizontally and place two copies.
        half = cv2.resize(result, (result.shape[1] // 2, result.shape[0]))
        result = np.concatenate((half, half), axis=1)
    return np.ascontiguousarray(result)


def undo_coordinates(detection, params):
    scale = params['scale']
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError('invalid letterbox scale')
    box = [(float(value) - params[pad]) / scale for value, pad in
           zip(detection['box'], ('pad_x', 'pad_y', 'pad_x', 'pad_y'))]
    points = [[(float(x) - params['pad_x']) / scale,
               (float(y) - params['pad_y']) / scale, float(conf)]
              for x, y, conf in detection['keypoints']]
    return {'box': box, 'kpts': points}


class OnnxReference:
    def __init__(self, model):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model), sess_options=options,
                                           providers=['CPUExecutionProvider'])
        inputs, outputs = self.session.get_inputs(), self.session.get_outputs()
        if (len(inputs) != 1 or inputs[0].shape != [1, 3, 640, 640]
                or inputs[0].type != 'tensor(float)' or len(outputs) != 1
                or outputs[0].shape != [1, 56, 8400]):
            raise ValueError('expected static float32 input1x3x640x640/output1x56x8400')
        self.input_name = inputs[0].name
        self.functions = load_pure_functions()
        self.runtime_version = ort.__version__

    def infer(self, rgb):
        tensor, params = self.functions['pre_process_stream'](rgb)
        if tensor is None or params is None or tensor.shape != (1, 3, 640, 640):
            raise ValueError('preprocessing failed')
        output = self.session.run(None, {self.input_name: tensor})[0]
        if output.shape != (1, 56, 8400) or not np.isfinite(output).all():
            raise ValueError('invalid model output')
        detections = self.functions['parse_predictions'](output.transpose(0, 2, 1)[0])
        alerts = []
        for detection in detections:
            alert = undo_coordinates(detection, params)
            alert['fall_structure'] = bool(self.functions['is_person_fallen'](
                alert['box'], alert['kpts'], self.functions['FALL_ASPECT_RATIO_THRESHOLD'], rgb.shape))
            alerts.append(alert)
        return alerts


def evaluate_frame(engine, combined, scratch_dir, index, variant='original'):
    """No labels, split or manifest object are accepted by this inference boundary."""
    rgb = apply_variant(crop_urfd_rgb(combined), variant)
    started = time.perf_counter()
    alerts = engine.infer(rgb)
    inference_ms = (time.perf_counter() - started) * 1000
    # Each selected frame is an independent observation, not a temporal alarm test.
    wall, mono = 1800000000.0, 100.0
    with tempfile.TemporaryDirectory(prefix='sample-', dir=str(scratch_dir)) as directory:
        database = Path(directory).resolve() / 'routine.sqlite'
        sampler = RoutineSampler({'db_path': str(database), 'target_face_label': 'known:offline',
                                  'identity_policy': 'single_person', 'interval_seconds': 1,
                                  'validated_states': ['standing', 'sitting'],
                                  'zones': {'living_room': [0, 0, 1, 1]}},
                                 wall_clock=lambda: wall, monotonic=lambda: mono,
                                 boot_id='offline-public-frame')
        try:
            sampler.observe(alerts, rgb.shape, monotonic_at=mono)
            if not sampler.record_once():
                raise RuntimeError('isolated sampler write failed')
            with closing(sqlite3.connect(database)) as connection:
                state, quality = connection.execute('SELECT state,quality FROM samples').fetchone()
        finally:
            sampler.close()
    return {'row': index, 'pred': state if quality == 'ok' else 'unknown',
            'observed_state': state, 'quality': quality,
            'detection_count': len(alerts), 'poses': [classify_pose(alert) for alert in alerts],
            'fall_structure_count': sum(bool(alert.get('fall_structure')) for alert in alerts),
            'inference_ms': round(inference_ms, 3), 'synthetic': variant != 'original'}


def attach_metadata(result, row):
    # Deliberately runs after evaluate_frame; expected never changes pixel processing.
    return {**result, 'clip': row['clip'], 'frame': row['frame'],
            'expected': row['expected'], 'split': row['split'],
            'variant': row.get('variant', 'original')}


def load_manifest(path):
    rows = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if isinstance(rows, dict):
        rows = rows['rows']
    if not isinstance(rows, list) or not rows:
        raise ValueError('manifest must contain a nonempty row list')
    for row in rows:
        if (not isinstance(row, dict) or not all(key in row for key in ('clip', 'frame', 'expected', 'split'))
                or type(row['frame']) is not int or row['frame'] < 0
                or any(not isinstance(row[key], str) or not row[key].strip()
                       for key in ('clip', 'expected', 'split'))
                or row.get('variant', 'original') not in VARIANTS):
            raise ValueError('invalid manifest row')
    return rows


def dataset_clip(root, name):
    clip = (root / name).resolve()
    if not clip.is_relative_to(root) or not clip.is_file():
        raise ValueError('clip must be a file within dataset-dir')
    return clip


def summarize(results):
    groups = {}
    for row in results:
        key = row['split'] + '/' + row['variant']
        groups.setdefault(key, []).append(row)
    return {key: {'frames': len(rows), 'pred_counts': dict(Counter(row['pred'] for row in rows)),
                  'quality_counts': dict(Counter(row['quality'] for row in rows)),
                  'confusion_expected_to_pred': dict(Counter(
                      row['expected'] + ' -> ' + row['pred'] for row in rows)),
                  'exact_label_matches': sum(row['expected'] == row['pred'] for row in rows)}
            for key, rows in groups.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('model', 'dataset-dir', 'output-dir', 'manifest'):
        parser.add_argument('--' + flag, required=True, type=Path)
    args = parser.parse_args(argv)
    model, dataset, manifest = args.model.resolve(), args.dataset_dir.resolve(), args.manifest.resolve()
    output = args.output_dir.resolve()
    if output.is_relative_to(REPO_ROOT) or output == dataset or dataset.is_relative_to(output):
        raise ValueError('output-dir must be outside repository and distinct from dataset')
    if output.exists() and any(output.iterdir()):
        raise ValueError('output-dir must be empty to preserve earlier evidence')
    rows = load_manifest(manifest)
    clips = {row['clip']: dataset_clip(dataset, row['clip']) for row in rows}
    evidence = {'kind': 'onnxruntime_cpu_reference_not_om_equivalence',
                'model_sha256': sha256(model), 'production_source_sha256': sha256(PRODUCTION_SOURCE),
                'routine_source_sha256': sha256(REPO_ROOT / 'src' / 'routine_sampling.py'),
                'runner_sha256': sha256(Path(__file__)), 'manifest_sha256': sha256(manifest),
                'clip_sha256': {name: sha256(path) for name, path in clips.items()},
                'numpy_version': np.__version__, 'opencv_version': cv2.__version__,
                'scope': 'independent selected frames; no temporal fall/identity/device/five-minute CSV coverage validation',
                'sampler': {'identity_policy': 'single_person', 'validated_states': ['standing', 'sitting'],
                            'zone': 'full_frame_living_room_test_only'},
                'synthetic_variants': {'blank': 'all RGB pixels zero',
                                       'mask_lower': 'lower RGB half filled114',
                                       'duplicate': 'two horizontally compressed copies'},
                'completed': False}
    engine = OnnxReference(model)
    evidence['onnxruntime_version'] = engine.runtime_version
    output.mkdir(parents=True, exist_ok=True)
    evidence_path = output / 'summary.json'
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    results = []
    cv2.setNumThreads(1)
    try:
        with tempfile.TemporaryDirectory(prefix='scratch-', dir=output) as scratch:
            with (output / 'frames.jsonl').open('x', encoding='utf-8') as stream:
                for index, row in enumerate(rows):
                    capture = cv2.VideoCapture(str(clips[row['clip']]))
                    try:
                        if not capture.isOpened():
                            raise ValueError('cannot open clip ' + row['clip'])
                        if not capture.set(cv2.CAP_PROP_POS_FRAMES, row['frame']):
                            raise ValueError('cannot seek clip frame')
                        ok, frame = capture.read()
                        if not ok:
                            raise ValueError('cannot decode requested frame')
                    finally:
                        capture.release()
                    result = attach_metadata(evaluate_frame(engine, frame, Path(scratch), index,
                                                            row.get('variant', 'original')), row)
                    results.append(result)
                    stream.write(json.dumps(result, ensure_ascii=False) + '\n')
                    stream.flush()
        evidence.update(completed=True, rows=len(results), groups=summarize(results))
    except Exception as error:
        evidence.update(completed=False, rows=len(results), error=type(error).__name__ + ': ' + str(error))
        raise
    finally:
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'output': str(output), 'rows': len(results), 'completed': True}))


if __name__ == '__main__':
    main()
