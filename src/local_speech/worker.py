"""JSON-lines CPU inference worker. Run only with the isolated speech Python.

No microphone, playback, network, business execution or credentials are used.
Model roots and input/output files are supplied by the trusted parent process.
"""
import contextlib
import json
import math
import os
from pathlib import Path
import resource
import sys
import time

os.environ.setdefault('HF_HUB_OFFLINE', '1')
os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')


class Engines:
    def __init__(self):
        self.asr = None
        self.tts = None
        self.melo = None

    def run(self, job):
        import numpy as np
        import soundfile as sf
        from scipy.signal import resample_poly
        started = time.perf_counter()
        operation = job['operation']
        load_seconds = 0.0
        if operation == 'asr':
            info = sf.info(job['input'])
            if not 8000 <= info.samplerate <= 192000 or not 1 <= info.channels <= 8:
                raise ValueError('unsupported_audio_format')
            if not 0 < info.duration <= 180:
                raise ValueError('audio_duration_must_be_0_to_180_seconds')
            samples, rate = sf.read(job['input'], dtype='float32', always_2d=True)
            samples = samples.mean(axis=1)
            if not np.isfinite(samples).all():
                raise ValueError('non_finite_audio')
            if np.max(np.abs(samples)) < 0.001 or np.sqrt(np.mean(samples ** 2)) < 0.0001:
                return {'text': '', 'silence': True, 'duration': info.duration,
                        'backend': 'qwen3-asr-int8', 'mock': False}
            if rate != 16000:
                gcd = math.gcd(rate, 16000)
                samples = resample_poly(samples, 16000 // gcd, rate // gcd).astype('float32')
            preprocess_seconds = time.perf_counter() - started
            if self.asr is None:
                import sherpa_onnx
                root = Path(job['model'])
                before = time.perf_counter()
                self.asr = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
                    conv_frontend=str(root/'conv_frontend.onnx'),
                    encoder=str(root/'encoder.int8.onnx'), decoder=str(root/'decoder.int8.onnx'),
                    tokenizer=str(root/'tokenizer'), num_threads=4, provider='cpu',
                    max_new_tokens=256)
                load_seconds = time.perf_counter() - before
            before = time.perf_counter()
            segments = []
            # File-based bounded 25-second segments; this is not a VAD claim.
            for offset in range(0, len(samples), 25 * 16000):
                stream = self.asr.create_stream()
                stream.accept_waveform(16000, samples[offset:offset + 25 * 16000])
                self.asr.decode_stream(stream)
                segments.append(stream.result.text)
            inference_seconds = time.perf_counter() - before
            result = {'text': ' '.join(s for s in segments if s).strip(),
                      'segments': segments, 'duration': info.duration,
                      'preprocess_seconds': preprocess_seconds, 'inference_seconds': inference_seconds,
                      'backend': 'qwen3-asr-int8', 'mock': False}
        elif operation == 'tts':
            text = job['text'].strip()
            if not text or len(text) > 500:
                raise ValueError('tts_text_must_be_1_to_500_characters')
            if job.get('backend') == 'melo':
                import sherpa_onnx
                if self.melo is None:
                    root = Path(job['model'])
                    before = time.perf_counter()
                    config = sherpa_onnx.OfflineTtsConfig(
                        model=sherpa_onnx.OfflineTtsModelConfig(
                            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                                model=str(root/'model.onnx'), lexicon=str(root/'lexicon.txt'),
                                tokens=str(root/'tokens.txt'), dict_dir=str(root/'dict')),
                            num_threads=4, provider='cpu'),
                        rule_fsts=','.join(str(root/p) for p in ('date.fst', 'number.fst')))
                    if not config.validate():
                        raise ValueError('invalid_melo_config')
                    self.melo = sherpa_onnx.OfflineTts(config)
                    load_seconds = time.perf_counter() - before
                before = time.perf_counter()
                audio = self.melo.generate(text, sid=0, speed=1.0)
                wavs, rate = [audio.samples], audio.sample_rate
                inference_seconds = time.perf_counter() - before
                backend = 'sherpa-melo-zh-en'
            else:
                import torch
                torch.set_num_threads(4)
                if self.tts is None:
                    from qwen_tts import Qwen3TTSModel
                    before = time.perf_counter()
                    self.tts = Qwen3TTSModel.from_pretrained(job['model'], device_map='cpu',
                        dtype=torch.float32, attn_implementation='eager', local_files_only=True)
                    load_seconds = time.perf_counter() - before
                before = time.perf_counter()
                with torch.inference_mode():
                    wavs, rate = self.tts.generate_custom_voice(text=text,
                        language=job.get('language', 'Chinese'), speaker=job.get('speaker', 'Vivian'),
                        do_sample=False, subtalker_dosample=False, max_new_tokens=1024)
                inference_seconds = time.perf_counter() - before
                backend = 'qwen3-tts-customvoice'
            samples = np.asarray(wavs[0], dtype='float32').reshape(-1)
            if not len(samples) or not np.isfinite(samples).all() or np.max(np.abs(samples)) < 0.001:
                raise ValueError('empty_or_silent_tts')
            if backend == 'qwen3-tts-customvoice' and len(samples) / rate >= 80:
                raise ValueError('tts_generation_limit_possible')
            sf.write(job['output'], samples, rate, subtype='PCM_16')
            result = {'output': job['output'], 'sample_rate': rate, 'samples': len(samples),
                      'duration': len(samples)/rate, 'peak': float(np.max(np.abs(samples))),
                      'rms': float(np.sqrt(np.mean(samples**2))),
                      'clipped_fraction': float(np.mean(np.abs(samples) >= 1)),
                      'inference_seconds': inference_seconds, 'backend': backend,
                      'mock': False, 'streaming': False, 'ttfa_seconds': None}
        else:
            raise ValueError('unknown_operation')
        result.update(load_seconds=load_seconds, total_seconds=time.perf_counter()-started,
                      peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return result


def main():
    engines = Engines()
    for line in sys.stdin:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                result = engines.run(json.loads(line))
            reply = {'ok': True, 'result': result}
        except Exception as exc:
            import traceback
            traceback.print_exc(file=sys.stderr)
            reply = {'ok': False, 'error': type(exc).__name__ + ': ' + str(exc)}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
