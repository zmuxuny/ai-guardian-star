"""Recompute anonymous trial evidence; no device access or personal inputs."""
import hashlib
import json
from pathlib import Path
import statistics
import subprocess


def main():
    root = Path(__file__).resolve().parent
    load = lambda name: json.loads((root / name).read_text(encoding='utf-8'))
    live, failed = load('voice-summary-03.json'), load('voice-summary-02.json')
    post, cleanup = load('post-check.json'), load('process-cleanup.json')
    assert live['errors'] == []
    assert 'trial:TimeoutError' in failed['errors']
    assert post['production_files_equal'] and post['service_equal']
    assert not any(cleanup.values())
    for summary in (live, failed):
        assert set(summary) == {'rows', 'errors', 'monitor'}
        for row in summary['rows']:
            assert set(row) <= {'stage', 'elapsed', 'seconds', 'chars', 'frames', 'threshold', 'calibration_frames'}
    rows, samples = live['rows'], live['monitor']
    stage = lambda name: [x for x in rows if x['stage'] == name]
    assert len(stage('answered')) == 2
    assert len(stage('voice_stop')) == 1
    assert len([x for x in stage('recognized') if x['chars'] > 0]) == 3
    assert all(x['camera_connected'] and x['care_mode'] == 'off' for x in samples)
    manifest = load('source-manifest.json')
    for name, digest in manifest.items():
        blob = subprocess.check_output(['git', 'show', '4014942:' + name], cwd=root.parents[3])
        assert hashlib.sha256(blob).hexdigest() == digest, name
    result = {
        'verified_source_files': len(manifest), 'asset_files': len(load('asset-manifest.json')),
        'live_valid_inputs': 3, 'model_answers': 2, 'voice_stop': True,
        'empty_recognitions': sum(x['chars'] == 0 for x in stage('recognized')),
        'model_seconds': [x['seconds'] for x in stage('answered')],
        'synthesis_seconds': [x['seconds'] for x in stage('synthesized')],
        'duration_seconds': stage('voice_stop')[0]['elapsed'], 'samples': len(samples),
        'fps_min': min(x['fps'] for x in samples),
        'fps_mean': statistics.mean(x['fps'] for x in samples),
        'available_memory_min_gib': min(x['available'] for x in samples) / 1024**3,
        'final_errors': live['errors'], 'prior_failure_preserved': True,
        'production_equal': True, 'owned_processes_and_port_closed': True,
    }
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
