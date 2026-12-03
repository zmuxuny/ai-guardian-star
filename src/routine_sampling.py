"""Opt-in, single-person routine sampling. No camera, model or network imports."""
import csv
import hashlib
from itertools import permutations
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
POSE_ALGORITHM = 3
MAX_BOOT_GAP_SECONDS = 300


def _system_boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text(encoding='ascii').strip()
    except OSError:
        # Without a boot UUID, retain the monotonic domain conservatively. A reset
        # or an inconsistent wall offset will quarantine rather than erase history.
        return os.name+'-monotonic-domain'


def _ownership(connection):
    rows = connection.execute('SELECT signature FROM metadata').fetchall()
    if len(rows) != 1:
        raise ValueError('database ownership is missing or ambiguous')
    return rows[0][0]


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
    if not hasattr(points, '__len__') or len(points) != 17:
        return 'unknown'
    sides = []
    for indices in ((5, 11, 13, 15), (6, 12, 14, 16)):
        chain = [points[i] for i in indices]
        if any(not hasattr(p, '__len__') or len(p) != 3 or not _finite(p) or not .5 <= p[2] <= 1 for p in chain):
            return 'unknown'
        shoulder, hip, knee, ankle = chain
        torso = [hip[i]-shoulder[i] for i in (0, 1)]
        thigh = [hip[i]-knee[i] for i in (0, 1)]
        shin = [ankle[i]-knee[i] for i in (0, 1)]
        lengths = [math.hypot(*v) for v in (torso, thigh, shin)]
        if min(lengths[0], lengths[2]) < 5:
            return 'unknown'
        # A frontal seated thigh may project to a point; its knee angle is then
        # undefined. Keep that case out of angle-based standing/side/lying rules.
        angle = (math.degrees(math.acos(max(-1, min(1, sum(a*b for a,b in zip(thigh,shin))/(lengths[1]*lengths[2])))))
                 if lengths[1] >= 5 else None)
        vertical = torso[1] > 0 and abs(torso[0]) <= .6*torso[1]
        evidence = set()
        if (angle is not None and abs(torso[0]) >= 2*abs(torso[1]) and angle >= 150
                and abs(thigh[0]) >= 2*abs(thigh[1]) and abs(shin[0]) >= 2*abs(shin[1])
                and torso[0] * (knee[0]-hip[0]) > 0):
            evidence.add('lying')
        if (vertical and lengths[1]/lengths[2] <= .55
              and .65 <= lengths[2]/lengths[0] <= 1.5
              and -.15*lengths[0] <= knee[1]-hip[1] <= .6*lengths[0]
              and shin[1] > 0 and abs(shin[0]) <= .3*shin[1]):
            # Frontal sitting foreshortens the projected thigh. A straight-looking
            # knee alone cannot distinguish this from standing; require the short
            # thigh and long, vertical lower leg on both sides instead.
            evidence.add('frontal_sitting')
        if (angle is not None and vertical and angle >= 155 and knee[1] > hip[1] and ankle[1] > knee[1]
              and lengths[1]/lengths[2] >= .7
              and abs(knee[0]-hip[0]) <= .6*(knee[1]-hip[1])
              and abs(ankle[0]-knee[0]) <= .6*(ankle[1]-knee[1])):
            evidence.add('standing')
        if angle is not None and vertical and 65 <= angle <= 120 and abs(thigh[0]) >= abs(thigh[1]):
            evidence.add('side_sitting')
        if (angle is not None and vertical and 45 <= angle < 65
                and thigh[1] > 0 and abs(thigh[0]) >= 2*thigh[1]
                and shin[1] > 0 and abs(shin[0]) <= .3*shin[1]
                and .7 <= lengths[1]/lengths[2] <= 1.4
                and .65 <= lengths[2]/lengths[0] <= 1.5):
            # Knees above the hips (e.g. a low seat) project an acute knee angle.
            # Require this distinct evidence on both sides; do not widen the
            # generic side-sitting angle range or mix it with frontal evidence.
            evidence.add('raised_knee_sitting')
        sides.append(evidence)
    common = sides[0] & sides[1]
    if common & {'frontal_sitting', 'side_sitting', 'raised_knee_sitting'}:
        return 'sitting'
    if common == {'standing'}:
        return 'standing'
    if common == {'lying'}:
        return 'lying'
    return 'unknown'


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
    def __init__(self, config, *, wall_clock=time.time, monotonic=time.monotonic, boot_id=None):
        self.path = Path(config['db_path']).expanduser()
        if not self.path.is_absolute():
            raise ValueError('absolute database path required')
        self.target = config.get('target_face_label', '')
        if not isinstance(self.target, str) or not self.target.startswith('known:') or not self.target[6:].strip():
            raise ValueError('registered target_face_label required')
        self.identity_policy = config.get('identity_policy', 'face')
        if self.identity_policy not in ('face', 'single_person'):
            raise ValueError('identity_policy must be face or explicit single_person trial')
        self.interval = config.get('interval_seconds', 10)
        if type(self.interval) is not int or self.interval not in (1, 2, 5, 10, 15, 30, 60):
            raise ValueError('interval_seconds must be an integer divisor of 60, at most 60')
        self.retention = config.get('retention_days', 7)
        if type(self.retention) is not int or not 1 <= self.retention <= 90:
            raise ValueError('retention_days must be between 1 and 90')
        self.validated = config.get('validated_states', [])
        if (not isinstance(self.validated, list) or any(s not in STATES for s in self.validated)
                or len(set(self.validated)) != len(self.validated) or 'pose_validated' in config):
            raise ValueError('validated_states must list individually accepted states')
        self.validated = tuple(self.validated)
        self.zones = json.loads(json.dumps(config.get('zones', {})))
        if not isinstance(self.zones, dict) or len(self.zones) > 15:
            raise ValueError('invalid zones')
        for name, rectangle in self.zones.items():
            if (name not in ('living_room', 'bed', 'bathroom') or not isinstance(rectangle, list)
                    or len(rectangle) != 4 or not _finite(rectangle)
                    or not (0 <= rectangle[0] < rectangle[2] <= 1 and 0 <= rectangle[1] < rectangle[3] <= 1)):
                raise ValueError('invalid zone rectangle')
        signature = {'target': self.target, 'zones': self.zones, 'validated': self.validated,
                     'interval': self.interval, 'pose_algorithm': POSE_ALGORITHM}
        if self.identity_policy != 'face':
            signature['identity_policy'] = self.identity_policy
        # Accept equivalent legacy list orders without changing their stored hash
        # or CSV binding. New datasets claim a canonical hash.
        self._signatures = set()
        for ordering in permutations(self.validated):
            variant = {**signature, 'validated': ordering}
            self._signatures.add(hashlib.sha256(json.dumps(variant, sort_keys=True).encode()).hexdigest())
        signature['validated'] = sorted(self.validated)
        self.signature = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
        reset = config.get('clock_reset_token')
        if reset is not None and (not isinstance(reset,str) or not reset.strip() or len(reset)>128):
            raise ValueError('clock_reset_token must be a nonblank verification identifier')
        self._reset_hash = hashlib.sha256(reset.encode()).hexdigest() if reset is not None else ''
        if boot_id is not None and (not isinstance(boot_id,str) or not boot_id):
            raise ValueError('invalid boot identity')
        self._boot = boot_id
        self.output = Path(config['csv_path']).expanduser() if config.get('csv_path') else None
        if self.output and (not self.output.is_absolute() or self.output.resolve() == self.path.resolve()):
            raise ValueError('CSV must be an absolute path distinct from database')
        self.wall, self.monotonic = wall_clock, monotonic
        self._lock = threading.Lock()
        self._latest = None
        self._stop = threading.Event()
        self._thread = None
        self._counts = {'written': 0, 'write_errors': 0, 'export_errors': 0,
                        'last_quality': 'no_frame', 'storage_ready': False, 'clock_quarantined': False}

    def observe(self, alerts, frame_shape, *, monotonic_at):
        try:
            self._observe(alerts, frame_shape, monotonic_at=monotonic_at)
        except Exception:
            # A malformed NEW frame must invalidate the previous valid snapshot.
            at = self.monotonic()
            with self._lock:
                self._latest = (at, self.wall(), at, 'unknown', 'unknown', 'invalid_observation')

    def _observe(self, alerts, frame_shape, *, monotonic_at):
        # Reduce immediately: never retain image, face label, coordinates or tracker ID.
        at = self.monotonic()
        quality, zone, state = 'ok', 'unknown', 'unknown'
        if not _finite((monotonic_at,)) or monotonic_at > at or at-monotonic_at > 3:
            quality = 'stale'
        elif len(alerts) != 1:
            quality = 'no_person' if not alerts else 'multiple_people'
        elif self.identity_policy == 'face' and alerts[0].get('face_label') != self.target:
            quality = 'identity_unknown'
        else:
            zone = _zone(alerts[0], frame_shape, self.zones)
            try:
                state = classify_pose(alerts[0])
                points = alerts[0].get('kpts')
                if state != 'unknown' and any(not (0 <= p[0] <= frame_shape[1] and 0 <= p[1] <= frame_shape[0])
                                              for p in points if p[2] >= .5):
                    state = 'unknown'
            except (TypeError, ValueError, IndexError, OverflowError):
                state = 'unknown'
            if zone == 'unknown':
                quality = 'zone_unknown'
            elif state == 'unknown':
                quality = 'pose_unknown'
            elif state not in self.validated:
                quality = 'pose_unvalidated'
        with self._lock:
            self._latest = (at, self.wall(), monotonic_at, zone, state, quality)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        connection = sqlite3.connect(self.path, timeout=.05)
        try:
            connection.execute('BEGIN IMMEDIATE')
            tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables - {'metadata', 'samples', 'clock_state', 'clock_resets'}:
                raise ValueError('database belongs to another application')
            connection.execute('CREATE TABLE IF NOT EXISTS metadata('
                               'singleton INTEGER PRIMARY KEY CHECK(singleton=1),signature TEXT NOT NULL)')
            rows = connection.execute('SELECT signature FROM metadata').fetchall()
            if len(rows)>1:
                raise ValueError('database ownership is ambiguous')
            if not rows and (('samples' in tables and connection.execute('SELECT 1 FROM samples LIMIT 1').fetchone())
                             or ('clock_state' in tables and connection.execute('SELECT 1 FROM clock_state LIMIT 1').fetchone())
                             or ('clock_resets' in tables and connection.execute('SELECT 1 FROM clock_resets LIMIT 1').fetchone())):
                raise ValueError('database ownership is missing for existing history')
            if rows and rows[0][0] not in self._signatures:
                raise ValueError('configuration changed: use a new database and CSV')
            columns = {r[1] for r in connection.execute('PRAGMA table_info(metadata)')}
            if columns == {'signature'}:
                connection.execute('ALTER TABLE metadata RENAME TO metadata_previous')
                connection.execute('CREATE TABLE metadata(singleton INTEGER PRIMARY KEY CHECK(singleton=1),signature TEXT NOT NULL)')
                if rows:
                    connection.execute('INSERT INTO metadata VALUES (1,?)',(rows[0][0],))
                connection.execute('DROP TABLE metadata_previous')
            elif columns != {'singleton','signature'}:
                raise ValueError('unsupported ownership schema')
            if not rows:
                connection.execute('INSERT INTO metadata VALUES (1,?)', (self.signature,))
            connection.execute('CREATE TABLE IF NOT EXISTS samples('
                               'timestamp INTEGER PRIMARY KEY, recorded_at REAL NOT NULL,'
                               'observed_at REAL, age REAL, zone TEXT NOT NULL, state TEXT NOT NULL, quality TEXT NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS clock_state('
                               'singleton INTEGER PRIMARY KEY CHECK(singleton=1),boot_id TEXT NOT NULL,'
                               'anchor_wall REAL NOT NULL,anchor_mono REAL NOT NULL,last_trusted_wall REAL NOT NULL,'
                               'last_mono REAL NOT NULL,quarantined INTEGER NOT NULL,reset_hash TEXT NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS clock_resets(reset_hash TEXT PRIMARY KEY NOT NULL)')
            connection.commit()
            if os.name != 'nt':
                self.path.chmod(0o600)
            return connection
        except BaseException:
            connection.rollback()
            connection.close()
            raise

    def _clock_status(self, connection, wall, mono):
        """Called inside the sample's writer transaction; trust survives processes."""
        boot = self._boot or _system_boot_id()
        row = connection.execute('SELECT boot_id,anchor_wall,anchor_mono,last_trusted_wall,last_mono,quarantined,reset_hash '
                                 'FROM clock_state WHERE singleton=1').fetchone()
        if row is None:
            legacy = connection.execute('SELECT MAX(timestamp) FROM samples').fetchone()[0]
            if legacy is None:
                row = (boot,wall,mono,wall,mono,0,self._reset_hash)
            else:
                # A legacy record has no verifiable monotonic anchor. Preserve it
                # until the operator independently checks time and supplies a token.
                row = ('legacy-unverified',float(legacy),mono,float(legacy),mono,1,'')
        saved_boot,anchor_wall,anchor_mono,trusted_wall,last_mono,was_quarantined,reset_hash = row
        if not _finite((anchor_wall,anchor_mono,trusted_wall,last_mono)):
            raise ValueError('invalid persisted clock state')
        # Never let an old configuration replay A after a later verification B.
        # Both migration and token consumption share the sample's writer lock.
        if reset_hash:
            connection.execute('INSERT OR IGNORE INTO clock_resets VALUES (?)',(reset_hash,))
        verified_reset = False
        if self._reset_hash:
            claimed = connection.execute('INSERT OR IGNORE INTO clock_resets VALUES (?)',(self._reset_hash,))
            verified_reset = claimed.rowcount == 1
        same_boot = saved_boot == boot and mono >= last_mono
        short_reboot = (not same_boot and not was_quarantined and 0 <= wall-trusted_wall <= MAX_BOOT_GAP_SECONDS)
        if verified_reset or short_reboot:
            saved_boot,anchor_wall,anchor_mono,last_mono = boot,wall,mono,mono
            reset_hash = self._reset_hash if verified_reset else reset_hash
            same_boot = True
        if same_boot:
            expected = anchor_wall+mono-anchor_mono
            quarantined = abs(wall-expected)>2
            last_mono = mono
        else:
            expected,quarantined = trusted_wall,True
        if not quarantined:
            trusted_wall = wall
        connection.execute('INSERT OR REPLACE INTO clock_state VALUES (1,?,?,?,?,?,?,?)',
                           (saved_boot,anchor_wall,anchor_mono,trusted_wall,last_mono,int(quarantined),reset_hash))
        return expected,quarantined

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
        try:
            connection = self._connect()
            try:
                with connection:
                    connection.execute('BEGIN IMMEDIATE')
                    expected_wall,quarantined = self._clock_status(connection,wall,mono)
                    if quarantined:
                        quality = 'clock_jump'
                        slot = int(expected_wall//self.interval)*self.interval
                    cursor = connection.execute('INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?,?,?)',
                                                (slot, wall, observed, age, zone, state, quality))
                    written = cursor.rowcount
                    if not quarantined:
                        connection.execute('DELETE FROM samples WHERE timestamp < ?', (wall-self.retention*86400,))
            finally:
                connection.close()
        except (OSError, sqlite3.Error):
            with self._lock:
                self._counts['write_errors'] += 1
                self._counts['storage_ready'] = False
            return False
        with self._lock:
            self._counts['written'] += written
            self._counts['last_quality'] = quality
            self._counts['storage_ready'] = True
            self._counts['clock_quarantined'] = quarantined
        if self.output and slot % 300 == 0 and not quarantined:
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
        self._thread = threading.Thread(target=self._run, name='routine-samples', daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def snapshot(self):
        with self._lock:
            return {**self._counts, 'running': bool(self._thread and self._thread.is_alive()),
                    'validated_states': list(self.validated), 'interval_seconds': self.interval,
                    'identity_policy': self.identity_policy}


def _claim_csv_owner(owner, output, binding):
    if owner.exists():
        if owner.is_symlink() or json.loads(owner.read_text(encoding='utf-8')) != binding:
            raise ValueError('CSV ownership mismatch')
        return
    if output.exists():
        raise ValueError('existing file is not an owned routine CSV')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=owner.parent,
                                         prefix='.'+output.name+'.owner-',delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(binding,stream,sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        # Publish a complete inode without replacing another dataset's claim.
        try:
            os.link(temporary,owner)
        except FileExistsError:
            if owner.is_symlink() or json.loads(owner.read_text(encoding='utf-8')) != binding:
                raise ValueError('CSV ownership mismatch')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def export_csv(database, output, start=None, end=None):
    """Atomically export valid five-minute snapshots; holes stay holes."""
    if Path(output).is_symlink():
        raise ValueError('CSV symlinks are not supported')
    database, output = Path(database).resolve(), Path(output).resolve()
    if database == output or output.suffix != '.csv':
        raise ValueError('CSV must have .csv extension and not replace database')
    lower = float('-inf') if start is None else start.timestamp()
    upper = float('inf') if end is None else end.timestamp()
    if any(v is not None and v.utcoffset() is None for v in (start, end)) or lower >= upper:
        raise ValueError('timezone-aware start < end required')
    # mode=ro: a missing file must never silently become an empty database.
    connection = sqlite3.connect(database.as_uri()+'?mode=ro', uri=True, timeout=.05)
    temporary = None
    try:
        with connection:
            connection.execute('BEGIN')
            signature = _ownership(connection)
            clocks = connection.execute('SELECT quarantined FROM clock_state WHERE singleton=1').fetchall()
            if len(clocks)!=1 or clocks[0][0]:
                raise ValueError('clock is unverified or quarantined; CSV publication paused')
            total = connection.execute('SELECT count(*) FROM samples WHERE timestamp >= ? AND timestamp < ?', (lower,upper)).fetchone()[0]
            if total > 8000000:
                raise ValueError('export exceeds bounded sample budget')
            rows = connection.execute("SELECT timestamp,zone,state FROM samples WHERE timestamp >= ? AND timestamp < ? "
                                      "AND timestamp % 300 = 0 AND quality='ok' ORDER BY timestamp", (lower,upper))
            output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            owner = output.with_name('.'+output.name+'.routine-owner.json')
            binding = {'database': str(database),'configuration': signature}
            _claim_csv_owner(owner,output,binding)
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
    if sampler.output and sampler.output.resolve() == Path(path).resolve():
        raise ValueError('CSV must not replace configuration')
    sampler.start()
    return sampler
