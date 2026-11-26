#!/usr/bin/env python3
"""Actual offline speech benchmark; explicitly invoked, never part of fast tests.

Run with Phase B Python. Models and resulting WAVs stay in ignored directories.
"""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.local_speech.adapter import SpeechAdapter


def normalized(text):
    return ''.join(c for c in text.lower() if not unicodedata.category(c).startswith(('P', 'Z', 'S')))


def distance(left, right):
    row = list(range(len(right)+1))
    for i, a in enumerate(left, 1):
        nxt = [i]
        for j, b in enumerate(right, 1):
            nxt.append(min(nxt[-1]+1, row[j]+1, row[j-1]+(a != b)))
        row = nxt
    return row[-1]


async def main(mode):
    out = ROOT/'.cache/phase-c1'
    out.mkdir(exist_ok=True, parents=True)
    adapter = SpeechAdapter(timeout=900, tts_backend='melo' if mode == 'melo' else 'qwen3')
    records = []
    try:
        if mode == 'asr':
            samples = adapter.model_root/'sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/test_wavs'
            references = {}
            name = None
            for line in (samples/'transcript.txt').read_text().splitlines():
                if '.wav ' in line:
                    name, text = line.split('.wav ', 1)
                    name += '.wav'
                    references[name.strip()] = text.strip()
                elif name and line.strip():
                    references[name.strip()] += ' '+line.strip()
            for name in ['noise2.wav', 'fast1.wav', 'f1_noise.wav', 'noise1-en.wav']:
                for repeat in range(3):
                    before = time.perf_counter()
                    result = await adapter.run('asr', input=str(samples/name))
                    reference = references[name]
                    if name in ('f1_noise.wav', 'noise1-en.wav'):
                        import re
                        left = re.findall(r"[a-z0-9']+", reference.lower())
                        right = re.findall(r"[a-z0-9']+", result['text'].lower())
                        metric = 'WER'
                    else:
                        left, right = normalized(reference), normalized(result['text'])
                        metric = 'CER'
                    result.update(sample=name, repeat=repeat, reference=reference,
                        metric=metric, errors=distance(left,right), reference_units=len(left),
                        error_rate=distance(left,right)/len(left),
                        wall_seconds=time.perf_counter()-before, source='official release test_wavs')
                    records.append(result)
                    (out/'asr-results.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
                    print(json.dumps(result,ensure_ascii=False),flush=True)
        else:
            texts = [('zh-short', '你好，离线语音已准备好。'),
                     ('zh-numbers', '水位一百二十三点五米，请确认。'),
                     ('mixed', '今天是2026年，系统状态 OK。')]
            for name, text in texts:
                for repeat in range(3):
                    before = time.perf_counter()
                    result = await adapter.run('tts', text=text, output=str(out/f'{mode}-{name}-{repeat}.wav'))
                    result.update(sample=name, repeat=repeat, text=text,
                                  wall_seconds=time.perf_counter()-before)
                    result['rtf'] = result['inference_seconds']/result['duration']
                    records.append(result)
                    (out/f'{mode}-results.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
                    print(json.dumps(result,ensure_ascii=False),flush=True)
    finally:
        await adapter.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['asr','tts','melo'])
    asyncio.run(main(parser.parse_args().mode))
