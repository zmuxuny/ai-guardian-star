"""Opt-in, single-person routine sampling. No camera, model or network imports."""
import csv
import hashlib
import json
import math
from numbers import Real
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timezone, timedelta

LOCAL_TZ = timezone(timedelta(hours=8))
STATES = ('standing', 'sitting', 'lying')


def _finite(values):
    return all(isinstance(v, Real) and not isinstance(v, bool) and math.isfinite(v) for v in values)


def classify_pose(alert):
    """Conservative geometry, requiring two visible agreeing leg/torso chains.

    This heuristic requires device acceptance before rule CSV export is enabled.
    Legacy is_sitting describes stationary boxes and is intentionally ignored.
    """
    if any(alert.get(k) for k in ('fall_raw', 'fall_structure', 'fall_motion')) or 'FALL' in alert.get('status', ''):
        return 'unknown'
    points = alert.get('kpts', [])
    if len(points) != 17:
        return 'unknown'
    sides = []
    for indices in ((5, 11, 13, 15), (6, 12, 14, 16)):
        chain = [points[i] for i in indices]
        if any(len(p) != 3 or not _finite(p) or p[2] < .5 for p in chain):
            return 'unknown'
        shoulder, hip, knee, ankle = chain
        torso = [hip[i]-shoulder[i] for i in (0, 1)]
        thigh = [hip[i]-knee[i] for i in (0, 1)]
        shin = [ankle[i]-knee[i] for i in (0, 1)]
        lengths = [math.hypot(*v) for v in (torso, thigh, shin)]
        if min(lengths) < 5:
            return 'unknown'
        angle = math.degrees(math.acos(max(-1, min(1, sum(a*b for a,b in zip(thigh,shin))/(lengths[1]*lengths[2])))))
        vertical = torso[1] > 0 and abs(torso[0]) <= .6*torso[1]
        if abs(torso[0]) >= 2*abs(torso[1]) and angle >= 150:
            sides.append('lying')
        elif vertical and angle >= 155:
            sides.append('standing')
        elif vertical and 65 <= angle <= 120 and abs(thigh[0]) >= abs(thigh[1]):
            sides.append('sitting')
        else:
            sides.append('unknown')
    return sides[0] if sides[0] == sides[1] else 'unknown'


def _zone(alert, shape, zones):
    box = alert.get('box', [])
    if len(shape) < 2 or not _finite(shape[:2]) or min(shape[:2]) <= 0 or len(box) != 4 or not _finite(box):
        return 'unknown'
    x1,y1,x2,y2 = box
    if not (0 <= x1 < x2 <= shape[1] and 0 <= y1 < y2 <= shape[0]):
        return 'unknown'
    x,y = (x1+x2)/(2*shape[1]), y2/shape[0]
    matched = [name for name, (left,top,right,bottom) in zones.items() if left <= x <= right and top <= y <= bottom]
    return matched[0] if len(matched) == 1 else 'unknown'


