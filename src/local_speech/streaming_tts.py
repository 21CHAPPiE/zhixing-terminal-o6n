"""Sentence-level Melo synthesis and continuous, cancellable board playback.

Exactly two persistent controller threads: a producer owns the local model;
the consumer owns one ALSA stream per reply. This is sentence pipelining, not
an assertion that Melo itself emits audio tokens incrementally.
"""
from collections import OrderedDict
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from queue import Queue, Empty, Full
import re
import select
import subprocess
import threading
import time
import uuid
import warnings
import wave

with warnings.catch_warnings():
    warnings.simplefilter('ignore', DeprecationWarning)
    import audioop

ROOT = Path(__file__).resolve().parents[2]
RATE, CHANNELS, WIDTH = 48000, 2, 2
BYTES_PER_SECOND = RATE * CHANNELS * WIDTH
COMMON_PHRASES = ('好的', '请确认是否执行', '已撤销', '已取消')
TERMINAL = {'completed', 'cancelled', 'error'}


def speech_summary(reply, speech=None):
    if isinstance(speech, str) and speech.strip():
        return speech.strip()[:50]
    if not isinstance(reply, str):
        return ''
    return re.split(r'(?<=[。！？!?；;\n])', reply.strip(), maxsplit=1)[0][:50]


def split_sentences(text, first_limit=12, limit=20):
    """Keep numeral/decimal tokens intact; prefer existing punctuation."""
    tokens = re.findall(r'\d+(?:\.\d+)?|[^\d]', text.strip())
    boundary = 0
    for token in tokens:
        boundary += len(token)
        if token in '。！？!?；;，,\n':
            break
    # A nearby natural boundary wins over cutting a place/name mid-word.
    first_budget = boundary if boundary <= limit else first_limit
    pieces, current = [], ''
    for token in tokens:
        punctuation = token in '。！？!?；;，,\n'
        if punctuation and not current:
            if pieces:
                pieces[-1] += token
            continue
        budget = first_budget if not pieces else limit
        if current and len(current) + len(token) > budget:
            pieces.append(current.strip())
            current = ''
        current += token
        if punctuation:
            if current.strip():
                pieces.append(current.strip())
            current = ''
    if current.strip():
        pieces.append(current.strip())
    return pieces


def prepare_pcm(path):
    with wave.open(str(path), 'rb') as source:
        rate, channels, width = source.getframerate(), source.getnchannels(), source.getsampwidth()
        pcm = source.readframes(source.getnframes())
    if width != 2 or channels not in (1, 2):
        raise ValueError('expected_mono_or_stereo_pcm16')
    if channels == 2:
        pcm = audioop.tomono(pcm, 2, .5, .5)
    peak = audioop.max(pcm, 2)
    if not peak:
        raise ValueError('silent_tts')
    pcm = audioop.mul(pcm, 2, .8 * 32767 / peak)
    if rate != RATE:
        pcm, _ = audioop.ratecv(pcm, 2, 1, rate, RATE, None)
    # Remove model-generated dead air, retaining 20 ms around speech edges.
    window = RATE // 100 * 2
    start, end = 0, len(pcm)
    while start + window < end and audioop.rms(pcm[start:start + window], 2) < 48:
        start += window
    while end - window > start and audioop.rms(pcm[end - window:end], 2) < 48:
        end -= window
    pcm = pcm[max(0, start - 2 * window):min(len(pcm), end + 2 * window)]
    return audioop.tostereo(pcm, 2, 1, 1)


