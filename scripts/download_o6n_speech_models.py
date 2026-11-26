#!/usr/bin/env python3
"""Download fixed official CPU speech artifacts into ignored project storage.

Network/download authorization is required before invoking. No pip, service,
model execution, credentials or system changes are performed by this script.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT/'.tools/speech/models'
ASR = 'sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25'
ASR_SHA256 = '393f8a14e2f5fb96746aaab342997a40641001fbd5bf9592a080a8329178ee96'
TTS = 'Qwen3-TTS-12Hz-0.6B-CustomVoice'
TTS_REVISION = '85e237c12c027371202489a0ec509ded67b5e4b5'


def sha256(path):
    digest=hashlib.sha256()
    with path.open('rb') as data:
        for chunk in iter(lambda:data.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def download(url, destination):
    destination.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run(['curl','-fL','--retry','4','--connect-timeout','30','--max-time','2400',
                    '-C','-','-o',str(destination),url],check=True)


def main(mode):
    MODELS.mkdir(parents=True,exist_ok=True)
    if mode in ('asr','all'):
        archive=MODELS/(ASR+'.tar.bz2')
        if not archive.exists() or sha256(archive)!=ASR_SHA256:
            download('https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/'+archive.name,archive)
        if sha256(archive)!=ASR_SHA256:raise ValueError('ASR archive SHA256 mismatch; preserve for diagnosis')
        if not (MODELS/ASR/'test_wavs/transcript.txt').is_file():
            with tarfile.open(archive) as contents:
                for member in contents.getmembers():
                    parts=Path(member.name).parts
                    if not parts or parts[0]!=ASR or '..' in parts or member.issym() or member.islnk():
                        raise ValueError('unsafe archive entry')
                contents.extractall(MODELS)
    if mode in ('tts','all'):
        url=f'https://huggingface.co/api/models/Qwen/{TTS}/revision/{TTS_REVISION}?blobs=true'
        metadata=json.load(urllib.request.urlopen(url,timeout=60))
        if metadata['sha']!=TTS_REVISION:raise ValueError('unexpected HF revision')
        (MODELS/TTS).mkdir(exist_ok=True)
        (MODELS/TTS/'download-manifest.json').write_text(json.dumps(metadata,indent=2))
        for item in metadata['siblings']:
            name=item['rfilename']
            if name=='.gitattributes':continue
            if Path(name).is_absolute() or '..' in Path(name).parts:raise ValueError('unsafe model filename')
            destination=MODELS/TTS/name
            expected=item.get('lfs',{}).get('sha256')
            valid=destination.is_file() and destination.stat().st_size==item['size']
            if valid and expected:valid=sha256(destination)==expected
            if not valid:
                download(f'https://huggingface.co/Qwen/{TTS}/resolve/{TTS_REVISION}/{name}',destination)
            if destination.stat().st_size!=item['size'] or (expected and sha256(destination)!=expected):
                raise ValueError('model verification failed: '+name)
    if mode in ('melo','all'):
        name = 'vits-melo-tts-zh_en'
        archive = MODELS/(name+'.tar.bz2')
        expected = 'e58351ed7149f290a54534538badd4077cdbe6fddc964b24d0bee870415d1514'
        # GitHub's older release has no published digest; this is the locally
        # recorded digest of the official HTTPS download, not a signature.
        if not archive.exists() or sha256(archive) != expected:
            download('https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/'+archive.name,archive)
        if sha256(archive) != expected:raise ValueError('Melo archive SHA256 mismatch')
        if not (MODELS/name/'LICENSE').is_file():
            with tarfile.open(archive,mode='r|bz2') as contents:
                for member in contents:
                    parts=Path(member.name).parts
                    if not parts or parts[0]!=name or '..' in parts or member.issym() or member.islnk():
                        raise ValueError('unsafe archive entry')
                    contents.extract(member,MODELS)
    print('Requested official model files verified.')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['asr','tts','melo','all'])
    main(parser.parse_args().mode)
