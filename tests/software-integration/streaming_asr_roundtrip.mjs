// Real native ASR -> real SDK/Runtime. The only action mutates test memory.
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { AssistantClient } from '../../packages/web-sdk/src/index.js'
import { StreamingAsrClient } from '../../apps/guxian_vue/src/services/streamingAsrClient.js'
const [controlUrl, asrUrl, wavPath] = process.argv.slice(2)
for (const url of [controlUrl,asrUrl]) assert.equal(new URL(url).hostname,'127.0.0.1')
const terminal = new AssistantClient('streaming-terminal'), provider = new AssistantClient('streaming-test-provider')
const messages = [], providerMessages = [], partials = [], finals = []
let executions = 0, restores = 0, memory = 'before'
terminal.onProtocolMessage(message => messages.push(message))
provider.onProtocolMessage(message => providerMessages.push(message))
provider.registerAction({ name:'ui.openPanel',description:'TEST ONLY in-memory panel',riskLevel:'write',
  inputSchema:{type:'object',properties:{panelId:{type:'string'}},required:['panelId']},
  execute:async args=>{executions++;memory=args.panelId;return {success:true,summary:'仅测试面板已打开',undoToken:'test-only'}},
  undo:async()=>{restores++;memory='before'} })
const options = {url:controlUrl,token:'',origin:'http://127.0.0.1',heartbeatIntervalMs:100,reconnect:{enabled:false}}
async function wait(predicate,label) {
  const deadline=Date.now()+8000
  while(Date.now()<deadline){const value=predicate();if(value)return value;await new Promise(r=>setTimeout(r,20))}
  throw new Error(`timeout: ${label}`)
}
function wave(path) {
  const buffer=fs.readFileSync(path);let rate,channels,width,data
  for(let offset=12;offset+8<=buffer.length;){
    const name=buffer.toString('ascii',offset,offset+4),length=buffer.readUInt32LE(offset+4),body=offset+8
    if(name==='fmt '){channels=buffer.readUInt16LE(body+2);rate=buffer.readUInt32LE(body+4);width=buffer.readUInt16LE(body+14)}
    if(name==='data')data=buffer.subarray(body,body+length)
    offset=body+length+(length%2)
  }
  assert.equal(channels,1);assert.equal(width,16);assert.ok(data)
  return {rate,data}
}
const source=wave(wavPath)
const asr = new StreamingAsrClient({url:asrUrl,onPartial:(text,event)=>{
  partials.push({text,wall:Date.now()})
  // Deliberately forward partial to prove the Runtime guard also holds.
  terminal.reportSpeechTranscript(text,false,'zh',{requestId:event.requestId})
},onFinal:(text,event)=>{
  finals.push(text)
  const metadata={requestId:event.requestId,idempotencyKey:event.requestId,
    source:{streamSessionId:event.sessionId,utteranceId:event.payload.utteranceId,sequence:event.payload.sequence}}
  terminal.reportSpeechTranscript(text,true,'zh',metadata)
  terminal.reportSpeechTranscript(text,true,'zh',metadata)
}})
try {
  await terminal.connect({...options,clientRole:'local_terminal'})
  await provider.connect({...options,clientRole:'test_only_provider'})
  await wait(()=>providerMessages.some(m=>m.type==='heartbeat.ack'),'catalog barrier')
  await asr.start(source.rate)
  const started=Date.now(),frame=Math.round(source.rate*.08)*2
  for(let offset=0;offset<source.data.length;offset+=frame){
    await new Promise(r=>setTimeout(r,Math.max(0,started+offset/2/source.rate*1000-Date.now())))
    assert.equal(executions,0)
    assert.equal(messages.filter(m=>m.type==='confirmation.request').length,0)
    asr.pushPCM(source.data.subarray(offset,offset+frame))
  }
  assert.ok(partials.length>0,'nonempty partial must precede audio EOF')
  assert.equal(finals.length,0,'no premature business final')
  await asr.finish()
  const confirmation=await wait(()=>messages.find(m=>m.type==='confirmation.request'),'final confirmation')
  assert.equal(executions,0);assert.equal(finals.length,1)
  terminal.confirmTask(confirmation.payload.taskId,true)
  const done=await wait(()=>messages.find(m=>m.type==='task.status'&&m.payload.state==='COMPLETED'),'action.result')
  assert.equal(executions,1);assert.equal(memory,'flood-analysis')
  terminal.undoLastAction(done.payload.taskId)
  await wait(()=>messages.some(m=>m.type==='task.undo.ack'),'undo result ack')
  assert.equal(restores,1);assert.equal(memory,'before')
  asr.cancel();await asr.start(source.rate);asr.pushPCM(source.data.subarray(0,frame));asr.cancel()
  await new Promise(r=>setTimeout(r,100));assert.equal(finals.length,1)
  provider.disconnect();terminal.disconnect();await terminal.connect({...options,clientRole:'local_terminal'})
  await new Promise(r=>setTimeout(r,100));assert.equal(executions,1)
  console.log(JSON.stringify({passed:true,test_only:true,partials:partials.length,finals,
    ttfp_wall_seconds:(partials[0].wall-started)/1000,executions,restores,cancel_no_final:true,
    duplicate_final_blocked:true,partial_no_execution:true,reconnect_no_replay:true,physical_audio_verified:false}))
} finally {asr.cancel();terminal.disconnect();provider.disconnect()}
