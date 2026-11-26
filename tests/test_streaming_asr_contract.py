"""Safety contract before adding streaming metadata to the existing transcript."""
from src.assistant_runtime.runtime_container import RuntimeContainer


def test_partial_and_status_never_reach_intent_resolution():
    calls=[]
    runtime=RuntimeContainer(enabled=True,intent_resolver=lambda text,ctx:calls.append(text))
    for event,text in [('partial','打开闸门'),('speech_start',''),('cancel','')]:
        assert runtime.handle_new_protocol_message({'type':'speech.transcript','requestId':'s:1',
            'sessionId':'stream-test','payload':{'text':text,'isFinal':False,'language':'zh',
            'event':event,'utteranceId':'u1','sequence':1}},'test-only') is None
    assert calls==[]


class FakeNativeStream:
    """Explicit logic substitute; not counted as native model inference."""
    text='';process_seconds=0.;calls=0
    def accept(self,samples,finished=False):
        self.calls+=1
        if len(samples) and abs(float(samples[0]))>.01:
            self.text='测试partial';return [self.text],False,.001
        return [],False,.001


class FakeEngine:
    def stream(self):return FakeNativeStream()


def session():
    from src.streaming_asr.engine import Session
    return Session(FakeEngine(),'unit-test',16000)


def test_session_partial_has_existing_envelope_and_final_is_stable():
    import numpy as np
    s=session();pcm=np.full(1280,1000,dtype='<i2').tobytes()
    partials=s.frame(pcm,1,1)
    assert [e['payload']['event'] for e in partials]==['speech_start','partial']
    assert all(e['type']=='speech.transcript' and e['payload']['isFinal'] is False for e in partials)
    events=s.control('end',2);final=next(e for e in events if e['payload']['event']=='final')
    from src.assistant_runtime.protocol import PROTOCOL_VERSION, SpeechTranscriptPayload
    assert final['version']==PROTOCOL_VERSION
    assert SpeechTranscriptPayload(**final['payload']).utteranceId=='unit-test:1'
    assert final['payload']['isFinal'] and final['requestId']=='asr:unit-test:1:final'
    assert s.utterance==2 and s.stream.text==''


def test_cancel_and_duplicate_frames_cannot_finalize():
    import numpy as np
    s=session();pcm=np.full(1280,1000,dtype='<i2').tobytes()
    s.frame(pcm,1,1)
    assert s.frame(pcm,1,1)[0]['payload']['errorCode']=='duplicate_or_old_frame'
    events=s.control('cancel',2)
    assert not any(e['payload']['isFinal'] for e in events)
    assert s.frame(pcm,3,1)[0]['payload']['errorCode']=='stale_utterance'
    assert s.frame(pcm,4,2)[-1]['payload']['event']=='partial'


def test_silence_and_long_timeout_never_execute_partial():
    import numpy as np
    s=session();quiet=np.zeros(1280,dtype='<i2').tobytes();events=[]
    for i in range(1,130):events+=s.frame(quiet,i,s.utterance)
    assert not any(e['payload']['isFinal'] for e in events)
    s.active=True;s.audio_time=131;s.utterance_start=0
    events=s.frame(quiet,130,s.utterance)
    assert any(e['payload'].get('errorCode')=='utterance_duration_limit' for e in events)
    assert not any(e['payload']['isFinal'] for e in events)


def test_invalid_format_and_frame_gap_are_explicit():
    import pytest
    from src.streaming_asr.engine import Session
    with pytest.raises(ValueError):Session(FakeEngine(),'unit-test',12345)
    s=session()
    assert s.frame(b'12',2,1)[0]['payload']['errorCode']=='frame_sequence_gap'
    assert s.frame(b'1',1,1)[0]['payload']['errorCode']=='invalid_pcm_frame'


def test_acoustic_endpoint_keeps_inflight_pcm_but_cancel_rejects_it():
    import numpy as np
    s=session();pcm=np.full(1280,1000,dtype='<i2').tobytes()
    s.frame(pcm,1,1);s.finish('endpoint')
    assert s.utterance==2
    events=s.frame(pcm,2,1)  # sent before the client received automatic reset
    assert not any(e['payload']['event']=='error' for e in events)
    s.control('cancel',3)
    assert s.frame(pcm,4,2)[0]['payload']['errorCode']=='stale_utterance'
