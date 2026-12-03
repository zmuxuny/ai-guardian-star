"""Explicit, bounded, local-only voice trial. No transcript or recording files."""
import argparse
import array
import ipaddress
import json
import math
import multiprocessing
import os
from pathlib import Path
import queue
import signal
import threading
import time
from urllib.parse import urlsplit
import urllib.request

from src.offline_voice_core import Conversation, SpeechGate, pcm_frames, is_stop_command


def validate_url(url, scheme):
    parsed = urlsplit(url)
    try:
        valid = ipaddress.ip_address(parsed.hostname).is_loopback
    except (ValueError, TypeError):
        valid = False
    if parsed.scheme != scheme or not valid or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('only numeric loopback URLs allowed')
    return url


class AudioInbox:
    def __init__(self, max_frames=100):
        self.queue = queue.Queue(maxsize=max_frames)
        self.lock = threading.Lock()
        self.muted = False
        self.noise_levels = []

    def put(self, data):
        if not isinstance(data, bytes) or not data or len(data) % 2 or len(data) > 19200:
            raise ValueError('invalid incoming PCM')
        with self.lock:
            if len(self.noise_levels) < 50:
                samples = array.array('h', data)
                self.noise_levels.append(math.sqrt(sum(x * x for x in samples) / len(samples)))
            if self.muted:
                return
            if self.queue.full():
                self.queue.get_nowait()
            self.queue.put_nowait(data)

    def mute(self):
        with self.lock:
            self.muted = True
            while not self.queue.empty():
                self.queue.get_nowait()

    def listen(self):
        with self.lock:
            while not self.queue.empty():
                self.queue.get_nowait()
            self.muted = False

    def get(self, timeout=.2):
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def size(self):
        return self.queue.qsize()

    def noise_threshold(self, base=400):
        with self.lock:
            if not self.noise_levels:
                return base
            levels = sorted(self.noise_levels)
            return round(max(base, min(4000, levels[len(levels) // 4] * 2.5)))


def recognize_samples(recognizer, samples, tail):
    stream = recognizer.create_stream()
    stream.accept_waveform(48000, samples)
    stream.accept_waveform(48000, tail)
    stream.input_finished()
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    return recognizer.get_result(stream)


def recognize_or_recover(worker, audio, restart):
    try:
        return worker, worker.call('recognize', audio, timeout=20)
    except InterruptedError:
        raise
    except (RuntimeError, TimeoutError, EOFError, OSError):
        worker.close()
        return restart(), None


def _worker(connection, kind, config):
    try:
        if kind == 'speech':
            if hasattr(os, 'nice'):
                os.nice(10)
            import numpy as np
            import sherpa_onnx as sherpa
            asr, tts = Path(config['asr']), Path(config['tts'])
            recognizer = sherpa.OnlineRecognizer.from_transducer(
                tokens=str(asr / 'tokens.txt'),
                encoder=str(asr / 'encoder-epoch-99-avg-1.int8.onnx'),
                decoder=str(asr / 'decoder-epoch-99-avg-1.onnx'),
                joiner=str(asr / 'joiner-epoch-99-avg-1.int8.onnx'),
                num_threads=1, sample_rate=16000, feature_dim=80,
                decoding_method='greedy_search', provider='cpu')
            synth = sherpa.OfflineTts(sherpa.OfflineTtsConfig(
                model=sherpa.OfflineTtsModelConfig(
                    vits=sherpa.OfflineTtsVitsModelConfig(
                        model=str(tts / 'vits-aishell3.int8.onnx'),
                        lexicon=str(tts / 'lexicon.txt'), tokens=str(tts / 'tokens.txt')),
                    num_threads=2, provider='cpu'),
                rule_fsts=','.join(str(tts / x) for x in ['date.fst', 'number.fst', 'phone.fst']),
                max_num_sentences=1))
        while True:
            operation, value = connection.recv()
            try:
                if kind == 'test_sleep':
                    time.sleep(30)
                    result = None
                elif kind == 'test_echo':
                    result = value
                elif kind == 'model':
                    url = validate_url(config['model_url'], 'http').rstrip('/') + '/v1/chat/completions'
                    body = json.dumps({'model': config['model_id'], 'messages': value,
                                       'max_tokens': 48, 'temperature': .6, 'stream': False,
                                       'chat_template_kwargs': {'enable_thinking': False}}).encode()
                    request = urllib.request.Request(url, body, {'Content-Type': 'application/json'})
                    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=28) as response:
                        result = json.loads(response.read(65536))['choices'][0]['message']['content']
                elif operation == 'load':
                    result = True
                elif operation == 'recognize':
                    samples = np.frombuffer(value, dtype='<i2').astype(np.float32) / 32768
                    result = recognize_samples(recognizer, samples, np.zeros(48000, dtype=np.float32))
                elif operation == 'synthesize':
                    audio = synth.generate(value, sid=0, speed=1.0)
                    result = pcm_frames(audio.samples, audio.sample_rate)
                else:
                    raise ValueError('unknown worker operation')
                connection.send((True, result))
            except Exception as error:
                # Send exception type only: third-party messages may include input text.
                connection.send((False, type(error).__name__))
    except (EOFError, BrokenPipeError):
        pass
    except Exception as error:
        try:
            connection.send((False, type(error).__name__))
        except (EOFError, BrokenPipeError):
            pass
    finally:
        connection.close()


class BoundedWorker:
    def __init__(self, kind, config, stop=None):
        context = multiprocessing.get_context('spawn')
        self.connection, child = context.Pipe()
        self.process = context.Process(target=_worker, args=(child, kind, config), daemon=True)
        self.process.start()
        child.close()
        self.stop = stop

    def call(self, operation, value, timeout):
        self.connection.send((operation, value))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.stop is not None and self.stop.is_set():
                self.close()
                raise InterruptedError('trial stopped')
            if self.connection.poll(min(.1, max(0, end - time.monotonic()))):
                ok, result = self.connection.recv()
                if not ok:
                    raise RuntimeError(result)
                return result
            if not self.process.is_alive():
                raise RuntimeError('worker exited')
        self.close()
        raise TimeoutError('worker deadline')

    def close(self):
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(2)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(2)
        else:
            self.process.join(0)
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def run(config, seconds=180, operator_ready=False, prompt_only=False, routes=None):
    import websocket
    from tools.offline_voice_board import TrialMonitor, check_exclusive, socket_state, await_exclusive
    validate_url(config['audio_url'], 'ws')
    validate_url(config['model_url'], 'http')
    if not 1 <= seconds <= 600:
        raise ValueError('trial must last 1..600 seconds')
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    timer = threading.Timer(seconds, stop.set)
    timer.daemon = True
    timer.start()
    inbox = AudioInbox()
    errors, rows = [], []
    ws = receiver = None
    owned_routes = routes is None
    if owned_routes:
        routes = await_exclusive(operator_ready)
    monitor = TrialMonitor(stop, errors, routes)
    started = time.monotonic()
    workers = []
    def event(stage, **values):
        row = {'stage': stage, 'elapsed': round(time.monotonic() - started, 3), **values}
        rows.append(row)
        print(json.dumps(row), flush=True)
    def speak(speech, text):
        inbox.mute()
        t = time.monotonic()
        frames = speech.call('synthesize', text, timeout=30)
        event('synthesized', seconds=round(time.monotonic() - t, 3), frames=len(frames))
        for frame in frames:
            if stop.is_set():
                raise InterruptedError()
            ws.send_binary(frame)
            stop.wait(.02)
        stop.wait(.7)
        inbox.listen()
    try:
        check_exclusive(operator_ready, socket_state(), routes.safe_peers())
        inbox.mute()
        ws = websocket.create_connection(config['audio_url'], timeout=2, http_proxy_host=None)
        ws.settimeout(.5)
        monitor.own_port = ws.sock.getsockname()[1]
        monitor.start()
        def receive():
            while not stop.is_set():
                try:
                    data = ws.recv()
                    if not data:
                        raise ConnectionError()
                    inbox.put(data)
                except websocket.WebSocketTimeoutException:
                    continue
                except Exception as error:
                    if not stop.is_set():
                        errors.append(type(error).__name__)
                    stop.set()
                    return
        receiver = threading.Thread(target=receive, daemon=True)
        receiver.start()
        speech = BoundedWorker('speech', config, stop)
        workers.append(speech)
        model = BoundedWorker('model', config, stop)
        workers.append(model)
        speech.call('load', None, timeout=60)
        def restart_speech():
            replacement = BoundedWorker('speech', config, stop)
            workers.append(replacement)
            replacement.call('load', None, timeout=60)
            return replacement
        event('speech_ready')
        threshold = inbox.noise_threshold(config.get('threshold', 400))
        event('microphone_ready', threshold=threshold, calibration_frames=len(inbox.noise_levels))
        speak(speech, '语音聊天已准备好，请说一句话。')
        event('listening')
        if prompt_only:
            return {'rows': rows, 'errors': errors, 'prompt_only': True}
        gate = SpeechGate(threshold=threshold)
        conversation = Conversation(lambda messages: model.call('respond', messages, timeout=30))
        while not stop.is_set():
            frame = inbox.get()
            if frame is None:
                continue
            audio = gate.feed(frame)
            if audio is None:
                continue
            inbox.mute()
            t = time.monotonic()
            speech, text = recognize_or_recover(speech, audio, restart_speech)
            event('recognized', seconds=round(time.monotonic() - t, 3), chars=len(text or ''))
            if text is None:
                event('recognition_fallback')
            if text is not None and is_stop_command(text):
                speak(speech, '好的，聊天结束。')
                event('voice_stop')
                break
            if not text or not text.strip():
                speak(speech, '没有听清，请再说一遍。')
            else:
                t = time.monotonic()
                try:
                    answer = conversation.respond(text)
                except InterruptedError:
                    raise
                except (RuntimeError, TimeoutError, ValueError, EOFError, OSError):
                    if not model.process.is_alive():
                        model.close()
                        model = BoundedWorker('model', config, stop)
                        workers.append(model)
                    answer = '抱歉，我刚才没有想好，请再问一次。'
                    event('model_fallback')
                event('answered', seconds=round(time.monotonic() - t, 3), chars=len(answer))
                speak(speech, answer)
            gate.reset()
            event('listening')
        return {'rows': rows, 'errors': errors}
    except InterruptedError:
        event('stopped')
        return {'rows': rows, 'errors': errors}
    except Exception as error:
        errors.append('trial:' + type(error).__name__)
        raise
    finally:
        stop.set()
        timer.cancel()
        if ws is not None:
            ws.close()
        if receiver is not None:
            receiver.join(2)
        for worker in workers:
            worker.close()
        monitor.close()
        if owned_routes:
            routes.close()
        # Only anonymous event/length/timing metadata is persisted.
        Path(config['summary']).write_text(json.dumps({'rows': rows, 'errors': errors,
                                                      'monitor': monitor.samples}, indent=2), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--seconds', type=int, default=180)
    parser.add_argument('--operator-ready', action='store_true')
    parser.add_argument('--prompt-only', action='store_true')
    args = parser.parse_args()
    result = run(json.loads(Path(args.config).read_text()), args.seconds, args.operator_ready, args.prompt_only)
    if result['errors']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
