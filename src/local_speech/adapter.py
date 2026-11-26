"""Bounded, cancellable process adapter; keeps Phase B dependencies isolated."""
import asyncio
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class SpeechAdapter:
    def __init__(self, python=None, model_root=None, timeout=300, tts_backend='qwen3'):
        self.python = Path(python or ROOT/'.tools/speech/venv/bin/python')
        self.model_root = Path(model_root or ROOT/'.tools/speech/models')
        if tts_backend not in ('qwen3', 'melo'):
            raise ValueError('unsupported_tts_backend')
        self.tts_backend = tts_backend
        self.timeout = timeout
        self.process = None
        self.loop = None
        self.lock = asyncio.Lock()
        self.loaded = set()
        self.last_error = None
        self._log = None

    def health(self):
        tts_files = ((self.model_root/'vits-melo-tts-zh_en/model.onnx',)
            if self.tts_backend == 'melo' else (
                self.model_root/'Qwen3-TTS-12Hz-0.6B-CustomVoice/model.safetensors',
                self.model_root/'Qwen3-TTS-12Hz-0.6B-CustomVoice/speech_tokenizer/model.safetensors'))
        configured = self.python.is_file() and all(p.is_file() for p in (
            *(self.model_root/'sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25'/name
              for name in ('conv_frontend.onnx', 'encoder.int8.onnx', 'decoder.int8.onnx',
                           'tokenizer/vocab.json', 'tokenizer/merges.txt', 'tokenizer/tokenizer_config.json')),
            *tts_files))
        alive = self.process is not None and self.process.returncode is None
        return {'backend': 'local_cpu', 'tts_backend': self.tts_backend, 'mock': False, 'configured': configured,
                'ready': configured and alive and self.loaded == {'asr', 'tts'},
                'loaded': sorted(self.loaded), 'hardware_verified': False,
                'last_error': self.last_error}

    async def close(self):
        process, self.process = self.process, None
        self.loaded.clear()
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 3)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        if self._log:
            self._log.close()
            self._log = None

    async def run(self, operation, **values):
        # One inference at a time; reject overload rather than unbounded queuing.
        if self.lock.locked():
            raise RuntimeError('speech_busy')
        async with self.lock:
            self.loop = asyncio.get_running_loop()
            try:
                if self.process is None or self.process.returncode is not None:
                    await self.close()
                    log_dir = ROOT/'.cache/local-speech'
                    log_dir.mkdir(parents=True, exist_ok=True)
                    self._log = (log_dir/'worker.log').open('ab')
                    env = {**os.environ, 'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1',
                           'PYTHONDONTWRITEBYTECODE': '1', 'HF_HOME': str(ROOT/'.cache/huggingface')}
                    self.process = await asyncio.create_subprocess_exec(str(self.python), '-u',
                        str(ROOT/'src/local_speech/worker.py'), stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE, stderr=self._log, env=env, limit=1024*1024)
                model = ('sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25'
                         if operation == 'asr' else ('vits-melo-tts-zh_en' if self.tts_backend == 'melo'
                                                    else 'Qwen3-TTS-12Hz-0.6B-CustomVoice'))
                job = {'operation': operation, 'model': str(self.model_root/model), 'backend': self.tts_backend, **values}
                self.process.stdin.write((json.dumps(job, ensure_ascii=False)+'\n').encode())
                await self.process.stdin.drain()
                line = await asyncio.wait_for(self.process.stdout.readline(), self.timeout)
                if not line:
                    raise RuntimeError('speech_worker_exited')
                response = json.loads(line)
                if not response['ok']:
                    raise ValueError(response['error'])
                result = response['result']
                if result.get('mock') is False and not result.get('silence'):
                    self.loaded.add(operation)
                self.last_error = None
                return result
            except BaseException as exc:
                self.last_error = type(exc).__name__
                await self.close()
                raise
