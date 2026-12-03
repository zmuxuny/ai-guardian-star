"""Board preflight, resource monitoring and owned model process for voice trials."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import tarfile
import threading
import time
import urllib.request

from src.offline_voice_core import ResourceGuard


def socket_state():
    return subprocess.check_output(['ss', '-Htn', 'state', 'established', 'sport', '=', ':5000'],
                                   text=True, timeout=3).strip()


def check_exclusive(operator_ready, state, safe_peers=()):
    if not operator_ready or state is None:
        raise RuntimeError('operator and socket checks required')
    for line in state.splitlines():
        if len(line.split()) != 4 or line.split()[3] not in safe_peers:
            raise RuntimeError('unclassified or intercom TCP connection')
    return True


class RouteClassifier:
    """Bounded transient HTTP metadata; unknown/upgrade traffic stays denied."""
    def __init__(self):
        self.lock = threading.Lock()
        self.safe = set()
        self.pending = {}
        self.blocked = set()
        self.next_sequence = {}

    def feed(self, peer, payload, sequence=None):
        with self.lock:
            if peer in self.blocked:
                return
            if sequence is not None:
                expected = self.next_sequence.get(peer, sequence)
                distance = (sequence - expected) & 0xffffffff
                if distance:
                    old_bytes = (expected - sequence) & 0xffffffff
                    if distance >= 0x80000000 and old_bytes >= len(payload):
                        return  # Complete retransmission carries no new bytes.
                    self.safe.discard(peer)
                    self.blocked.add(peer)  # Gap/overlap cannot prove HTTP boundaries.
                    return
                self.next_sequence[peer] = (sequence + len(payload)) & 0xffffffff
            self.safe.discard(peer)
            data = self.pending.pop(peer, b'') + payload
            if len(self.next_sequence) + len(self.blocked) > 256:
                raise RuntimeError('too many observed connections')
            if not data.startswith(b'GET ') and not b'GET '.startswith(data):
                self.blocked.add(peer)
                return
            line = data.split(b'\r\n', 1)[0]
            if b'\r\n\r\n' not in data:
                if len(data) <= 4096:
                    self.pending[peer] = data
                else:
                    self.blocked.add(peer)
                return
            headers, extra = data.split(b'\r\n\r\n', 1)
            if extra or b'upgrade' in headers.lower() or b'content-length:' in headers.lower() or b'transfer-encoding:' in headers.lower():
                self.blocked.add(peer)
                return
            parts = line.split(b' ')
            if (len(parts) == 3 and parts[0] == b'GET' and parts[2] in {b'HTTP/1.0', b'HTTP/1.1'}
                    and parts[1].split(b'?', 1)[0] in {b'/', b'/api/stats', b'/video_feed', b'/video_frame'}):
                self.safe.add(peer)
            else:
                self.blocked.add(peer)

    def remove(self, peer):
        with self.lock:
            self.safe.discard(peer)
            self.pending.pop(peer, None)
            self.blocked.discard(peer)
            self.next_sequence.pop(peer, None)

    def observe_video(self, peer, payload, client_sequence):
        # Bootstrap a pre-existing server MJPEG stream without resetting it.
        # The ACK anchors expected client sequence; any later upgrade is denied.
        signature = rb'--frame\r\nContent-Type: image/jpeg\r\n(?:X-Camera-Captured-Monotonic: [0-9]+\.[0-9]+\r\n)?\r\n\xff\xd8'
        if re.search(signature, payload) is None:
            return
        with self.lock:
            if peer in self.blocked or peer in self.pending:
                return
            if len(self.next_sequence) > 256:
                raise RuntimeError('too many observed connections')
            if peer not in self.next_sequence:
                self.next_sequence[peer] = client_sequence
                self.safe.add(peer)

    def safe_peers(self):
        with self.lock:
            return set(self.safe)


class AudioRouteObserver:
    def __init__(self):
        self.routes = RouteClassifier()
        self.stop = threading.Event()
        self.error = None
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_TCP)
        self.socket.settimeout(.2)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop.is_set():
            try:
                packet = self.socket.recv(65536)
                ip_len = (packet[0] & 15) * 4
                if len(packet) < ip_len + 20:
                    continue
                src = int.from_bytes(packet[ip_len:ip_len + 2], 'big')
                dst = int.from_bytes(packet[ip_len + 2:ip_len + 4], 'big')
                header = ip_len + (packet[ip_len + 12] >> 4) * 4
                payload = packet[header:]
                if src == 5000:
                    peer = socket.inet_ntoa(packet[16:20]) + ':' + str(dst)
                    self.routes.observe_video(peer, payload, client_sequence=int.from_bytes(packet[ip_len + 8:ip_len + 12], 'big'))
                    continue
                if dst != 5000:
                    continue
                peer = socket.inet_ntoa(packet[12:16]) + ':' + str(int.from_bytes(packet[ip_len:ip_len + 2], 'big'))
                flags = packet[ip_len + 13]
                if flags & 7:  # SYN, FIN or RST invalidates prior use of the same tuple.
                    self.routes.remove(peer)
                if payload:
                    self.routes.feed(peer, payload, sequence=int.from_bytes(packet[ip_len + 4:ip_len + 8], 'big'))
            except socket.timeout:
                continue
            except Exception as error:
                self.error = type(error).__name__
                return

    def safe_peers(self):
        if self.error is not None or not self.thread.is_alive():
            raise RuntimeError('audio route observation unavailable')
        return self.routes.safe_peers()

    def close(self):
        self.stop.set()
        self.thread.join(1)
        self.socket.close()


def await_exclusive(operator_ready, timeout=40):
    if not operator_ready:
        raise RuntimeError('operator confirmation required')
    observer = AudioRouteObserver()
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                check_exclusive(operator_ready, socket_state(), observer.safe_peers())
                return observer
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.25)
    except BaseException:
        observer.close()
        raise


def owned_process(pid, session):
    try:
        command = Path('/proc/%d/cmdline' % pid).read_bytes().split(b'\0')
        index = command.index(b'--session')
        return (pid > 1 and b'tools.offline_voice_board' in command and b'trial' in command
                and command[index + 1] == str(Path(session).resolve()).encode())
    except (OSError, ValueError, IndexError):
        return False


def process_start_time(pid):
    return Path('/proc/%d/stat' % pid).read_text().rpartition(')')[2].split()[19]


def stop_trial(session, signaler=os.kill):
    try:
        record = json.loads((Path(session) / 'trial-pid.json').read_text())
        pid = int(record['pid'])
        if not owned_process(pid, session) or process_start_time(pid) != record['start']:
            return False
        signaler(pid, signal.SIGTERM)
        return True
    except (OSError, ValueError, KeyError):
        return False


def stats():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open('http://127.0.0.1:5000/api/stats', timeout=2) as r:
        d = json.load(r)
    return {'fps': d['fps'], 'camera_connected': d['camera_connected'],
            'care_mode': d.get('care', {}).get('mode')}


def service():
    text = subprocess.check_output(['systemctl', 'show', 'guardian-board.service', '-p', 'MainPID',
                                    '-p', 'NRestarts', '-p', 'ActiveState'], text=True, timeout=3)
    return dict(line.split('=', 1) for line in text.splitlines())


def available_memory():
    return next(int(x.split()[1]) * 1024 for x in Path('/proc/meminfo').read_text().splitlines()
                if x.startswith('MemAvailable:'))


class TrialMonitor:
    def __init__(self, stop, errors, routes=None):
        self.stop, self.errors = stop, errors
        self.samples = []
        self.own_port = None
        self.thread = self.udp = None
        self.routes = routes

    def start(self):
        initial = stats()
        self.initial_service = service()
        if not initial['camera_connected'] or initial['care_mode'] != 'off':
            raise RuntimeError('trial requires live camera and care off')
        self.guard = ResourceGuard(float(initial['fps']))
        # Read-only listener: abort if any remote UDP intercom traffic arrives.
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_UDP)
        self.udp.setblocking(False)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop.is_set():
            try:
                for _ in range(100):
                    try:
                        packet = self.udp.recv(65536)
                    except BlockingIOError:
                        break
                    header = (packet[0] & 15) * 4
                    if len(packet) >= header + 4 and int.from_bytes(packet[header + 2:header + 4], 'big') == 8888:
                        raise RuntimeError('UDP intercom active')
                state = socket_state()
                safe = self.routes.safe_peers() if self.routes is not None else set()
                for line in state.splitlines():
                    peer = line.split()[3]
                    if peer not in safe and (self.own_port is None or peer != '127.0.0.1:' + str(self.own_port)):
                        raise RuntimeError('concurrent TCP audio connection')
                d = stats()
                d['available'] = available_memory()
                if not d['camera_connected'] or d['care_mode'] != 'off' or self.guard.update(float(d['fps']), d['available']):
                    raise RuntimeError('resource guard')
                if service() != self.initial_service:
                    raise RuntimeError('production service changed')
                self.samples.append(d)
            except Exception as error:
                self.errors.append('monitor:' + type(error).__name__)
                self.stop.set()
            self.stop.wait(1)

    def close(self):
        if self.thread is not None:
            self.thread.join(4)
        if self.udp is not None:
            self.udp.close()


def validate_session(session):
    session = Path(session).resolve()
    if session.parent != Path('/root/guardian-llm-lab').resolve() or not re.fullmatch(r'\d{8}-voice-[a-zA-Z0-9-]+', session.name):
        raise ValueError('unexpected private session root')
    return session


def snapshot(session):
    session = validate_session(session)
    session.mkdir(mode=0o700, exist_ok=False)
    (session / 'backup').mkdir(mode=0o700)
    production = Path('/root/ai_guardian')
    files = [p for p in production.iterdir() if p.is_file() and p.suffix in {'.py', '.so', '.sh'}]
    files += [Path('/etc/systemd/system/guardian-board.service')]
    manifest = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    with tarfile.open(session / 'backup/production.tar.gz', 'w:gz') as archive:
        for p in files:
            archive.add(p, arcname=str(p).lstrip('/'))
    with tarfile.open(session / 'backup/production.tar.gz') as archive:
        assert all(hashlib.sha256(archive.extractfile(str(p).lstrip('/')).read()).hexdigest() == digest
                   for p, digest in ((Path(k), v) for k, v in manifest.items()))
    databases = []
    for base, dirs, names in os.walk(production):
        dirs[:] = [x for x in dirs if not x.startswith('.') and x not in {'__pycache__', 'backups', 'backup'}]
        if len(Path(base).relative_to(production).parts) > 3:
            dirs[:] = []
            continue
        for name in names:
            if name.endswith(('.sqlite', '.sqlite3', '.db')):
                p = Path(base) / name
                with sqlite3.connect('file:%s?mode=ro' % p, uri=True) as source:
                    target = session / 'backup' / ('db-%d.sqlite' % len(databases))
                    with sqlite3.connect(target) as destination:
                        source.backup(destination)
                        assert destination.execute('pragma quick_check').fetchone()[0] == 'ok'
                databases.append(str(p))
    record = {'files': manifest, 'databases': databases, 'service': service(), 'stats': stats()}
    (session / 'backup/before.json').write_text(json.dumps(record, indent=2))
    return {'backed_up_files': len(files), 'databases': len(databases), 'service': record['service'], 'stats': record['stats']}


def verify(session):
    record = json.loads((Path(session) / 'backup/before.json').read_text())
    equal = all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == digest for p, digest in record['files'].items())
    return {'production_files_equal': equal, 'service_equal': service() == record['service'], 'stats': stats()}


def start_recorded_process(command, record, popen=subprocess.Popen):
    process = popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        record.write_text(json.dumps({'pid': process.pid,
                                     'start': Path('/proc/%d/stat' % process.pid).read_text().split()[21]}))
        return process
    except BaseException:
        process.terminate()
        try:
            process.wait(3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(3)
        raise


def model_start(session):
    root = Path(session).resolve()
    config = json.loads((root / 'config.json').read_text())
    if not (root / 'backup/before.json').exists():
        raise RuntimeError('snapshot required')
    with socket.socket() as s:
        s.bind(('127.0.0.1', 18081))
    model_root = Path('/root/guardian-llm-lab/20261124-cpu-01')
    binary = model_root / 'build/bin/llama-server'
    weight = model_root / 'models/qwen2.5-1.5b-instruct-q4_k_m.gguf'
    assert hashlib.sha256(binary.read_bytes()).hexdigest() == '94028ef29551277f495715865aa6f056202d95622dcd2802293c065713d4a853'
    assert hashlib.sha256(weight.read_bytes()).hexdigest() == '6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e'
    command = ['nice', '-n', '10', str(binary), '-m', str(weight), '--alias', config['model_id'],
               '--host', '127.0.0.1', '--port', '18081', '-c', '1024', '-t', '2', '-tb', '2',
               '-np', '1', '-ngl', '0', '--jinja', '--reasoning', 'off', '--log-disable']
    # No model logs: request logs could contain real utterances.
    return start_recorded_process(command, root / 'model-pid.json')


def trial(session, seconds, operator_ready=False, prompt_only=False):
    from tools.offline_voice_chat import run
    root = Path(session).resolve()
    config = json.loads((root / 'config.json').read_text())
    routes = await_exclusive(operator_ready)
    process = None
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        before = verify(root)
        if not before['production_files_equal'] or not before['service_equal']:
            raise RuntimeError('production snapshot drift')
        baseline = stats()
        guard = ResourceGuard(float(baseline['fps']))
        initial_service = service()
        if not baseline['camera_connected'] or baseline['care_mode'] != 'off':
            raise RuntimeError('production preflight')
        if not prompt_only:
            process = model_start(root)
            end = time.monotonic() + 60
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            while True:
                if process.poll() is not None:
                    raise RuntimeError('owned model exited')
                d = stats()
                if guard.update(float(d['fps']), available_memory()) or service() != initial_service:
                    raise RuntimeError('load resource guard')
                try:
                    with opener.open('http://127.0.0.1:18081/health', timeout=1) as r:
                        if r.status == 200:
                            break
                except (OSError, ValueError):
                    pass
                if time.monotonic() >= end:
                    raise TimeoutError('model loading deadline')
                time.sleep(1)
        return run(config, seconds, operator_ready, prompt_only, routes=routes)
    finally:
        routes.close()
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(3)
        (root / 'post-check.json').write_text(json.dumps(verify(root), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['prepare', 'check', 'trial', 'stop'])
    parser.add_argument('--session', required=True)
    parser.add_argument('--seconds', type=int, default=180)
    parser.add_argument('--operator-ready', action='store_true')
    parser.add_argument('--prompt-only', action='store_true')
    args = parser.parse_args()
    if args.operation == 'stop':
        print(json.dumps({'stop_signalled': stop_trial(args.session)}))
        return
    if args.operation == 'trial':
        (Path(args.session) / 'trial-pid.json').write_text(json.dumps({'pid': os.getpid(), 'start': process_start_time(os.getpid())}))
        result = trial(args.session, args.seconds, args.operator_ready, args.prompt_only)
        raise SystemExit(1 if result['errors'] else 0)
    print(json.dumps(snapshot(args.session) if args.operation == 'prepare' else verify(args.session)))


if __name__ == '__main__':
    main()
