import array
import unittest

from src.offline_voice_core import (Conversation, ResourceGuard, SpeechGate,
                                    pcm_frames, is_stop_command)


def pcm(value, frames=960):
    return array.array('h', [value] * frames).tobytes()


class VoiceCoreTests(unittest.TestCase):
    def test_voice_answers_are_short_and_history_matches_spoken_text(self):
        c = Conversation(lambda messages: '测试' * 40)
        self.assertLessEqual(len(c.respond('介绍自己')), 32)
        self.assertEqual(c.history[-1]['content'], '测试' * 16)
    def test_resampled_playback_is_48k_mono_20ms_and_padded(self):
        frames = pcm_frames([0.25] * 2205, 22050)
        self.assertEqual(len(frames), 5)
        self.assertTrue(all(len(x) == 1920 for x in frames))
        self.assertAlmostEqual(array.array('h', frames[0])[0], 8192, delta=1)

    def test_empty_invalid_or_nonfinite_audio_rejected(self):
        for samples, rate in [([], 16000), ([float('nan')], 16000), ([0], 0)]:
            with self.assertRaises(ValueError):
                pcm_frames(samples, rate)

    def test_silence_does_not_trigger_and_speech_ends_on_silence(self):
        gate = SpeechGate(threshold=400, trailing_silence=.06)
        for _ in range(20):
            self.assertIsNone(gate.feed(pcm(0)))
        self.assertIsNone(gate.feed(pcm(1000)))
        self.assertIsNone(gate.feed(pcm(0)))
        self.assertIsNone(gate.feed(pcm(0)))
        self.assertEqual(len(gate.feed(pcm(0))), 4 * 1920)

    def test_speech_forced_end_at_15_seconds_and_reset(self):
        gate = SpeechGate()
        result = None
        for _ in range(750):
            result = gate.feed(pcm(1000))
        self.assertEqual(len(result), 48000 * 2 * 15)
        self.assertIsNone(gate.feed(pcm(0)))

    def test_malformed_frame_rejected(self):
        with self.assertRaises(ValueError):
            SpeechGate().feed(b'x')

    def test_failed_model_does_not_pollute_history(self):
        def fail(messages):
            raise TimeoutError()
        c = Conversation(fail)
        with self.assertRaises(TimeoutError):
            c.respond('测试')
        self.assertEqual(c.history, [])

    def test_bounded_history_and_empty_does_not_call_model(self):
        seen = []
        c = Conversation(lambda messages: seen.append(messages) or '回答', max_chars=120)
        for _ in range(20):
            c.respond('测' * 20)
        self.assertLessEqual(sum(len(x['content']) for x in c.history), 120)
        self.assertTrue(all(len(m) % 2 == 0 for m in [c.history]))
        with self.assertRaises(ValueError):
            c.respond(' ')
        self.assertEqual(len(seen), 20)

    def test_stop_is_explicit_and_normalized(self):
        self.assertTrue(is_stop_command('结束聊天。'))
        self.assertFalse(is_stop_command('不要结束聊天'))

    def test_resource_guard_continuous_drop_and_recovery(self):
        g = ResourceGuard(7.5)
        self.assertFalse(g.update(4, 3 * 1024**3))
        self.assertFalse(g.update(7, 3 * 1024**3))
        self.assertFalse(g.update(4, 3 * 1024**3))
        self.assertFalse(g.update(4, 3 * 1024**3))
        self.assertTrue(g.update(4, 3 * 1024**3))
        self.assertTrue(ResourceGuard(7).update(7, 1024**3))


