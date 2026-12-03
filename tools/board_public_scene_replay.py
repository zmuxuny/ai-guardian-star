"""Isolated board OM replay. No camera, identity, MQTT or production DB writes.

Run with the service's SDK environment. Source/model paths must be the deployed
pose files, not an imported detector instance. No ACL device reset is performed.
"""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import time
import urllib.request

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.public_scene_replay import (load_pure_functions, undo_coordinates,
    load_manifest, dataset_clip, evaluate_frame, attach_metadata, summarize, sha256)


def input_contract(dims, dtype, fmt, size):
    layout = {(1,3,640,640): 'NCHW', (1,640,640,3): 'NHWC'}.get(tuple(dims))
    types = {0: np.float32, 1: np.float16}
    if layout is None or dtype not in types or fmt not in (0,1,2):
        raise ValueError('unsupported static OM input contract')
    if fmt != 2 and fmt != {'NCHW': 0, 'NHWC': 1}[layout]:
        raise ValueError('input format contradicts dimensions')
    if int(np.prod(dims)) * np.dtype(types[dtype]).itemsize != size:
        raise ValueError('input bytes contradict shape/dtype')
    return layout, types[dtype]


def health():
    with urllib.request.urlopen('http://127.0.0.1:5000/api/stats', timeout=3) as response:
        data = json.load(response)
    return {k: data.get(k) for k in ('fps','camera_connected','mqtt_connected')}


def read_indexed_frame(capture, frame_index):
    if not capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index):
        raise ValueError('video backend refused requested frame position')
    return capture.read()


class OmReference:
    def __init__(self, model, source):
        import acl
        from acllite_model import AclLiteModel
        self.acl, self.context, self.model = acl, None, None
        self.functions = load_pure_functions(source)
        self.metadata = {}
        self.initialized = False
        try:
            if acl.init() != 0:
                raise RuntimeError('ACL init failed')
            self.initialized = True
            if acl.rt.set_device(0) != 0:
                raise RuntimeError('ACL set_device failed')
            self.context, ret = acl.rt.create_context(0)
            if ret != 0:
                raise RuntimeError('ACL context failed')
            self.model = AclLiteModel(str(model))
            desc = self.model._model_desc
            if acl.mdl.get_num_inputs(desc) != 1 or acl.mdl.get_num_outputs(desc) != 1:
                raise ValueError('expected one pose input and output')
            dims, ret = acl.mdl.get_input_dims(desc, 0)
            if ret != 0:
                raise RuntimeError('input dimensions unavailable')
            dtype = acl.mdl.get_input_data_type(desc, 0)
            fmt = acl.mdl.get_input_format(desc, 0)
            self.size = acl.mdl.get_input_size_by_index(desc, 0)
            self.layout, self.dtype = input_contract(dims['dims'], dtype, fmt, self.size)
            self.metadata = {'dims': dims['dims'], 'dtype': dtype, 'format': fmt,
                             'bytes': self.size, 'layout': self.layout,
                             'numpy_dtype': self.dtype.__name__}
        except BaseException:
            self.close()
            raise

    def infer(self, rgb):
        tensor, params = self.functions['pre_process_stream'](
            rgb, input_dtype=self.dtype, input_layout=self.layout)
        if tensor is None or tensor.nbytes != self.size or not tensor.flags.c_contiguous:
            raise ValueError('preprocessed tensor violates OM contract')
        output = self.model.execute([tensor])
        if not output or len(output) != 1:
            raise RuntimeError('OM returned no pose tensor')
        output = np.asarray(output[0])
        if not np.isfinite(output).all():
            raise ValueError('nonfinite OM output')
        if output.shape == (1,56,8400):
            output = output.transpose(0,2,1)
        if output.shape != (1,8400,56):
            raise ValueError('unexpected pose output shape: '+str(output.shape))
        alerts = []
        for detection in self.functions['parse_predictions'](output[0]):
            alert = undo_coordinates(detection, params)
            alert['fall_structure'] = bool(self.functions['is_person_fallen'](
                alert['box'], alert['kpts'], self.functions['FALL_ASPECT_RATIO_THRESHOLD'], rgb.shape))
            alerts.append(alert)
        return alerts

    def close(self):
        if self.model is not None:
            # This deployed SDK omits input allocation cleanup from destroy().
            if self.model._input_dataset:
                self.model._release_dataset(self.model._input_dataset)
                self.model._input_dataset = None
            for item in self.model._input_buffer:
                if item['addr']:
                    self.acl.rt.free(item['addr'])
                    item['addr'] = None
            self.model.destroy()
            self.model = None
        if self.context:
            self.acl.rt.destroy_context(self.context)
            self.context = None
        if self.initialized:
            self.acl.finalize()
            self.initialized = False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('model','source','dataset-dir','output-dir','manifest'):
        parser.add_argument('--'+flag, required=True, type=Path)
    args = parser.parse_args()
    output, dataset = args.output_dir.resolve(), args.dataset_dir.resolve()
    if output.is_relative_to(ROOT) or dataset.is_relative_to(output):
        raise ValueError('output must be outside candidate code and not contain dataset')
    if output.exists() and any(output.iterdir()):
        raise ValueError('preserve earlier output; use an empty directory')
    rows = load_manifest(args.manifest)
    clips = {r['clip']: dataset_clip(dataset, r['clip']) for r in rows}
    baseline = health()
    if (not baseline['camera_connected'] or not baseline['mqtt_connected']
            or not isinstance(baseline['fps'], (int,float)) or baseline['fps'] < 5):
        raise RuntimeError('production health baseline not ready')
    output.mkdir(parents=True, exist_ok=True)
    summary = {'kind':'deployed_om_isolated_single_frame_replay', 'completed':False,
               'model_sha256':sha256(args.model), 'production_source_sha256':sha256(args.source),
               'runner_sha256':sha256(Path(__file__)), 'manifest_sha256':sha256(args.manifest),
               'routine_source_sha256':sha256(ROOT/'src/routine_sampling.py'),
               'clip_sha256':{n:sha256(p) for n,p in clips.items()},
               'baseline':baseline, 'health':[], 'scope':'single-frame structure and routine sampling; no temporal alarm or face acceptance'}
    engine, results, low = None, [], 0
    try:
        engine = OmReference(args.model, args.source)
        summary['input_contract'] = engine.metadata
        with tempfile.TemporaryDirectory(prefix='isolated-', dir=output) as scratch:
            for i, row in enumerate(rows):
                started = time.monotonic()
                capture = cv2.VideoCapture(str(clips[row['clip']]))
                try:
                    ok, combined = read_indexed_frame(capture, row['frame'])
                    if not ok:
                        raise ValueError('frame unavailable')
                finally:
                    capture.release()
                result = attach_metadata(evaluate_frame(engine, combined, Path(scratch), i,
                                         row.get('variant','original')), row)
                results.append(result)
                current = health()
                summary['health'].append(current)
                low = low+1 if current['fps'] < .7*baseline['fps'] else 0
                if not current['camera_connected'] or not current['mqtt_connected'] or low >= 3:
                    raise RuntimeError('production health guard stopped replay')
                time.sleep(max(0, 1-(time.monotonic()-started)))
        summary.update(completed=True, rows=len(results), groups=summarize(results))
    except BaseException as error:
        summary['error'] = type(error).__name__+': '+str(error)
        raise
    finally:
        if engine:
            engine.close()
        (output/'frames.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in results))
        (output/'summary.json').write_text(json.dumps(summary,indent=2))
    print(json.dumps({'completed':True,'rows':len(results),'input_contract':engine.metadata}))


if __name__ == '__main__':
    main()
