import array
import unittest

from src.offline_voice_core import (Conversation, ResourceGuard, SpeechGate,
                                    pcm_frames, is_stop_command)


def pcm(value, frames=960):
    return array.array('h', [value] * frames).tobytes()


class VoiceCoreTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
