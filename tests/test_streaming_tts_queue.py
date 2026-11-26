import threading
import time
import pytest
from src.local_speech.streaming_tts import (
    BYTES_PER_SECOND, SentencePlayer, speech_summary, split_sentences,
)


class Sink:
    def __init__(self, job, records, block=None):
        self.job, self.records, self.block = job, records, block
        self.started, self.aborted = threading.Event(), threading.Event()

    def write(self, data):
        self.started.set()
        self.records.append((self.job.text, bytes(data)))
        if self.block:
            self.aborted.wait(2)

    def finish(self):
        pass

    def abort(self):
        self.aborted.set()


def synth(text):
    return b'\x01\x00' * 2000, {'text': text}


def complete(job):
    assert job.done.wait(2), job.snapshot()
    assert job.state == 'completed', job.snapshot()


def test_sentence_budget_punctuation_and_numeric_integrity():
    text = '研究区是河南伊河源头的东湾流域，面积2856平方公里；降水占全年50.25%。结束！'
    chunks = split_sentences(text)
    assert ''.join(chunks) == text
    assert chunks[0] == '研究区是河南伊河源头的东湾流域，'
    assert len(chunks[0]) <= 20
    assert all(len(chunk) <= 20 for chunk in chunks[1:])
    assert any('2856' in chunk for chunk in chunks)
    assert any('50.25' in chunk for chunk in chunks)
    assert all(chunk.strip('。！？；，') for chunk in chunks)


def test_speech_field_is_optional_bounded_and_never_replaces_full_reply():
    reply = '完整回答第一句。' + '其余内容' * 30
    assert speech_summary(reply) == '完整回答第一句。'
    assert speech_summary(reply, {'invalid': 'type'}) == '完整回答第一句。'
    assert speech_summary(reply, '短版') == '短版'
    assert len(speech_summary(reply, '声' * 70)) == 50
    assert len(reply) > 50


def test_queue_order_and_first_audio_before_later_synthesis_finishes():
    second_started, release_second = threading.Event(), threading.Event()
    records, sinks = [], []
    calls = []
    def controlled(text):
        calls.append(text)
        if len(calls) == 2:
            second_started.set()
            assert release_second.wait(2)
        return synth(text)
    def factory(job):
        sink = Sink(job, records)
        sinks.append(sink)
        return sink
    player = SentencePlayer(controlled, factory, common_phrases=())
    try:
        job = player.submit('第一句。第二句。')
        assert second_started.wait(1)
        deadline = time.monotonic() + 1
        while not records and time.monotonic() < deadline:
            time.sleep(.005)
        assert records, 'first sentence waited for the entire reply'
        assert job.first_pcm_written is not None
        assert not job.done.is_set()
        release_second.set()
        complete(job)
        assert calls == ['第一句。', '第二句。']
        assert len(sinks) == 1, 'one PCM stream should cover the whole reply'
    finally:
        release_second.set()
        player.close()


def test_cancel_aborts_active_stream_and_discards_queued_sentences():
    records, sinks = [], []
    def factory(job):
        sink = Sink(job, records, block=True)
        sinks.append(sink)
        return sink
    player = SentencePlayer(synth, factory, common_phrases=())
    try:
        job = player.submit('第一句。第二句。第三句。第四句。')
        deadline = time.monotonic() + 1
        while not sinks and time.monotonic() < deadline:
            time.sleep(.005)
        assert sinks and sinks[0].started.wait(1)
        started = time.monotonic()
        player.cancel()
        assert time.monotonic() - started < .2
        assert sinks[0].aborted.is_set() and job.state == 'cancelled'
        assert player.queue.empty()
    finally:
        player.close()


def test_new_turn_drops_late_old_synthesis_and_preserves_latest_owner_sequence():
    old_started, release_old = threading.Event(), threading.Event()
    records = []
    def controlled(text):
        if text == '旧回答。':
            old_started.set()
            assert release_old.wait(2)
        return synth(text)
    player = SentencePlayer(controlled, lambda j: Sink(j, records), common_phrases=())
    try:
        old = player.submit('旧回答。', owner='browser', sequence=1)
        assert old_started.wait(1)
        new = player.submit('新回答。', owner='browser', sequence=2)
        assert player.cancel(owner='browser', sequence=1) is False
        with pytest.raises(ValueError, match='stale'):
            player.submit('迟到旧请求', owner='browser', sequence=1)
        release_old.set()
        complete(new)
        assert old.state == 'cancelled'
        assert records and all(text == '新回答。' for text, _ in records)
    finally:
        release_old.set()
        player.close()


def test_common_acknowledgements_are_precomputed_and_reused():
    calls, records = [], []
    def counted(text):
        calls.append(text)
        return synth(text)
    player = SentencePlayer(counted, lambda j: Sink(j, records))
    try:
        assert player.ready.wait(1)
        startup_calls = list(calls)
        assert set(startup_calls) == {'好的', '请确认是否执行', '已撤销', '已取消'}
        for phrase in ['已取消', '已撤销。', '好的']:
            job = player.submit(phrase)
            complete(job)
            assert job.chunks[0]['cached'] is True
        assert calls == startup_calls
    finally:
        player.close()


def test_synthesis_error_does_not_wedge_the_next_turn():
    def sometimes_fails(text):
        if '失败' in text:
            raise RuntimeError('fixture failure')
        return synth(text)
    player = SentencePlayer(sometimes_fails, lambda j: Sink(j, []), common_phrases=())
    try:
        bad = player.submit('失败。')
        assert bad.done.wait(1) and bad.state == 'error'
        complete(player.submit('恢复。'))
    finally:
        player.close()


def test_cached_cancel_ack_bypasses_an_old_inflight_synthesis():
    old_started, release_old = threading.Event(), threading.Event()
    def controlled(text):
        if text == '旧回答。':
            old_started.set()
            assert release_old.wait(2)
        return synth(text)
    player = SentencePlayer(controlled, lambda j: Sink(j, []))
    try:
        assert player.ready.wait(1)
        old = player.submit('旧回答。')
        assert old_started.wait(1)
        ack = player.submit('已取消')
        complete(ack)
        assert old.state == 'cancelled'
        assert not release_old.is_set(), 'ack waited behind the old inference'
        assert ack.chunks[0]['cached']
    finally:
        release_old.set()
        player.close()


@pytest.mark.parametrize('second_ok', [True, False])
def test_empty_model_output_retries_once_and_never_returns_silence(tmp_path, monkeypatch, second_ok):
    import io
    import json
    from types import SimpleNamespace
    import src.local_speech.streaming_tts as module
    responses = [{'ok': False, 'error': 'empty_or_silent_tts'},
                 {'ok': True, 'result': {}} if second_ok else {'ok': False, 'error': 'empty_or_silent_tts'}]
    process = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(''.join(json.dumps(r) + '\n' for r in responses)))
    monkeypatch.setattr(module.select, 'select', lambda *args: ([process.stdout], [], []))
    monkeypatch.setattr(module, 'prepare_pcm', lambda path: b'audio')
    worker = module.MeloSynthesizer(tmp_path)
    if second_ok:
        pcm, metadata = worker._synthesize(process, '已取消')
        assert pcm == b'audio' and metadata['attempts'] == 2
    else:
        with pytest.raises(RuntimeError, match='melo_synthesis_failed'):
            worker._synthesize(process, '已取消')
    assert len(process.stdin.getvalue().splitlines()) == 2
