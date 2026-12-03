"""Sequential CPU reference sampling of public URFD clips at their video times.

No camera, network, production database or temporal fall/alarm evaluation.
Ephemeral database/CSV are deleted; only aggregate counts and hashes persist.
"""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

import cv2

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from tools.public_scene_replay import (OnnxReference, PRODUCTION_SOURCE, crop_urfd_rgb,
                                       dataset_clip, sha256)
from src.routine_sampling import RoutineSampler, export_csv

WALL_ORIGIN = 1800000001.0  # One second AFTER a real five-minute boundary.
MONO_ORIGIN = 100.0


def replay_frames(engine, frames, fps, stride, scratch_dir):
    """Decode sequence once; virtual clocks advance by frame_index/fps only."""
    if (not isinstance(fps, (int, float)) or not math.isfinite(fps) or fps <= 0
            or type(stride) is not int or stride < 1):
        raise ValueError('finite positive fps and positive integer stride required')
    clock = {'wall': WALL_ORIGIN, 'mono': MONO_ORIGIN}
    processed = decoded = 0
    last_slot = None
    last_pts = None
    inference_seconds = 0.
    fall_structure_frames = 0
    with tempfile.TemporaryDirectory(prefix='sequence-', dir=str(scratch_dir)) as directory:
        root = Path(directory).resolve()
        database = root / 'routine.sqlite'
        sampler = RoutineSampler({'db_path': str(database), 'target_face_label': 'known:offline',
                                  'identity_policy': 'single_person', 'interval_seconds': 1,
                                  'validated_states': ['standing', 'sitting'],
                                  'zones': {'living_room': [0, 0, 1, 1]}},
                                 wall_clock=lambda: clock['wall'],
                                 monotonic=lambda: clock['mono'], boot_id='offline-sequence')
        try:
            for index, frame in enumerate(frames):
                decoded += 1
                if index % stride:
                    continue
                pts = index / fps
                clock.update(wall=WALL_ORIGIN + pts, mono=MONO_ORIGIN + pts)
                rgb = crop_urfd_rgb(frame)
                started = time.perf_counter()
                alerts = engine.infer(rgb)
                inference_seconds += time.perf_counter() - started
                processed += 1
                last_pts = pts
                fall_structure_frames += int(any(alert.get('fall_structure') for alert in alerts))
                sampler.observe(alerts, rgb.shape, monotonic_at=clock['mono'])
                slot = int(clock['wall'])
                if slot != last_slot:
                    if not sampler.record_once():
                        raise RuntimeError('isolated sequential sample write failed')
                    last_slot = slot
            if not processed:
                raise ValueError('video contains no decoded sampled frames')
            with closing(sqlite3.connect(database)) as connection:
                sample_count = connection.execute('SELECT COUNT(*) FROM samples').fetchone()[0]
                quality = dict(connection.execute('SELECT quality,COUNT(*) FROM samples GROUP BY quality'))
                states = dict(connection.execute('SELECT state,COUNT(*) FROM samples GROUP BY state'))
            # Exercise the real export eligibility/clock/boundary code. Never publish
            # the CSV or its owner file outside this automatically deleted directory.
            exported = export_csv(database, root / 'routine.csv')
        finally:
            sampler.close()
    return {'processed_frames': processed, 'decoded_frames': decoded, 'fps': fps, 'stride': stride,
            'video_duration_seconds': decoded / fps, 'last_processed_pts_seconds': last_pts,
            'sample_count': sample_count, 'quality_counts': quality, 'state_counts': states,
            'exported_csv_rows': exported['exported'], 'omitted_csv_samples': exported['omitted'],
            'fall_structure_frames': fall_structure_frames,
            'inference_seconds': round(inference_seconds, 3)}


def decoded_frames(capture):
    while True:
        ok, frame = capture.read()
        if not ok:
            return
        yield frame


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('model', 'dataset-dir', 'output-dir'):
        parser.add_argument('--' + flag, required=True, type=Path)
    parser.add_argument('--clips', required=True, help='Comma-separated paths relative to dataset-dir')
    parser.add_argument('--stride', type=int, default=6)
    args = parser.parse_args(argv)
    names = [name.strip() for name in args.clips.split(',')]
    if not all(names) or len(names) != len(set(names)) or args.stride < 1:
        raise ValueError('unique nonempty clips and positive stride required')
    model, dataset, output = args.model.resolve(), args.dataset_dir.resolve(), args.output_dir.resolve()
    if output.is_relative_to(REPO_ROOT) or output == dataset or dataset.is_relative_to(output):
        raise ValueError('output-dir must be outside repository and distinct from dataset')
    if output.exists() and any(output.iterdir()):
        raise ValueError('output-dir must be empty')
    clips = {name: dataset_clip(dataset, name) for name in names}
    report = {'kind': 'onnxruntime_cpu_sequential_reference_not_om_equivalence',
              'scope': 'video-time sequential routine sampling; no temporal fall/alarm or identity/device acceptance',
              'clock': {'wall_origin': WALL_ORIGIN, 'monotonic_origin': MONO_ORIGIN,
                        'pts': 'zero_based_frame_index / video_fps', 'duration_stretch': False},
              'sampler': {'identity_policy': 'single_person', 'interval_seconds': 1,
                          'validated_states': ['standing', 'sitting'], 'zone': 'full_frame_test_only'},
              'model_sha256': sha256(model), 'production_source_sha256': sha256(PRODUCTION_SOURCE),
              'routine_source_sha256': sha256(REPO_ROOT / 'src' / 'routine_sampling.py'),
              'reference_runner_sha256': sha256(REPO_ROOT / 'tools' / 'public_scene_replay.py'),
              'runner_sha256': sha256(Path(__file__)),
              'clip_sha256': {name: sha256(path) for name, path in clips.items()},
              'stride': args.stride, 'completed': False, 'clips': {}}
    engine = OnnxReference(model)
    report.update(onnxruntime_version=engine.runtime_version, opencv_version=cv2.__version__)
    cv2.setNumThreads(1)
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / 'sequence-summary.json'
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        with tempfile.TemporaryDirectory(prefix='scratch-', dir=output) as scratch:
            for name, clip in clips.items():
                capture = cv2.VideoCapture(str(clip))
                try:
                    if not capture.isOpened():
                        raise ValueError('cannot open ' + name)
                    fps = capture.get(cv2.CAP_PROP_FPS)
                    metadata_count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
                    result = replay_frames(engine, decoded_frames(capture), fps, args.stride, Path(scratch))
                    if metadata_count > 0 and result['decoded_frames'] != int(round(metadata_count)):
                        raise ValueError('decoded frame count differs from video metadata for ' + name)
                    report['clips'][name] = result
                finally:
                    capture.release()
                report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        report['completed'] = True
    except Exception as error:
        report['error'] = type(error).__name__ + ': ' + str(error)
        raise
    finally:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'output': str(report_path), 'clips': len(clips), 'completed': True}))


if __name__ == '__main__':
    main()