class RoutineSampler:
    def __init__(self, config, *, wall_clock=time.time, monotonic=time.monotonic):
        self.path = Path(config['db_path']).expanduser()
        if not self.path.is_absolute():
            raise ValueError('absolute database path required')
        self.target = config.get('target_face_label', '')
        if not isinstance(self.target, str) or not self.target.startswith('known:') or not self.target[6:].strip():
            raise ValueError('registered target_face_label required')
        self.interval = config.get('interval_seconds', 10)
        if type(self.interval) is not int or self.interval not in (1, 2, 5, 10, 15, 30, 60):
            raise ValueError('interval_seconds must be an integer divisor of 60, at most 60')
        self.retention = config.get('retention_days', 7)
        if type(self.retention) is not int or not 1 <= self.retention <= 90:
            raise ValueError('retention_days must be between 1 and 90')
        self.validated = config.get('pose_validated', False)
        if type(self.validated) is not bool:
            raise ValueError('pose_validated must be boolean')
        self.zones = json.loads(json.dumps(config.get('zones', {})))
        if not isinstance(self.zones, dict) or len(self.zones) > 15:
            raise ValueError('invalid zones')
        for name, rectangle in self.zones.items():
            if (name not in ('living_room', 'bed', 'bathroom') or not isinstance(rectangle, list)
                    or len(rectangle) != 4 or not _finite(rectangle)
                    or not (0 <= rectangle[0] < rectangle[2] <= 1 and 0 <= rectangle[1] < rectangle[3] <= 1)):
                raise ValueError('invalid zone rectangle')
        signature = {'target': self.target, 'zones': self.zones, 'validated': self.validated,
                     'interval': self.interval, 'pose_algorithm': 1}
        self.signature = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
        self.output = Path(config['csv_path']).expanduser() if config.get('csv_path') else None
        if self.output and (not self.output.is_absolute() or self.output.resolve() == self.path.resolve()):
            raise ValueError('CSV must be an absolute path distinct from database')
        self.wall, self.monotonic = wall_clock, monotonic
        self._lock = threading.Lock()
        self._latest = None
        self._last_clock = None
        self._stop = threading.Event()
        self._thread = None
        self._counts = {'written': 0, 'write_errors': 0, 'export_errors': 0, 'last_quality': 'no_frame'}

    def observe(self, alerts, frame_shape, *, monotonic_at):
        # Reduce immediately: never retain image, face label, coordinates or tracker ID.
        at = self.monotonic()
        quality, zone, state = 'ok', 'unknown', 'unknown'
        if not _finite((monotonic_at,)) or monotonic_at > at or at-monotonic_at > 3:
            quality = 'stale'
        elif len(alerts) != 1:
            quality = 'no_person' if not alerts else 'multiple_people'
        elif alerts[0].get('face_label') != self.target:
            quality = 'identity_unknown'
        else:
            zone = _zone(alerts[0], frame_shape, self.zones)
            state = classify_pose(alerts[0])
            if zone == 'unknown':
                quality = 'zone_unknown'
            elif state == 'unknown':
                quality = 'pose_unknown'
            elif not self.validated:
                quality = 'pose_unvalidated'
        with self._lock:
            self._latest = (at, self.wall(), monotonic_at, zone, state, quality)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        connection = sqlite3.connect(self.path, timeout=.05)
        try:
            tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables - {'metadata', 'samples'}:
                raise ValueError('database belongs to another application')
            connection.execute('CREATE TABLE IF NOT EXISTS metadata(signature TEXT NOT NULL)')
            row = connection.execute('SELECT signature FROM metadata').fetchone()
            if row and row[0] != self.signature:
                raise ValueError('configuration changed: use a new database and CSV')
            if row is None:
                connection.execute('INSERT INTO metadata VALUES (?)', (self.signature,))
            connection.execute('CREATE TABLE IF NOT EXISTS samples('
                               'timestamp INTEGER PRIMARY KEY, recorded_at REAL NOT NULL,'
                               'observed_at REAL, age REAL, zone TEXT NOT NULL, state TEXT NOT NULL, quality TEXT NOT NULL)')
            connection.commit()
            if os.name != 'nt':
                self.path.chmod(0o600)
            return connection
        except BaseException:
            connection.close()
            raise

    def record_once(self):
        """Worker-only disk operation; returns False on I/O or database failure."""
        wall, mono = self.wall(), self.monotonic()
        if not _finite((wall, mono)):
            raise ValueError('finite clocks required')
        slot = int(wall//self.interval)*self.interval
        with self._lock:
            latest = self._latest
        zone, state, quality, observed, age = 'unknown', 'unknown', 'no_frame', None, None
        if latest:
            received, observed, inferred, zone, state, quality = latest
            age = mono-inferred
            if age < 0 or age > 3:
                quality = 'stale'
        if wall-slot > 1:
            quality = 'late_sample'
        if self._last_clock:
            previous_wall, previous_mono = self._last_clock
            if abs((wall-previous_wall)-(mono-previous_mono)) > 2:
                quality = 'clock_jump'
        self._last_clock = wall, mono
        try:
            connection = self._connect()
            try:
                with connection:
                    cursor = connection.execute('INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?,?,?)',
                                                (slot, wall, observed, age, zone, state, quality))
                    written = cursor.rowcount
                    connection.execute('DELETE FROM samples WHERE timestamp < ?', (wall-self.retention*86400,))
            finally:
                connection.close()
        except (OSError, sqlite3.Error):
            with self._lock:
                self._counts['write_errors'] += 1
            return False
        with self._lock:
            self._counts['written'] += written
            self._counts['last_quality'] = quality
        if self.output and slot % 300 == 0:
            try:
                export_csv(self.path, self.output)
            except (OSError, sqlite3.Error, ValueError):
                with self._lock:
                    self._counts['export_errors'] += 1
        return True

    def _run(self):
        while not self._stop.is_set():
            try:
                self.record_once()
            except Exception as exc:
                with self._lock:
                    self._counts['write_errors'] += 1
                    self._counts['last_error'] = type(exc).__name__
            delay = self.interval - self.wall() % self.interval + .05
            self._stop.wait(delay)

    def start(self):
        if self._thread is not None:
            raise RuntimeError('sampler already started')
        # Validate store binding before any detection callback can use the worker.
        self._connect().close()
        self._thread = threading.Thread(target=self._run, name='routine-samples', daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def snapshot(self):
        with self._lock:
            return {**self._counts, 'running': bool(self._thread and self._thread.is_alive()),
                    'pose_validated': self.validated, 'interval_seconds': self.interval}


def export_csv(database, output, start=None, end=None):
    """Atomically export valid five-minute snapshots; holes stay holes."""
    database, output = Path(database).resolve(), Path(output).resolve()
    if database == output:
        raise ValueError('CSV must not replace database')
    lower = float('-inf') if start is None else start.timestamp()
    upper = float('inf') if end is None else end.timestamp()
    if any(v is not None and v.utcoffset() is None for v in (start, end)) or lower >= upper:
        raise ValueError('timezone-aware start < end required')
    # mode=ro: a missing file must never silently become an empty database.
    connection = sqlite3.connect(database.as_uri()+'?mode=ro', uri=True, timeout=.05)
    temporary = None
    try:
        with connection:
            total = connection.execute('SELECT count(*) FROM samples WHERE timestamp >= ? AND timestamp < ?', (lower,upper)).fetchone()[0]
            if total > 800000:
                raise ValueError('export exceeds bounded sample budget')
            rows = connection.execute("SELECT timestamp,zone,state FROM samples WHERE timestamp >= ? AND timestamp < ? "
                                      "AND timestamp % 300 = 0 AND quality='ok' ORDER BY timestamp", (lower,upper))
            output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=output.parent,
                                             prefix='.'+output.name, suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                writer = csv.writer(stream)
                writer.writerow(('timestamp', 'zone', 'state'))
                count = 0
                for timestamp, zone, state in rows:
                    if zone == 'unknown' or state not in STATES:
                        continue
                    writer.writerow((datetime.fromtimestamp(timestamp, LOCAL_TZ).isoformat(), zone, state))
                    count += 1
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, output)
            temporary = None
            return {'exported': count, 'omitted': total-count}
    finally:
        connection.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def sampler_from_env(environ=None):
    environ = os.environ if environ is None else environ
    path = environ.get('AI_GUARDIAN_ROUTINE_CONFIG')
    if not path:
        return None
    sampler = RoutineSampler(json.loads(Path(path).read_text(encoding='utf-8')))
    sampler.start()
    return sampler
