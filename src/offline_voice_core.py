"""Hardware-free primitives for the explicitly started offline voice trial."""
import array
import math
import sys


def pcm_frames(samples, rate):
    """Convert finite normalized mono samples to padded 48 kHz S16LE frames."""
    if not 8000 <= rate <= 192000 or len(samples) == 0:
        raise ValueError('invalid audio')
    if len(samples) / rate > 30:
        raise ValueError('audio too long')
    values = [float(x) for x in samples]
    if not all(math.isfinite(x) for x in values):
        raise ValueError('nonfinite samples')
    count = round(len(values) * 48000 / rate)
    result = array.array('h')
    for i in range(count):
        pos = i * rate / 48000
        left = min(int(pos), len(values) - 1)
        right = min(left + 1, len(values) - 1)
        value = values[left] + (values[right] - values[left]) * (pos - left)
        result.append(round(max(-1, min(1, value)) * 32767))
    if sys.byteorder != 'little':
        result.byteswap()
    data = result.tobytes()
    return [data[i:i + 1920].ljust(1920, b'\0') for i in range(0, len(data), 1920)]


class SpeechGate:
    def __init__(self, threshold=400, trailing_silence=.9, max_seconds=15):
        self.threshold = threshold
        self.trailing = round(trailing_silence * 48000)
        self.limit = round(max_seconds * 48000)
        self.reset()

    def reset(self):
        self.parts = []
        self.length = self.quiet = 0

    def feed(self, pcm):
        if not pcm or len(pcm) % 2 or len(pcm) > 19200:
            raise ValueError('invalid PCM frame')
        samples = array.array('h', pcm)
        if sys.byteorder != 'little':
            samples.byteswap()
        rms = math.sqrt(sum(x * x for x in samples) / len(samples))
        voice = rms >= self.threshold
        if not self.parts and not voice:
            return None
        self.parts.append(pcm)
        self.length += len(samples)
        self.quiet = 0 if voice else self.quiet + len(samples)
        if self.quiet >= self.trailing or self.length >= self.limit:
            result = b''.join(self.parts)[:self.limit * 2]
            self.reset()
            return result
        return None


def is_stop_command(text):
    return text.strip().strip('，。！？,.!? ') in {'结束聊天', '停止聊天', '退出聊天'}


class Conversation:
    def __init__(self, model, max_chars=640):
        self.model = model
        self.max_chars = max_chars
        self.history = []
        self.system = {'role': 'system', 'content':
                       '你是友善的中文聊天助手。每次只答一句，不超过20个汉字，不用列表。'
                       '不知道就坦诚说明，不编造实时信息。你不能控制设备或执行报警。'}

    def respond(self, text):
        text = text.strip()
        if not text or len(text) > 256:
            raise ValueError('invalid utterance')
        history = list(self.history)
        while history and sum(len(x['content']) for x in history) + len(text) > self.max_chars:
            del history[:2]
        user = {'role': 'user', 'content': text}
        answer = self.model([dict(self.system)] + history + [user])
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError('empty model response')
        answer = answer.strip()[:32]
        history += [user, {'role': 'assistant', 'content': answer}]
        while history and sum(len(x['content']) for x in history) > self.max_chars:
            del history[:2]
        self.history = history
        return answer


class ResourceGuard:
    def __init__(self, baseline):
        if not math.isfinite(baseline) or baseline <= 0:
            raise ValueError('invalid FPS baseline')
        self.baseline = baseline
        self.low = 0

    def update(self, fps, available):
        if not math.isfinite(fps) or available < 0:
            return True
        self.low = self.low + 1 if fps < self.baseline * .7 else 0
        return self.low >= 3 or available < 2 * 1024**3
