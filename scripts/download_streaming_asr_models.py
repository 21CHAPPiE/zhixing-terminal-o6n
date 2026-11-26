#!/usr/bin/env python3
"""Fixed official streaming artifacts. Project-only storage; no model execution."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
ROOT=Path(__file__).resolve().parents[1]
MODELS=ROOT/'.tools/streaming-asr/models'


def sha(path):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def valid(path,item):
    return path.is_file() and path.stat().st_size==item['bytes'] and sha(path)==item['sha256']


def fetch(url,path):
    path.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run(['curl','-fL','--retry','3','--connect-timeout','30','--max-time','1800',
                    '-C','-','-o',str(path),url],check=True)


def main(args):
    catalog=json.loads((ROOT/'config/models/streaming-asr-models.json').read_text())
    for tag in args.models:
        item=catalog[tag];directory=MODELS/item['directory']
        if tag!='paraformer':
            archive=MODELS/(item['directory']+'.tar.bz2')
            if not archive.is_file() or sha(archive)!=item['archive_sha256']:
                fetch(item['archive_url'],archive)
            if sha(archive)!=item['archive_sha256']:raise ValueError('archive verification failed; preserve for diagnosis')
            if not all(valid(directory/x['name'],x) for x in item['files']):
                with tarfile.open(archive,mode='r|bz2') as contents:
                    for member in contents:
                        parts=Path(member.name).parts
                        if not parts or parts[0]!=item['directory'] or '..' in parts or member.issym() or member.islnk():
                            raise ValueError('unsafe archive member')
                        contents.extract(member,MODELS)
        else:
            for file in item['files']:
                destination=directory/file['name']
                if not valid(destination,file):fetch(file['url'],destination)
        if not all(valid(directory/x['name'],x) for x in item['files']):raise ValueError('model file verification failed')
        print(tag,'model files verified')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('models',nargs='+',choices=['small','standard','paraformer'])
    main(p.parse_args())