class MeloSynthesizer:
    """One existing JSON-lines Melo worker, owned only by the producer."""
    def __init__(self, directory, root=ROOT, timeout=20):
        self.root, self.directory, self.timeout = Path(root), Path(directory), timeout
        self.directory.mkdir(parents=True, exist_ok=True)
        self.process, self.log, self.sequence = None, None, 0
        self.lock, self.closed = threading.RLock(), False

    def __call__(self, text):
        with self.lock:
            if self.closed:
                raise InterruptedError('melo_closed')
            process = self._start_worker()
        return self._synthesize(process, text)

    def _start_worker(self):
        if self.process is None or self.process.poll() is not None:
            self._stop_worker()
            env = {**os.environ, 'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1',
                   'PYTHONDONTWRITEBYTECODE': '1', 'HF_HOME': str(self.root / '.cache/huggingface')}
            lib = self.root / '.tools/runtime-libs/usr/lib/aarch64-linux-gnu'
            env['LD_LIBRARY_PATH'] = str(lib) + (':' + env['LD_LIBRARY_PATH'] if env.get('LD_LIBRARY_PATH') else '')
            self.log = (self.directory / 'melo-worker.log').open('ab')
            self.process = subprocess.Popen(
                [str(self.root / '.tools/speech/venv/bin/python'), '-u', str(self.root / 'src/local_speech/worker.py')],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
                text=True, bufsize=1, env=env, start_new_session=True)
        return self.process

    def _synthesize(self, process, text):
        started = time.monotonic()
        for attempt in range(2):
            self.sequence += 1
            path = self.directory / f'{self.sequence:05d}-melo.wav'
            job = {'operation': 'tts', 'backend': 'melo', 'text': text, 'output': str(path),
                   'model': str(self.root / '.tools/speech/models/vits-melo-tts-zh_en')}
            process.stdin.write(json.dumps(job, ensure_ascii=False) + '\n')
            process.stdin.flush()
            if not select.select([process.stdout], [], [], self.timeout)[0]:
                with self.lock:
                    self._stop_worker()
                raise TimeoutError('melo_sentence_timeout')
            line = process.stdout.readline()
            if not line:
                raise RuntimeError('melo_worker_exited')
            response = json.loads(line)
            if response.get('ok') is True:
                break
            if attempt == 0 and 'empty_or_silent_tts' in str(response.get('error', '')):
                continue  # One bounded retry; never play a silent model output.
            raise RuntimeError('melo_synthesis_failed')
        pcm = prepare_pcm(path)
        return pcm, {**response['result'], 'attempts': attempt + 1,
                     'request_seconds': time.monotonic() - started}

    def close(self):
        with self.lock:
            self.closed = True
            self._stop_worker()

    def _stop_worker(self):
        process, self.process = self.process, None
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(2)
            for pipe in (process.stdin, process.stdout):
                if pipe:
                    pipe.close()
        if self.log:
            self.log.close()
            self.log = None


class AplaySink:
    """Continuous PCM pipe, with small ALSA buffering and immediate abort."""
    def __init__(self, device, log_path):
        self.device, self.log_path = device, Path(log_path)
        self.process, self.log = None, None
        self.aborted = threading.Event()
        self.lock = threading.Lock()

    def write(self, pcm):
        with self.lock:
            if self.aborted.is_set():
                raise InterruptedError('playback_cancelled')
            if self.process is None:
                self.log = self.log_path.open('xb')
                self.process = subprocess.Popen(
                    ['aplay', '-q', '-D', self.device, '-t', 'raw', '-f', 'S16_LE',
                     '-r', str(RATE), '-c', '2', '-B', '40000', '-F', '10000'],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.log,
                    bufsize=0, start_new_session=True)
            process = self.process
        view = memoryview(pcm)
        while view:
            if self.aborted.is_set():
                raise InterruptedError('playback_cancelled')
            written = process.stdin.write(view)
            if not written:
                raise BrokenPipeError('aplay_stopped')
            view = view[written:]

    def finish(self):
        process = self.process
        if process:
            process.stdin.close()
            if process.wait(5):
                raise RuntimeError('aplay_failed')
        self._close_log()

    def abort(self):
        self.aborted.set()
        with self.lock:
            process = self.process
        if process is not None and process.poll() is None:
            # Kill only our own stream; queued kernel/pipe audio is discarded.
            process.kill()
            process.wait(2)
        self._close_log()

    def _close_log(self):
        with self.lock:
            log, self.log = self.log, None
        if log:
            log.close()


