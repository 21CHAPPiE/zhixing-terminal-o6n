"""One persistent CPU model, native per-session online decoder/cache states."""
import time
from pathlib import Path
import numpy as np
from src.assistant_runtime.protocol_version import PROTOCOL_VERSION

ROOT = Path(__file__).resolve().parents[2]
NAMES = {'small':'sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01',
         'standard':'sherpa-onnx-streaming-zipformer-ctc-zh-int8-2025-06-30'}


class Engine:
    def __init__(self, backend='small', chunk=10):
        self.backend=backend; self.chunk=chunk
        started=time.perf_counter()
        if backend in NAMES:
            import sherpa_onnx
            root=ROOT/'.tools/streaming-asr/models'/NAMES[backend]
            self.model=sherpa_onnx.OnlineRecognizer.from_zipformer2_ctc(
                tokens=str(root/'tokens.txt'),model=str(root/'model.int8.onnx'),
                num_threads=2,provider='cpu',enable_endpoint_detection=True,
                rule1_min_trailing_silence=2.0,rule2_min_trailing_silence=.8,
                rule3_min_utterance_length=120)
        elif backend=='paraformer':
            import torch
            torch.set_num_threads(4)
            from funasr import AutoModel
            self.model=AutoModel(model=str(ROOT/'.tools/streaming-asr/models/paraformer-zh-streaming'),
                device='cpu',ncpu=4,disable_update=True,disable_pbar=True,disable_log=True)
        else:raise ValueError('unknown_backend')
        self.load_seconds=time.perf_counter()-started

    def stream(self):
        return NativeStream(self)