class VoiceRuntimeTests(unittest.TestCase):
    def test_initial_microphone_noise_calibration_is_bounded(self):
        from tools.offline_voice_chat import AudioInbox
        q = AudioInbox()
        q.mute()
        for _ in range(100):
            q.put(pcm(1000))
        self.assertEqual(q.noise_threshold(), 2500)
        self.assertEqual(len(q.noise_levels), 50)
        silent = AudioInbox()
        silent.put(pcm(0))
        self.assertEqual(silent.noise_threshold(), 400)

    def test_existing_video_requires_exact_jpeg_multipart_and_cannot_clear_denial(self):
        from tools.offline_voice_board import RouteClassifier
        r = RouteClassifier()
        r.observe_video('p', b'not video', client_sequence=100)
        self.assertEqual(r.safe_peers(), set())

        video = b'--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8'
        r.observe_video('p', video, client_sequence=100)
        self.assertEqual(r.safe_peers(), {'p'})
        r.feed('p', b'GET /ws/intercom HTTP/1.1\r\n\r\n', sequence=100)
        r.observe_video('p', video, client_sequence=100)
        self.assertEqual(r.safe_peers(), set())

    def test_board_camera_timestamp_header_is_valid_video_metadata(self):
        from tools.offline_voice_board import RouteClassifier
        r = RouteClassifier()
        r.observe_video('p', b'--frame\r\nContent-Type: image/jpeg\r\nX-Camera-Captured-Monotonic: 4321.123456\r\n\r\n\xff\xd8', client_sequence=100)
        self.assertEqual(r.safe_peers(), {'p'})

    def test_only_observed_readonly_route_can_share_audio_server(self):
        from tools.offline_voice_board import RouteClassifier, check_exclusive
        routes = RouteClassifier()
        peer = '127.0.0.1:1234'
        state = '0 0 127.0.0.1:5000 ' + peer
        with self.assertRaises(RuntimeError):
            check_exclusive(True, state, routes.safe_peers())
        routes.feed(peer, b'GET /video_feed HTTP/1.1\r\nHost: localhost\r\n\r\n')
        self.assertTrue(check_exclusive(True, state, routes.safe_peers()))
        routes.feed(peer, b'GET /ws/intercom HTTP/1.1\r\n')
        with self.assertRaises(RuntimeError):
            check_exclusive(True, state, routes.safe_peers())

    def test_fragmented_get_and_reused_peer_are_not_blindly_trusted(self):
        from tools.offline_voice_board import RouteClassifier
        routes = RouteClassifier()
        routes.feed('p', b'GE')
        self.assertEqual(routes.safe_peers(), set())
        routes.feed('p', b'T /api/stats HTTP/1.1\r\n\r\n')
        self.assertEqual(routes.safe_peers(), {'p'})
        routes.remove('p')
        self.assertEqual(routes.safe_peers(), set())

    def test_pipeline_or_replayed_old_get_cannot_restore_unsafe_peer(self):
        from tools.offline_voice_board import RouteClassifier
        good = b'GET / HTTP/1.1\r\n\r\n'
        bad = b'GET /ws/intercom HTTP/1.1\r\n\r\n'
        r = RouteClassifier()
        r.feed('p', good + bad)
        self.assertEqual(r.safe_peers(), set())
        r.remove('p')
        r.feed('p', good)
        r.feed('p', bad)
        r.feed('p', good)
        self.assertEqual(r.safe_peers(), set())

    def test_tcp_gap_is_untrusted_and_duplicate_is_ignored(self):
        from tools.offline_voice_board import RouteClassifier
        good = b'GET / HTTP/1.1\r\n\r\n'
        r = RouteClassifier()
        r.feed('p', good, sequence=100)
        r.feed('p', good, sequence=100)
        self.assertEqual(r.safe_peers(), {'p'})
        r.feed('p', good, sequence=1000)
        self.assertEqual(r.safe_peers(), set())

    def test_stop_checks_process_start_time_to_prevent_pid_reuse(self):
        from tools.offline_voice_board import stop_trial
        from unittest.mock import Mock, patch
        from pathlib import Path
        signaler = Mock()
        record = '{"pid": 123, "start": "100"}'
        with patch.object(Path, 'read_text', return_value=record), \
                patch('tools.offline_voice_board.owned_process', return_value=True), \
                patch('tools.offline_voice_board.process_start_time', return_value='101'):
            self.assertFalse(stop_trial('/session', signaler))
        signaler.assert_not_called()

    def test_stop_only_signals_matching_trial(self):
        from tools.offline_voice_board import stop_trial
        from unittest.mock import Mock, patch
        from pathlib import Path
        import signal
        signaler = Mock()
        with patch.object(Path, 'read_text', return_value='{"pid": 123, "start": "100"}'), \
                patch('tools.offline_voice_board.owned_process', return_value=True), \
                patch('tools.offline_voice_board.process_start_time', return_value='100'):
            self.assertTrue(stop_trial('/session', signaler))
        signaler.assert_called_once_with(123, signal.SIGTERM)

    def test_asr_timeout_rebuilds_worker_and_requests_repeat(self):
        from tools.offline_voice_chat import recognize_or_recover
        class Worker:
            closed = False
            def call(self, *args, **kwargs):
                raise TimeoutError('deadline')
            def close(self):
                self.closed = True
        old, replacement = Worker(), object()
        worker, text = recognize_or_recover(old, b'00', lambda: replacement)
        self.assertIs(worker, replacement)
        self.assertIsNone(text)
        self.assertTrue(old.closed)

    def test_asr_stop_does_not_restart(self):
        from tools.offline_voice_chat import recognize_or_recover
        from unittest.mock import Mock
        worker, restart = Mock(), Mock()
        worker.call.side_effect = InterruptedError()
        with self.assertRaises(InterruptedError):
            recognize_or_recover(worker, b'00', restart)
        restart.assert_not_called()

    def test_model_record_failure_terminates_started_process(self):
        from tools.offline_voice_board import start_recorded_process
        from unittest.mock import Mock, patch
        from pathlib import Path
        process = Mock(pid=123)
        with patch.object(Path, 'read_text', return_value=' '.join(['x'] * 22)), \
                patch.object(Path, 'write_text', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                start_recorded_process(['model'], Path('record'), lambda *a, **k: process)
        process.terminate.assert_called_once()
        process.wait.assert_called()

    def test_asr_uses_same_input_rate_for_speech_and_tail(self):
        from tools.offline_voice_chat import recognize_samples
        class Stream:
            def __init__(self):
                self.rates = []
            def accept_waveform(self, rate, samples):
                if self.rates and self.rates[-1] != rate:
                    raise ValueError('resampler input rate changed')
                self.rates.append(rate)
            def input_finished(self):
                pass
        class Recognizer:
            def create_stream(self):
                self.stream = Stream()
                return self.stream
            def is_ready(self, stream):
                return False
            def get_result(self, stream):
                return '测试'
        r = Recognizer()
        self.assertEqual(recognize_samples(r, [0], [0]), '测试')
        self.assertEqual(r.stream.rates, [48000, 48000])

    def test_private_session_date_can_follow_current_day(self):
        from tools.offline_voice_board import validate_session
        self.assertEqual(validate_session('/root/guardian-llm-lab/20261203-voice-01').name, '20261203-voice-01')
        for p in ['/tmp/20261203-voice-01', '/root/guardian-llm-lab/20261203-other-01']:
            with self.assertRaises(ValueError):
                validate_session(p)

    def test_urls_are_loopback_and_correct_scheme(self):
        from tools.offline_voice_chat import validate_url
        self.assertEqual(validate_url('http://127.0.0.1:18081', 'http'), 'http://127.0.0.1:18081')
        for url in ['https://example.com', 'http://127.0.0.1@evil.test', 'http://0.0.0.0:1']:
            with self.assertRaises(ValueError):
                validate_url(url, 'http')

    def test_muting_drops_old_and_current_audio(self):
        from tools.offline_voice_chat import AudioInbox
        q = AudioInbox()
        q.put(pcm(1000))
        q.mute()
        q.put(pcm(1000))
        self.assertIsNone(q.get(.001))
        q.listen()
        q.put(pcm(1000))
        self.assertEqual(q.get(.001), pcm(1000))

    def test_inbox_is_bounded_and_bad_frames_fail(self):
        from tools.offline_voice_chat import AudioInbox
        q = AudioInbox(max_frames=2)
        for _ in range(4):
            q.put(pcm(1000))
        self.assertEqual(q.size(), 2)
        with self.assertRaises(ValueError):
            q.put(b'x')

    def test_operator_or_socket_check_unknown_refuses_start(self):
        from tools.offline_voice_board import check_exclusive
        with self.assertRaises(RuntimeError):
            check_exclusive(False, '')
        with self.assertRaises(RuntimeError):
            check_exclusive(True, None)
        self.assertTrue(check_exclusive(True, ''))

    def test_existing_tcp_session_refuses_start(self):
        from tools.offline_voice_board import check_exclusive
        with self.assertRaises(RuntimeError):
            check_exclusive(True, '0 0 127.0.0.1:5000 127.0.0.1:1234')

    def test_worker_deadline_terminates_owned_worker(self):
        from tools.offline_voice_chat import BoundedWorker
        with BoundedWorker('test_sleep', {}) as worker:
            with self.assertRaises(TimeoutError):
                worker.call('sleep', None, timeout=.05)
            self.assertFalse(worker.process.is_alive())

    def test_worker_normal_response(self):
        from tools.offline_voice_chat import BoundedWorker
        with BoundedWorker('test_echo', {}) as worker:
            self.assertEqual(worker.call('echo', 3, timeout=5), 3)

    def test_wrong_pid_ownership_does_not_signal(self):
        from tools.offline_voice_board import owned_process
        self.assertFalse(owned_process(1, '/missing-session'))


if __name__ == '__main__':
    unittest.main()