@dataclass
class SpeechJob:
    request_id: str
    owner: str
    sequence: int
    generation: int
    text: str
    submitted: float = field(default_factory=time.monotonic)
    state: str = 'queued'
    first_pcm_written: float | None = None
    finished: float | None = None
    error: str = ''
    chunks: list = field(default_factory=list)
    done: threading.Event = field(default_factory=threading.Event)

    def snapshot(self):
        return {'request_id': self.request_id, 'state': self.state, 'error': self.error,
                'first_pcm_seconds': None if self.first_pcm_written is None else self.first_pcm_written - self.submitted,
                'total_seconds': None if self.finished is None else self.finished - self.submitted,
                'chunks': list(self.chunks)}


class SentencePlayer:
    def __init__(self, synthesize, sink_factory, common_phrases=COMMON_PHRASES, queue_size=2, on_event=None):
        self.synthesize, self.sink_factory = synthesize, sink_factory
        self.common_phrases, self.cache = tuple(common_phrases), {}
        self.on_event = on_event
        self.queue = Queue(maxsize=max(2, queue_size))
        self.condition = threading.Condition(threading.RLock())
        self.jobs, self.owner_sequences = OrderedDict(), OrderedDict()
        self.current, self.pending, self.active_sink = None, None, None
        self.generation, self.closed = 0, False
        self.ready, self.warmup_error = threading.Event(), ''
        self.producer = threading.Thread(target=self._produce, name='melo-producer', daemon=True)
        self.consumer = threading.Thread(target=self._consume, name='alsa-consumer', daemon=True)
        self.producer.start()
        self.consumer.start()

    @staticmethod
    def _cache_key(text):
        return text.strip().rstrip('。！？!?；;，,')

    def _fresh(self, job):
        return not self.closed and self.current is job and job.state not in TERMINAL

    def _invalidate(self):
        self.generation += 1
        if self.current and self.current.state not in TERMINAL:
            self._finish(self.current, 'cancelled')
        self.pending = None
        while True:
            try:
                self.queue.get_nowait()
            except Empty:
                break
        sink, self.active_sink = self.active_sink, None
        if sink:
            sink[1].abort()

    def submit(self, text, owner='console', sequence=None):
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise ValueError('text_must_be_1_to_500_characters')
        with self.condition:
            if self.closed:
                raise RuntimeError('player_closed')
            latest = self.owner_sequences.get(owner, 0)
            sequence = latest + 1 if sequence is None else sequence
            if not isinstance(sequence, int) or sequence <= latest:
                raise ValueError('stale_speech_generation')
            self.owner_sequences[owner] = sequence
            self.owner_sequences.move_to_end(owner)
            while len(self.owner_sequences) > 64:
                self.owner_sequences.popitem(last=False)
            self._invalidate()
            job = SpeechJob(uuid.uuid4().hex, owner, sequence, self.generation, text.strip())
            self.current = self.pending = job
            self.jobs[job.request_id] = job
            while len(self.jobs) > 32:
                self.jobs.popitem(last=False)
            cached = self.cache.get(self._cache_key(job.text))
            if cached is not None:
                # Cached acknowledgements bypass a still-finishing old inference.
                self.pending = None
                job.chunks.append({'index': 0, 'text': job.text, 'cached': True,
                                   'synthesis_seconds': 0., 'audio_seconds': len(cached) / BYTES_PER_SECOND})
                self.queue.put_nowait((job, cached))
                self.queue.put_nowait((job, None))
            self.condition.notify_all()
            return job

    def cancel(self, owner=None, sequence=None):
        with self.condition:
            if owner is not None:
                latest = self.owner_sequences.get(owner, 0)
                if not isinstance(sequence, int) or sequence <= latest:
                    return False
                self.owner_sequences[owner] = sequence
                self.owner_sequences.move_to_end(owner)
                while len(self.owner_sequences) > 64:
                    self.owner_sequences.popitem(last=False)
                if self.current is not None and self.current.owner != owner:
                    return False
            self._invalidate()
            self.condition.notify_all()
            return True

    def status(self, request_id):
        with self.condition:
            job = self.jobs.get(request_id)
            return job.snapshot() if job else None

    def _finish(self, job, state, error=''):
        if job.state in TERMINAL:
            return
        job.state, job.error, job.finished = state, error, time.monotonic()
        job.done.set()
        self._event(job, state)

    def _event(self, job, event):
        if self.on_event:
            try:
                self.on_event(job, event)
            except Exception:
                pass

    def _put(self, job, pcm):
        while True:
            with self.condition:
                if not self._fresh(job):
                    return
                try:
                    self.queue.put_nowait((job, pcm))
                    return
                except Full:
                    pass
            time.sleep(.01)

    def _fail(self, job, error):
        sink = None
        with self.condition:
            if self._fresh(job):
                if self.active_sink and self.active_sink[0] == job.generation:
                    sink, self.active_sink = self.active_sink[1], None
                self._finish(job, 'error', type(error).__name__)
        if sink:
            sink.abort()

    def _produce(self):
        try:
            for phrase in self.common_phrases:
                if self.closed:
                    return
                self.cache[self._cache_key(phrase)] = self.synthesize(phrase)[0]
        except Exception as error:
            self.warmup_error = type(error).__name__
        finally:
            self.ready.set()
        while not self.closed:
            with self.condition:
                self.condition.wait_for(lambda: self.pending is not None or self.closed)
                if self.closed:
                    break
                job, self.pending = self.pending, None
            try:
                for index, text in enumerate(split_sentences(job.text)):
                    if not self._fresh(job):
                        break
                    key = self._cache_key(text)
                    cached = key in self.cache
                    started = time.monotonic()
                    pcm = self.cache[key] if cached else self.synthesize(text)[0]
                    if not self._fresh(job):
                        break
                    with self.condition:
                        job.chunks.append({'index': index, 'text': text, 'cached': cached,
                                           'synthesis_seconds': time.monotonic() - started,
                                           'audio_seconds': len(pcm) / BYTES_PER_SECOND})
                    self._event(job, 'synthesized')
                    self._put(job, pcm)
                if self._fresh(job):
                    self._put(job, None)
            except Exception as error:
                self._fail(job, error)

    def _consume(self):
        current, sink = None, None
        while not self.closed:
            try:
                job, pcm = self.queue.get(timeout=.05)
            except Empty:
                continue
            if not self._fresh(job):
                continue
            try:
                if current is not job:
                    if sink:
                        sink.abort()
                    sink, current = self.sink_factory(job), job
                    with self.condition:
                        if not self._fresh(job):
                            sink.abort()
                            continue
                        self.active_sink = (job.generation, sink)
                if pcm is None:
                    sink.finish()
                    with self.condition:
                        if self._fresh(job):
                            self._finish(job, 'completed')
                        if self.active_sink and self.active_sink[0] == job.generation:
                            self.active_sink = None
                    sink, current = None, None
                    continue
                # 20 ms writes let cancellation interrupt a blocked pipe quickly.
                for offset in range(0, len(pcm), BYTES_PER_SECOND // 50):
                    if not self._fresh(job):
                        break
                    sink.write(pcm[offset:offset + BYTES_PER_SECOND // 50])
                    with self.condition:
                        if self._fresh(job):
                            job.state = 'playing'
                            if job.first_pcm_written is None:
                                job.first_pcm_written = time.monotonic()
                                self._event(job, 'first_pcm')
            except Exception as error:
                if sink:
                    sink.abort()
                self._fail(job, error)
                sink, current = None, None

    def close(self):
        with self.condition:
            self._invalidate()
            self.closed = True
            self.condition.notify_all()
        close = getattr(self.synthesize, 'close', None)
        if close:
            close()
        self.producer.join(3)
        self.consumer.join(3)


def create_player(directory, device='plughw:C48K2Ch,0', root=ROOT):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    synthesize = MeloSynthesizer(directory / 'synthesis', root=root)
    return SentencePlayer(synthesize, lambda job: AplaySink(device, directory / f'{job.request_id}-aplay.log'))