class NativeStream:
    def __init__(self,engine):
        self.engine=engine;self.text='';self.cache={};self.pending=np.empty(0,np.float32)
        self.stream=engine.model.create_stream() if engine.backend in NAMES else None
        self.process_seconds=0.;self.calls=0

    def accept(self,samples,finished=False):
        start=time.perf_counter();updates=[]
        if self.stream is not None:
            if len(samples):self.stream.accept_waveform(16000,samples)
            if finished:self.stream.input_finished()
            while self.engine.model.is_ready(self.stream):
                self.engine.model.decode_stream(self.stream);self.calls+=1
                text=self.engine.model.get_result(self.stream)
                if text!=self.text:
                    self.text=text;updates.append(text)
            endpoint=self.engine.model.is_endpoint(self.stream)
        else:
            self.pending=np.concatenate((self.pending,samples))
            stride=self.engine.chunk*960
            flushed=False
            while len(self.pending)>=stride or (finished and len(self.pending)):
                take=min(len(self.pending),stride);frame=self.pending[:take];self.pending=self.pending[take:]
                last=finished and not len(self.pending)
                flushed=flushed or last
                result=self.engine.model.generate(input=frame,cache=self.cache,is_final=last,
                    chunk_size=[0,self.engine.chunk,self.engine.chunk//2],
                    encoder_chunk_look_back=4,decoder_chunk_look_back=1,disable_pbar=True)
                self.calls+=1
                text=result[0].get('text','') if result else ''
                if text:
                    # FunASR streaming API returns the newly decoded chunk, not
                    # the entire utterance; join while retaining the native cache.
                    self.text+=text;updates.append(self.text)
            if finished and self.cache and not flushed:
                result=self.engine.model.generate(input=np.zeros(0,np.float32),cache=self.cache,
                    is_final=True,chunk_size=[0,self.engine.chunk,self.engine.chunk//2],
                    encoder_chunk_look_back=4,decoder_chunk_look_back=1,disable_pbar=True)
                self.calls+=1
                if result and result[0].get('text'):
                    self.text+=result[0]['text'];updates.append(self.text)
            endpoint=False
        elapsed=time.perf_counter()-start;self.process_seconds+=elapsed
        return updates,endpoint,elapsed


class Session:
    """Frame validation, bounded session state and endpoint lifecycle.

    Every event uses the existing speech.transcript envelope. Only event=final
    carries isFinal=True. Status/partial events cannot execute Runtime actions.
    """
    def __init__(self,engine,session_id,rate=16000):
        if rate not in (8000,16000,22050,24000,44100,48000):raise ValueError('unsupported_sample_rate')
        self.engine=engine;self.session_id=session_id;self.rate=rate
        self.utterance=0;self.sequence=0;self.input_seq=0;self.audio_time=0.
        self.active=False;self.ended=False;self.last_voice=0.;self.started=time.perf_counter()
        self.reset()

    def event(self,event,text='',**extra):
        self.sequence+=1
        final=event=='final'
        return {'version':PROTOCOL_VERSION,'type':'speech.transcript','sessionId':self.session_id,
            'requestId':f'asr:{self.session_id}:{self.utterance}:final' if final else f'asr:{self.session_id}:{self.sequence}',
            'seq':self.sequence,'timestamp':int(time.time()*1000),
            'payload':{'event':event,'text':text,'isFinal':final,'language':'zh',
                'utteranceId':f'{self.session_id}:{self.utterance}','utterance':self.utterance,
                'sequence':self.sequence,'audioTimeSeconds':self.audio_time,
                'wallSeconds':time.perf_counter()-self.started,'mock':False,**extra}}

    def reset(self):
        self.utterance+=1;self.stream=self.engine.stream();self.active=False;self.ended=False
        self.continuation_from=None
        self.last_voice=self.audio_time;self.utterance_start=self.audio_time
        self.resampler=None
        if self.rate!=16000:
            import soxr
            self.resampler=soxr.ResampleStream(self.rate,16000,1,dtype='float32')

    def final(self,reason):
        events=[]
        if self.active and not self.ended:
            events.append(self.event('speech_end',lastVoiceAudioSeconds=self.last_voice));self.ended=True
        text=self.stream.text if self.active else ''
        events.append(self.event('final',text,reason=reason,
            lastVoiceAudioSeconds=self.last_voice,decodeSeconds=self.stream.process_seconds,
            decodeCalls=self.stream.calls))
        previous=self.utterance
        self.reset()
        # Acoustic endpointing does not invalidate already in-flight contiguous
        # PCM from the same continuous capture. Explicit cancel/reset does.
        if reason=='endpoint':self.continuation_from=previous
        events.append(self.event('reset'))
        return events

    def frame(self,pcm,seq,utterance):
        if seq<=self.input_seq:return [self.event('error',errorCode='duplicate_or_old_frame')]
        if seq!=self.input_seq+1:return [self.event('error',errorCode='frame_sequence_gap')]
        self.input_seq=seq
        if utterance!=self.utterance and utterance!=self.continuation_from:
            return [self.event('error',errorCode='stale_utterance')]
        if utterance==self.utterance:self.continuation_from=None
        if len(pcm)%2 or not 0<len(pcm)<=int(self.rate*.1)*2:
            return [self.event('error',errorCode='invalid_pcm_frame')]
        samples=np.frombuffer(pcm,dtype='<i2').astype(np.float32)/32768
        self.audio_time+=len(samples)/self.rate
        events=[]
        voiced=float(np.sqrt(np.mean(samples*samples)))>=.002
        if voiced:
            self.last_voice=self.audio_time
            if not self.active:
                self.active=True;events.append(self.event('speech_start'))
            self.ended=False
        elif self.active and not self.ended and self.audio_time-self.last_voice>=.24:
            self.ended=True;events.append(self.event('speech_end',lastVoiceAudioSeconds=self.last_voice))
        if self.resampler is not None:samples=self.resampler.resample_chunk(samples)
        updates,endpoint,_=self.stream.accept(samples)
        for text in updates:
            if text.strip() and self.active:events.append(self.event('partial',text))
        if self.audio_time-self.utterance_start>=120:
            events.append(self.event('error',errorCode='utterance_duration_limit'))
            self.reset();events.append(self.event('reset'))
        elif self.active and (endpoint or self.audio_time-self.last_voice>=1.6):
            events+=self.finish('endpoint')
        elif not self.active and (endpoint or self.audio_time-self.utterance_start>=10):
            previous=self.utterance
            self.reset();self.continuation_from=previous;events.append(self.event('reset'))
        return events

    def finish(self,reason='eof'):
        tail=self.resampler.resample_chunk(np.empty(0,np.float32),last=True) if self.resampler else np.empty(0,np.float32)
        # SDK padding flushes receptive-field lookahead only, never replays the
        # utterance. Ordinary partials have already been emitted frame by frame.
        tail=np.concatenate((tail,np.zeros(8000,np.float32)))
        updates,_,_=self.stream.accept(tail,finished=True)
        events=[self.event('partial',text) for text in updates if text.strip() and self.active]
        return events+self.final(reason)

    def control(self,command,seq):
        if seq<=self.input_seq:return [self.event('error',errorCode='duplicate_or_old_control')]
        if seq!=self.input_seq+1 and command!='reset':return [self.event('error',errorCode='control_sequence_gap')]
        self.input_seq=seq
        if command=='end':return self.finish()
        if command in ('cancel','reset'):
            event=self.event(command);self.reset();return [event,self.event('reset')]
        return [self.event('error',errorCode='unknown_command')]
