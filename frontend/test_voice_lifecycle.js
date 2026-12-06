'use strict';
const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const {VoiceController, wav, isWake, wakeCommand} = require('./components/voice_capture/voice.js');

function harness(options = {}) {
  const sent = [], states = [], traces = []; let stops = 0, plays = 0, nextId = 0, releasePlayback;
  class SR {
    static available = async () => 'available';
    start() { this.started = true; }
    abort() { this.aborted = true; }
  }
  SR.prototype.processLocally = false;
  class AudioContext {
    constructor() { this.sampleRate = 16000; this.destination = {}; }
    async resume() {} async close() {}
    createMediaStreamSource() { return {connect(){}, disconnect(){}}; }
    createScriptProcessor() { return {connect(){}, disconnect(){}}; }
  }
  const env = {
    SR, AudioContext, hidden:() => false, status:(...s) => states.push(s),
    trace:(stage, id, kind) => traces.push({stage, event_id:id, kind}),
    id:() => String(++nextId), emit:x => sent.push(x), base64:x => Buffer.from(x).toString('base64'),
    stopPlayback:() => { stops++; if (releasePlayback) releasePlayback(); },
    play:() => { plays++; return new Promise(r => { releasePlayback = r; }); },
    getUserMedia:async () => ({getTracks:() => [{stop(){}}]}), ...options,
  };
  return {c:new VoiceController(env), env, sent, states, traces, stops:() => stops, plays:() => plays, finishPlayback:() => releasePlayback()};
}
function modelHarness(available, install) {
  class SR {
    static available = available;
    start() { this.started = true; }
    abort() { this.aborted = true; }
  }
  SR.prototype.processLocally = false;
  if (install !== undefined) SR.install = install;
  return harness({SR});
}
test('browser-default requires consent and works without local recognition APIs', async () => {
  class SR { start() { this.started = true; } abort() { this.aborted = true; } }
  const h = harness({SR}); await h.c.enable('browser_default', false);
  assert.equal(h.c.enabled, false); assert.equal(h.c.recognition, undefined); assert.match(h.states.at(-1)[1], /consent/i);
  await h.c.enable('browser_default', true);
  assert.equal(h.c.enabled, true); assert.equal(h.c.recognition.started, true);
  assert.equal('processLocally' in h.c.recognition, false); assert.equal(h.c.recognition.lang, 'en-IN');
  assert.match(h.states.at(-1)[1], /browser-default/); h.c.stop();
});
test('browser-default wake with trailing words greets once before question capture', async () => {
  class SR { start() {} abort() {} }
  const h = harness({SR}); await h.c.enable('browser_default', true);
  h.c.captureWake(new Float32Array(4000).fill(0.1));
  const rec = h.c.recognition, result = {resultIndex:0, results:[[{transcript:'Hey Vaani, show my balance'}]]};
  rec.onresult(result); rec.onresult(result); await new Promise(r => setTimeout(r, 600));
  assert.equal(h.sent.length, 1); assert.equal(h.sent[0].kind, 'wake');
  assert.equal('text' in h.sent[0], false); h.c.stop();
});
test('local failure never falls back to browser-default recognition', async () => {
  let starts = 0; class SR { static async available() { return 'unavailable'; } start() { starts++; } abort() {} }
  SR.prototype.processLocally = false;
  const h = harness({SR}); await h.c.enable('on_device', true);
  assert.equal(h.c.enabled, false); assert.equal(starts, 0); assert.equal(h.c.mode, 'on_device');
});
test('normal recognition end restarts once and repeated quick endings stop', async () => {
  const h = harness(); await h.c.enable(); const first = h.c.recognition;
  first.onend(); await new Promise(r => setTimeout(r, 540));
  assert.ok(h.c.recognition); assert.notEqual(h.c.recognition, first);
  h.c.recognition.onend(); await new Promise(r => setTimeout(r, 540));
  h.c.recognition.onend(); assert.equal(h.c.enabled, false);
  assert.match(h.states.at(-1)[1], /stopped repeatedly/i); h.c.stop();
});
test('permission and device errors stop without restarting', async () => {
  for (const error of ['not-allowed', 'service-not-allowed', 'audio-capture']) {
    const h = harness(); await h.c.enable(); const rec = h.c.recognition;
    rec.onerror({error}); assert.equal(h.c.enabled, false); assert.equal(rec.onend, null);
    assert.match(h.states.at(-1)[1], error === 'audio-capture' ? /microphone available/i : /permission denied/i); h.c.stop();
  }
});
test('available local model starts only after hands-free activation', async () => {
  let calls = 0; const h = modelHarness(async options => {
    calls++; assert.deepEqual(options, {langs:['en-US'], processLocally:true}); return 'available';
  }, async () => { throw new Error('must not install'); });
  assert.equal(calls, 0); await h.c.enable();
  assert.equal(calls, 1); assert.equal(h.c.enabled, true); assert.equal(h.c.recognition.processLocally, true); h.c.stop();
});
for (const availability of ['downloadable', 'downloading']) {
  test(availability + ' offers explicit installation without automatically downloading', async () => {
    let installs = 0; const h = modelHarness(async () => availability, async () => { installs++; return true; });
    await h.c.enable(); assert.equal(installs, 0); assert.equal(h.c.installOffered, true);
    assert.equal(h.c.state, 'MODEL_' + availability.toUpperCase()); assert.equal(h.c.enabled, false);
    assert.equal(h.c.recognition, undefined); h.c.stop();
  });
}
test('unavailable model does not offer installation or start recognition', async () => {
  const h = modelHarness(async () => 'unavailable', async () => true); await h.c.enable();
  assert.equal(h.c.installOffered, false); assert.equal(h.c.enabled, false); assert.match(h.states.at(-1)[1], /unavailable/);
});
test('installation success rechecks local availability and enables one listener', async () => {
  let checks = 0, installs = 0;
  const h = modelHarness(async options => {
    assert.deepEqual(options, {langs:['en-US'], processLocally:true}); return ++checks === 1 ? 'downloadable' : 'available';
  }, async options => { installs++; assert.deepEqual(options, {langs:['en-US']}); return true; });
  await h.c.enable(); await h.c.installModel();
  assert.equal(installs, 1); assert.equal(checks, 2); assert.equal(h.c.enabled, true);
  assert.equal(h.c.recognition.processLocally, true); assert.equal(h.c.state, 'STANDBY');
  assert.match(h.states.at(-1)[1], /installed/i); h.c.stop();
});
for (const outcome of ['false', 'unavailable', 'reject', 'not-ready', 'check-reject']) {
  test('installation ' + outcome + ' reports failure without enabling recognition', async () => {
    let checks = 0;
    const h = modelHarness(async () => {
      if (++checks === 1) return 'downloadable';
      if (outcome === 'check-reject') throw new Error('check failed');
      return outcome === 'not-ready' ? 'downloading' : 'available';
    }, async () => { if (outcome === 'reject') throw new Error('failed'); return outcome === 'unavailable' ? 'unavailable' : outcome !== 'false'; });
    await h.c.enable(); await h.c.installModel();
    assert.equal(h.c.state, 'INSTALL_FAILED'); assert.equal(h.c.enabled, false); assert.equal(h.c.recognition, undefined);
    assert.equal(h.c.installOffered, true); assert.equal(h.c.installing, false);
  });
}
test('missing install API explains limitation and keeps push-to-talk usable', async () => {
  const h = modelHarness(async () => 'downloadable'); await h.c.enable();
  assert.equal(h.c.installOffered, false); assert.match(h.states.at(-1)[1], /cannot install/i);
  await h.c.record(); assert.equal(h.c.state, 'RECORDING');
  h.c.capture(new Float32Array(4000).fill(0.1)); h.c.finish();
  assert.equal(h.sent.length, 1); assert.equal(h.sent[0].kind, 'audio'); h.c.stop();
});
test('failed availability check explains failure without starting recognition', async () => {
  const h = modelHarness(async () => { throw new Error('blocked'); }, async () => true);
  await h.c.enable(); assert.equal(h.c.enabled, false); assert.equal(h.c.installOffered, false);
  assert.match(h.states.at(-1)[1], /could not check/i);
});
test('repeated install and start clicks cannot launch concurrent installation or listeners', async () => {
  let resolve, installs = 0, checks = 0;
  const h = modelHarness(async () => ++checks === 1 ? 'downloadable' : 'available',
    () => { installs++; return new Promise(r => { resolve = r; }); });
  await h.c.enable(); const first = h.c.installModel();
  await h.c.installModel(); await h.c.enable(); assert.equal(installs, 1); assert.equal(checks, 1);
  resolve(true); await first; assert.equal(h.c.enabled, true); assert.equal(checks, 2); h.c.stop();
});
test('stopping during installation prevents its completion from starting a listener', async () => {
  let resolve; const h = modelHarness(async () => 'downloadable', () => new Promise(r => { resolve = r; }));
  await h.c.enable(); const pending = h.c.installModel(); h.c.stop(); resolve(true); await pending;
  assert.equal(h.c.enabled, false); assert.equal(h.c.recognition, undefined); assert.equal(h.c.state, 'IDLE');
});
test('a replacement controller cannot start a second installation while the first is pending', async () => {
  let resolve, calls = 0; const lock = {active:false};
  class SR { static async available() { return 'downloadable'; }
    static install() { calls++; return new Promise(r => { resolve = r; }); } }
  SR.prototype.processLocally = false;
  const first = harness({SR, installLock:lock}), second = harness({SR, installLock:lock});
  await first.c.enable(); const pending = first.c.installModel(); first.c.stop();
  await second.c.enable(); await second.c.installModel(); assert.equal(calls, 1);
  assert.match(second.states.at(-1)[1], /already in progress/i);
  resolve(false); await pending; assert.equal(lock.active, false); second.c.stop();
});
test('component exposes installation only after a hands-free request and explicit click', async () => {
  let installs = 0, finishInstall, checks = 0;
  class SR {
    static async available() { return ++checks === 1 ? 'downloadable' : 'available'; }
    static install() { installs++; return new Promise(resolve => { finishInstall = resolve; }); }
    start() {} abort() {}
  }
  SR.prototype.processLocally = false;
  const elements = [], handlers = {}, mic = {dataset:{}, setAttribute(){}};
  const makeElement = tag => ({tag, children:[], dataset:{}, setAttribute(){}, append(...items){this.children.push(...items);}, remove(){}});
  const doc = {hidden:false, body:{}, createElement(tag){const el = makeElement(tag); elements.push(el); return el;},
    querySelector(){return null;}, querySelectorAll(){return [];}, addEventListener(){}, removeEventListener(){}};
  const parent = {document:doc, webkitSpeechRecognition:SR, AudioContext:harness().env.AudioContext, postMessage(){}, clearInterval(){}};
  const window = {parent, frameElement:{isConnected:true}, addEventListener(name, fn){handlers[name] = fn;}};
  const sandbox = {window, document:{getElementById(){return mic;}}, navigator:{mediaDevices:{getUserMedia:async () => ({getTracks:() => [{stop(){}}]})}},
    MutationObserver:class {observe(){} disconnect(){}}, crypto:{randomUUID:() => 'id'}, setTimeout, clearTimeout, Audio:class {}};
  vm.runInNewContext(fs.readFileSync(require.resolve('./components/voice_capture/voice.js'), 'utf8'), sandbox);
  const listen = elements.find(el => el.textContent === 'Start hands-free');
  const install = elements.find(el => el.textContent === 'Install local English voice model');
  assert.equal(install.hidden, true); assert.equal(installs, 0);
  handlers.message({source:parent, data:{type:'streamlit:render', args:{scope:'one', hands_free_allowed:true}}});
  listen.onclick(); await new Promise(r => setImmediate(r));
  assert.equal(install.hidden, false); assert.equal(installs, 0);
  install.onclick(); install.onclick(); assert.equal(installs, 1); assert.equal(install.disabled, true);
  finishInstall(false); await new Promise(r => setImmediate(r));
  assert.equal(install.disabled, false); assert.equal(parent.__vaaniVoiceManager.enabled, false);
  parent.__vaaniVoiceManager.stop();
});
test('component enforces consent, text stop, hidden-tab stop and replacement cleanup', async () => {
  let starts = 0, aborts = 0; const listeners = {};
  class SR { start() { starts++; } abort() { aborts++; } }
  const doc = {hidden:false, body:{}, createElement(){return {dataset:{}, setAttribute(){}, append(){}, remove(){}};},
    querySelector(){return null;}, querySelectorAll(){return [];},
    addEventListener(name, fn){(listeners[name] ||= new Set()).add(fn);},
    removeEventListener(name, fn){listeners[name].delete(fn);}};
  const parent = {document:doc, SpeechRecognition:SR, AudioContext:harness().env.AudioContext, postMessage(){}, clearInterval(){}};
  function mount() {
    const handlers = {}, elements = [], mic = {dataset:{},setAttribute(){}};
    const create = doc.createElement; doc.createElement = function() { const el = create(); elements.push(el); return el; };
    const window = {parent, frameElement:{isConnected:true}, addEventListener(name, fn){handlers[name] = fn;}};
    const sandbox = {window, document:{getElementById(){return mic;}}, navigator:{mediaDevices:{getUserMedia:async () => ({getTracks:() => [{stop(){}}]})}},
      MutationObserver:class {observe(){} disconnect(){}}, crypto:{randomUUID:() => 'id'}, setTimeout, clearTimeout, Audio:class {}};
    vm.runInNewContext(fs.readFileSync(require.resolve('./components/voice_capture/voice.js'), 'utf8'), sandbox);
    doc.createElement = create;
    return {handlers, elements, render(consent) { handlers.message({source:parent, data:{type:'streamlit:render',
      args:{scope:'one', hands_free_allowed:true, recognition_mode:'browser_default', browser_consent:consent}}}); }};
  }
  const first = mount(); first.render(false);
  const firstStart = first.elements.find(el => el.textContent === 'Start hands-free');
  firstStart.onclick(); await new Promise(r => setImmediate(r)); assert.equal(starts, 0);
  first.render(true); firstStart.onclick(); await new Promise(r => setImmediate(r)); assert.equal(starts, 1);
  const replacement = mount(); assert.equal(aborts, 1); assert.equal(listeners.click.size, 1);
  replacement.render(true); const start = replacement.elements.find(el => el.textContent === 'Start hands-free');
  await new Promise(r => setImmediate(r)); assert.equal(starts, 2);
  for (const fn of listeners.click) fn({target:{closest:selector => selector.includes('send_button')}});
  await new Promise(r => setImmediate(r));
  assert.equal(parent.__vaaniVoiceManager.enabled, true); assert.equal(starts, 3);
  doc.hidden = true; for (const fn of listeners.visibilitychange) fn();
  assert.equal(parent.__vaaniVoiceManager.enabled, false); doc.hidden = false;
  await new Promise(r => setImmediate(r)); assert.equal(starts, 3);
  start.onclick(); await new Promise(r => setImmediate(r)); assert.equal(starts, 4);
  parent.__vaaniVoiceManager.dispose(); assert.equal(listeners.click.size, 0);
});
test('wake matching is bounded and handles punctuation', () => {
  assert.ok(isWake('Hey Vaani.')); assert.ok(isWake('hey, vani'));
  assert.ok(isWake('hey bani')); assert.ok(isWake('hello wani'));
  assert.ok(isWake('hi vaani')); assert.ok(isWake('hi vani'));
  assert.ok(isWake('hello vaani')); assert.ok(isWake('Vaani'));
  assert.ok(isWake('vani')); assert.ok(isWake('vaanishield'));
  assert.ok(isWake('वानी')); assert.ok(isWake('वाणी')); assert.ok(isWake('ವಾಣಿ'));
  assert.ok(isWake('हे वाणी')); assert.ok(isWake('ಹೇ ವಾಣಿ'));
  assert.equal(wakeCommand('हೇ ವಾಣಿ, ನನ್ನ ಬ್ಯಾಲೆನ್ಸ್ ತೋರಿಸಿ'), 'ನನ್ನ ಬ್ಯಾಲೆನ್ಸ್ ತೋರಿಸಿ');
  assert.equal(isWake('hey vanilla'), false); assert.equal(isWake('vanilla'), false);
});
test('WAV is mono 16 kHz PCM and resampled with a valid header', () => {
  const out = wav([new Float32Array(48000).fill(0.5)], 48000), view = new DataView(out.buffer);
  assert.equal(Buffer.from(out.subarray(0,4)).toString(),'RIFF');
  assert.equal(view.getUint32(24,true),16000); assert.equal(out.length,32044);
  assert.equal(view.getUint16(22,true),1); assert.equal(view.getInt16(44,true),16383);
});
test('consent, local-only availability and wake trigger submit once', async () => {
  const {c, sent} = harness(); assert.equal(c.enabled,false); assert.equal(c.recognition,undefined);
  await c.enable(); const rec = c.recognition;
  assert.equal(rec.processLocally,true); assert.equal(c.state,'STANDBY');
  rec.onresult({resultIndex:0,results:[[{transcript:'Hey Vaani'}]]});
  await new Promise(r => setTimeout(r, 600));
  assert.equal(sent.length,1); assert.equal(sent[0].kind,'wake'); assert.equal(rec.aborted,true);
  c.stop();
});
test('unsupported recognition never starts a remote fallback', async () => {
  const {c} = harness({SR:class {}}); await c.enable();
  assert.equal(c.state,'UNAVAILABLE'); assert.equal(c.enabled,false);
});
test('permission denied releases resources and stays stopped', async () => {
  const {c} = harness({getUserMedia:async () => { throw new Error('denied'); }}); await c.record(); assert.equal(c.state,'ERROR'); assert.equal(c.enabled,false);
});
test('mute while permission is pending stops the eventual stream', async () => {
  let resolve, stopped = false;
  const {c} = harness({getUserMedia:() => new Promise(r => { resolve = r; })});
  const p = c.record(); c.stop(); resolve({getTracks:() => [{stop:() => { stopped = true; }}]});
  await p; assert.equal(stopped,true); assert.equal(c.state,'IDLE');
});
test('silence auto-submits bounded audio exactly once', () => {
  const {c,sent} = harness(); c.state='RECORDING'; c.rate=16000; c.samples=0; c.speechMs=0; c.silenceMs=0; c.automatic=true;
  c.capture(new Float32Array(4000).fill(0.1)); c.capture(new Float32Array(18000)); c.finish();
  assert.equal(sent.length,1); assert.equal(sent[0].kind,'audio'); assert.equal(c.state,'PROCESSING');
  assert.equal(c.chunks.length,0);
});
test('a recording keeps one event identity and a later recording gets a new identity', async () => {
  const h = harness(); await h.c.record(); const firstId = h.c.recordingId;
  h.c.capture(new Float32Array(4000).fill(0.1)); h.c.finish(); h.c.finish();
  assert.equal(h.sent.length, 1); assert.equal(h.sent[0].id, firstId);
  await h.c.record(); h.c.capture(new Float32Array(4000).fill(0.1)); h.c.finish();
  assert.equal(h.sent.length, 2); assert.notEqual(h.sent[1].id, firstId); h.c.stop();
});
test('stopped and superseded responses cannot play; replay delivery is deduplicated', async () => {
  const h = harness(); h.c.send({kind:'wake'}); h.c.stop(); await h.c.response({id:'1',audio:'old'});
  assert.equal(h.plays(),0);
  h.c.send({kind:'audio'}); const p = h.c.response({id:'2',audio:'new'});
  assert.equal(h.plays(),1); await h.c.response({id:'2',audio:'new'}); assert.equal(h.plays(),1);
  h.c.stop(); await p; assert.equal(h.c.state,'IDLE');
});
test('recognition and microphone stay off during TTS and resume only after completion', async () => {
  const h = harness(); await h.c.enable(); const rec = h.c.recognition;
  h.c.send({kind:'audio'});
  const p = h.c.response({id:'1',audio:'tts'});
  assert.equal(rec.aborted, true); assert.equal(h.c.recognition, null);
  assert.equal(h.c.stream, null); assert.equal(h.c.state, 'SPEAKING');
  h.finishPlayback(); await p; await new Promise(r => setImmediate(r));
  assert.equal(h.c.state, 'STANDBY'); assert.ok(h.c.recognition); h.c.stop();
});

test('same-phrase wake variants greet once and never send recognized command text', async () => {
  for (const phrase of ['Hey Vaani, show my balance', 'HEY, VAANI! Show my balance', 'hey vani: show my balance']) {
    const h = harness(); await h.c.enable();
    h.c.captureWake(new Float32Array(4000).fill(0.1));
    const rec = h.c.recognition, event = {resultIndex:0,results:[[{transcript:phrase}]]};
    rec.onresult(event); rec.onresult(event);
    await new Promise(r => setTimeout(r, 600));
    assert.equal(h.sent.length, 1); assert.equal(h.sent[0].kind, 'wake');
    assert.equal('text' in h.sent[0], false); h.c.stop();
  }
});
test('later recognition results cannot bypass or duplicate the greeting', async () => {
  const h = harness(); await h.c.enable(); h.c.captureWake(new Float32Array(4000).fill(0.1));
  const rec = h.c.recognition;
  rec.onresult({resultIndex:0,results:[[{transcript:'Hey Vaani'}]]});
  rec.onresult({resultIndex:1,results:[[{transcript:'Hey Vaani'}],[{transcript:'show my balance'}]]});
  await new Promise(r => setTimeout(r, 600));
  assert.equal(h.sent.length, 1); assert.equal(h.sent[0].kind, 'wake'); h.c.stop();
});
test('wake microphone denial and recognition initialization failure are actionable', async () => {
  const denied = harness({getUserMedia:async () => { throw Object.assign(new Error(), {name:'NotAllowedError'}); }});
  await denied.c.enable(); assert.equal(denied.c.enabled, false); assert.match(denied.states.at(-1)[1], /permission denied/i);
  class Broken { static available = async () => 'available'; constructor() { throw new Error(); } }
  Broken.prototype.processLocally = false;
  const broken = harness({SR:Broken}); await broken.c.enable(); assert.equal(broken.c.enabled, false);
  assert.match(broken.states.at(-1)[1], /initialize/i);
});
test('stopping, restarting and a hidden tab cannot retain listeners or audio', async () => {
  let hidden = false; const h = harness({hidden:() => hidden});
  await h.c.enable(); const old = h.c.recognition; h.c.stop(); assert.equal(old.aborted, true);
  await h.c.enable(); assert.notEqual(h.c.recognition, old);
  h.c.captureWake(new Float32Array(100).fill(0.1)); hidden = true; h.c.stop();
  assert.equal(h.c.enabled, false); assert.equal(h.c.wakeChunks.length, 0); assert.equal(h.c.recognition, null);
});
test('cancel while buffered command is pending suppresses upload and stale playback', async () => {
  const h = harness(); await h.c.enable(); h.c.captureWake(new Float32Array(4000).fill(0.1));
  h.c.recognition.onresult({resultIndex:0,results:[[{transcript:'Hey Vaani, balance'}]]});
  h.c.stop(); await new Promise(r => setTimeout(r, 300));
  assert.equal(h.sent.length, 0); await h.c.response({id:'old',audio:'tts'}); assert.equal(h.plays(), 0);
});
test('after normal voice playback unsolicited audio cannot start a second command', async () => {
  const h = harness(); await h.c.enable(); h.c.send({kind:'audio'});
  let captured=0; h.c.record=async () => { captured++; };
  const p=h.c.response({id:'1',audio:'tts'}); h.finishPlayback(); await p;
  await new Promise(r => setImmediate(r)); assert.equal(captured,0);
  assert.equal(h.c.state, 'STANDBY');
  h.c.send({kind:'audio'}); await h.c.response({id:'2',error:true});
  assert.equal(h.c.state,'ERROR'); assert.equal(captured,0); h.c.stop();
});
test('voice chat listens again after every spoken answer, with or without Hey Vaani', async () => {
  for (const wake of [true, false]) {
    const h = harness(); if (wake) await h.c.enable();
    h.c.conversational = true; h.c.send({kind:'audio'});
    const recorded = []; h.c.record = async automatic => { recorded.push(automatic); };
    const p = h.c.response({id:'1', audio:'tts'}); h.finishPlayback(); await p;
    assert.deepEqual(recorded, [true], 'the next question is captured automatically (ends on silence)');
    h.c.stop();
  }
});
test('voice chat that hears nothing for 10 seconds pauses instead of recording forever', async () => {
  const h = harness(); h.c.conversational = true; await h.c.record(true);
  for (let i = 0; i < 11; i++) h.c.capture(new Float32Array(16000));
  assert.equal(h.sent.length, 0); assert.equal(h.c.state, 'IDLE'); assert.match(h.states.at(-1)[1], /voice chat paused/i);
});
test('voice chat waits for a two-second pause, so thinking mid-question is not the end', async () => {
  const h = harness(); h.c.conversational = true; await h.c.record(true);
  h.c.capture(new Float32Array(8000).fill(0.005));           // the mic measures a quiet room first
  h.c.capture(new Float32Array(8000).fill(0.1));             // 0.5 s of speech
  for (let i = 0; i < 3; i++) h.c.capture(new Float32Array(8000));   // a 1.5 s pause
  assert.equal(h.sent.length, 0, 'a 1.5 s pause does not send the question');
  h.c.capture(new Float32Array(8000).fill(0.1));
  for (let i = 0; i < 5; i++) h.c.capture(new Float32Array(8000));   // 2.5 s of silence
  assert.equal(h.sent.length, 1); assert.equal(h.sent[0].hands_free, true); h.c.stop();
});
test('voice chat never sends steady room noise as a question, and pauses after a few empty tries', async () => {
  const h = harness(); h.c.conversational = true; await h.c.record(true);
  for (let i = 0; i < 40; i++) h.c.capture(new Float32Array(4096).fill(i % 2 ? 0.03 : 0.035));   // ~10 s of fan noise
  assert.equal(h.sent.length, 0, 'noise is not speech');
  assert.match(h.states.at(-1)[1], /voice chat paused/i);
  const h2 = harness(); h2.c.conversational = true; h2.c.send({kind:'audio'});
  const recorded = []; h2.c.record = async automatic => { recorded.push(automatic); };
  for (let i = 0; i < 3; i++) { h2.c.pendingKind = 'audio'; h2.c.pending = String(i + 10); await h2.c.response({id:String(i + 10), error:true, no_speech:true}); }
  assert.deepEqual(recorded, [true, true], 'listens again twice after the server heard no speech');
  assert.match(h2.states.at(-1)[1], /voice chat paused/i, 'then pauses instead of looping');
});
test('voice chat still hears a short answer after the room check', async () => {
  const h = harness(); h.c.conversational = true; await h.c.record(true);
  for (let i = 0; i < 2; i++) h.c.capture(new Float32Array(4096).fill(0.01));
  for (let i = 0; i < 2; i++) h.c.capture(new Float32Array(4096).fill(0.12));   // "No" (~0.5 s)
  for (let i = 0; i < 8; i++) h.c.capture(new Float32Array(4096).fill(0.01));
  assert.equal(h.sent.length, 1); assert.equal(h.sent[0].hands_free, true); h.c.stop();
});
test('voice chat learns how loud the customer speaks and ignores quieter voices nearby', async () => {
  const h = harness(); h.c.conversational = true;
  h.c.record = h.c.constructor.prototype.record.bind(h.c);
  await h.c.record(true);
  for (let i = 0; i < 2; i++) h.c.capture(new Float32Array(4096).fill(0.01));
  for (let i = 0; i < 4; i++) h.c.capture(new Float32Array(4096).fill(0.15));   // the customer, close to the mic
  for (let i = 0; i < 8; i++) h.c.capture(new Float32Array(4096).fill(0.01));
  assert.equal(h.sent.length, 1);
  const recorded = []; const realRecord = h.c.record; h.c.record = async automatic => { recorded.push(automatic); };
  const p = h.c.response({id:h.sent[0].id, audio:'answer'}); h.finishPlayback(); await p;
  assert.ok(Math.abs(h.c.userLevel - 0.15) < 0.001, 'learned the customer level');
  h.c.record = realRecord; await h.c.record(true);
  for (let i = 0; i < 2; i++) h.c.capture(new Float32Array(4096).fill(0.01));
  for (let i = 0; i < 40; i++) h.c.capture(new Float32Array(4096).fill(i % 3 ? 0.045 : 0.01));   // a phone call across the room
  assert.equal(h.sent.length, 1, 'a quieter voice nearby is not sent as a question');
  h.c.stop();
});
test('voice chat records without automatic gain; push-to-talk keeps the browser default', async () => {
  const asked = [];
  const h = harness({getUserMedia:async constraints => { asked.push(constraints.audio); return {getTracks:() => [{stop(){}}]}; }});
  h.c.conversational = true; await h.c.record(true); h.c.stop();
  assert.equal(asked[0].autoGainControl, false, 'voice chat: a far voice stays quiet');
  await h.c.record(false); h.c.stop();
  assert.equal(asked[1].autoGainControl, undefined, 'push-to-talk unchanged');
});
test('one quieter voice that slipped through barely lowers the learned level', async () => {
  const h = harness(); h.c.conversational = true;
  h.c.record = h.c.constructor.prototype.record.bind(h.c);
  const realRecord = h.c.record;
  const turn = async (level, id) => {
    h.c.record = realRecord; await h.c.record(true);
    for (let i = 0; i < 2; i++) h.c.capture(new Float32Array(4096).fill(0.005));
    for (let i = 0; i < 4; i++) h.c.capture(new Float32Array(4096).fill(level));
    for (let i = 0; i < 8; i++) h.c.capture(new Float32Array(4096).fill(0.005));
    h.c.record = async () => {};
    const p = h.c.response({id:h.sent.at(-1).id, audio:'answer'}); h.finishPlayback(); await p;
  };
  await turn(0.15, 'a');
  assert.ok(Math.abs(h.c.userLevel - 0.15) < 0.001);
  await turn(0.07, 'b');
  assert.ok(h.c.userLevel > 0.14, `level stays near the customer's (${h.c.userLevel})`);
  h.c.stop();
});
async function speakingInVoiceChat() {
  const h = harness(); h.c.conversational = true; h.c.send({kind:'audio'});
  const p = h.c.response({id:'1', audio:'tts'});
  for (let i = 0; i < 5 && !h.c.monitoring; i++) await new Promise(r => setImmediate(r));
  assert.equal(h.c.state, 'SPEAKING'); assert.equal(h.c.monitoring, true, 'the mic listens while Vaani speaks');
  return {h, p};
}
test('voice chat: talking over Vaani stops her and records the new question', async () => {
  const {h, p} = await speakingInVoiceChat(); const stopsBefore = h.stops();
  for (let i = 0; i < 3; i++) h.c.monitor(new Float32Array(4096).fill(0.02));   // her echo in the mic
  for (let i = 0; i < 2; i++) h.c.monitor(new Float32Array(4096).fill(0.3));    // the customer talks
  await p;
  assert.equal(h.stops(), stopsBefore + 1, 'playback stops'); assert.equal(h.c.state, 'RECORDING');
  assert.ok(h.c.samples >= 4096 * 2, 'the words already spoken are kept');
  for (let i = 0; i < 9; i++) h.c.capture(new Float32Array(4096));
  assert.equal(h.sent.length, 2); assert.equal(h.sent[1].kind, 'audio'); assert.equal(h.sent[1].hands_free, true);
  assert.ok(h.traces.some(t => t.stage === 'voice_chat_barge_in')); h.c.stop();
});
test("voice chat: Vaani's own echo does not interrupt her, and the mic is freed when she finishes", async () => {
  const {h, p} = await speakingInVoiceChat(); const recorded = [];
  h.c.record = async automatic => { recorded.push(automatic); };
  for (let i = 0; i < 12; i++) h.c.monitor(new Float32Array(4096).fill(i % 2 ? 0.08 : 0.06));
  assert.equal(h.c.state, 'SPEAKING', 'steady echo is not mistaken for the customer');
  h.finishPlayback(); await p;
  assert.equal(h.c.monitoring, false); assert.equal(h.c.stream, null); assert.deepEqual(recorded, [true]); h.c.stop();
});
function duckingHarness() {
  const log = []; let finishResumed = null;
  const h = harness({
    duckPlayback:() => { log.push('duck'); return true; },
    unduckPlayback:() => { log.push('unduck'); return new Promise(r => { finishResumed = r; }); },
  });
  return {h, log, finishResumed:() => finishResumed()};
}
async function bargeWithDucking() {
  const d = duckingHarness(); d.h.c.conversational = true; d.h.c.send({kind:'audio'});
  d.h.c.response({id:'1', audio:'tts'});
  for (let i = 0; i < 5 && !d.h.c.monitoring; i++) await new Promise(r => setImmediate(r));
  for (let i = 0; i < 3; i++) d.h.c.monitor(new Float32Array(4096).fill(0.02));
  for (let i = 0; i < 2; i++) d.h.c.monitor(new Float32Array(4096).fill(0.3));
  for (let i = 0; i < 9; i++) d.h.c.capture(new Float32Array(4096));
  return d;
}
test('voice chat: a noise that interrupts only pauses Vaani, and she carries on when it was not you', async () => {
  const d = await bargeWithDucking(); const stopsBefore = d.h.stops();
  assert.deepEqual(d.log, ['duck']); assert.equal(d.h.sent.length, 2, 'the clip is still checked by the server');
  const recorded = []; d.h.c.record = async automatic => { recorded.push(automatic); };
  const p = d.h.c.response({id:d.h.sent[1].id, error:true, no_speech:true, message:'Listening…'});
  for (let i = 0; i < 5 && !d.h.c.monitoring; i++) await new Promise(r => setImmediate(r));
  assert.deepEqual(d.log, ['duck', 'unduck']); assert.equal(d.h.c.state, 'SPEAKING');
  assert.equal(d.h.stops(), stopsBefore, 'her answer was not stopped');
  assert.equal(d.h.c.monitoring, true, 'she can still be interrupted');
  assert.ok(d.h.traces.some(t => t.stage === 'voice_chat_barge_in_ignored'));
  d.finishResumed(); await p;
  assert.deepEqual(recorded, [true], 'after her answer voice chat listens again'); d.h.c.stop();
});
test('voice chat: when it really was you, the old answer stops and the new one plays', async () => {
  const d = await bargeWithDucking(); const stopsBefore = d.h.stops();
  const p = d.h.c.response({id:d.h.sent[1].id, audio:'tts2'});
  await new Promise(r => setImmediate(r));
  assert.ok(d.h.stops() > stopsBefore); assert.ok(!d.log.includes('unduck')); assert.equal(d.h.plays(), 2);
  d.h.finishPlayback(); await p; d.h.c.stop();
});
test('voice chat: the real player goes silent on interruption, resumes just before the cut for noise, and stays stopped for you', async () => {
  class FakeAudio {
    constructor(src) { this.src = src; this.paused = true; this.ended = false; this.currentTime = 0; this.plays = 0; this.on = {}; FakeAudio.all.push(this); }
    play() { this.paused = false; this.plays++; return Promise.resolve(); }
    pause() { if (this.paused) return; this.paused = true; if (this.onpause) this.onpause(); this.fire('pause'); }
    end() { this.ended = true; this.paused = true; if (this.onended) this.onended(); this.fire('ended'); }
    addEventListener(n, fn) { (this.on[n] ||= []).push(fn); }
    fire(n) { const fns = this.on[n] || []; this.on[n] = []; fns.forEach(fn => fn({type:n})); }
  }
  FakeAudio.all = [];
  const element = () => ({dataset:{}, isConnected:false, hidden:false, setAttribute(){},
    append(...items){for (const item of items) item.isConnected = true;}, remove(){this.isConnected = false;}});
  const doc = {hidden:false, body:{}, createElement(){return element();},
    querySelector(s){return s === '.st-key-hands-free-control' || s === '#vaani-manual-mic' ? element() : null;},
    querySelectorAll(){return [];}, addEventListener(){}, removeEventListener(){}};
  const parent = {document:doc, SpeechRecognition:class { start(){} abort(){} }, AudioContext:harness().env.AudioContext,
    localStorage:{getItem:() => null, setItem(){}}, postMessage(){}};
  const handlers = {};
  const sandbox = {window:{parent, frameElement:{isConnected:true}, addEventListener(n,fn){handlers[n]=fn;}},
    document:{getElementById:element}, navigator:{permissions:{query:async () => ({state:'granted'})},
      mediaDevices:{getUserMedia:async () => ({getTracks:() => [{stop(){}}]})}},
    MutationObserver:class {observe(){} disconnect(){}}, crypto:{randomUUID:() => 'one'}, setTimeout, clearTimeout, Audio:FakeAudio};
  vm.runInNewContext(fs.readFileSync(require.resolve('./components/voice_capture/voice.js'), 'utf8'), sandbox);
  handlers.message({source:parent, data:{type:'streamlit:render', args:{external:true, scope:'s', preference_key:'k',
    recognition_mode:'browser_default', browser_consent:true, hands_free_allowed:true, auto_listen_setting:false,
    auto_listen_epoch:0, close_epoch:0, conversation_id:''}}});
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));   // let the mount settle first
  const env = parent.__vaaniVoiceManager.env;
  let finished = false;
  env.play('dHRz', 'audio/wav').then(() => { finished = true; });
  const el = FakeAudio.all.at(-1); el.currentTime = 4;
  assert.equal(env.duckPlayback(), true);
  assert.equal(el.paused, true, 'Vaani is silent while the clip is checked');
  await new Promise(r => setImmediate(r)); assert.equal(finished, false, 'the held answer is not over');
  const resumed = env.unduckPlayback();
  assert.ok(resumed); assert.equal(el.paused, false); assert.equal(el.plays, 2);
  assert.ok(Math.abs(el.currentTime - 3.4) < 1e-9, 'she picks up just before where she stopped');
  el.end(); await resumed; await new Promise(r => setImmediate(r)); assert.equal(finished, true);
  // Second answer: this time it was the customer, so it stays stopped.
  let done2 = false;
  env.play('dHRz', 'audio/wav').then(() => { done2 = true; });
  const el2 = FakeAudio.all.at(-1);
  env.duckPlayback(); env.stopPlayback(); await new Promise(r => setImmediate(r));
  assert.equal(el2.paused, true); assert.equal(el2.plays, 1); assert.equal(done2, true);
  assert.equal(env.unduckPlayback(), null, 'nothing left to resume');
  parent.__vaaniVoiceManager.dispose && parent.__vaaniVoiceManager.dispose();
});
test('voice chat: after ignoring a background sound the status says so', async () => {
  const h = harness(); h.c.conversational = true; h.c.record = async () => {};
  h.c.noSpeech(); assert.equal(h.c.ignoredSound, true);
  h.c.send({kind:'audio'}); h.c.automatic = true;
  await h.c.response({id:h.sent[0].id, text:'ok'}); assert.equal(h.c.ignoredSound, false); h.c.stop();
});
test('push-to-talk answers do not listen for barge-in', async () => {
  const h = harness(); await h.c.record(); h.c.capture(new Float32Array(4000).fill(0.1)); h.c.finish();
  const p = h.c.response({id:h.sent[0].id, audio:'tts'}); await new Promise(r => setImmediate(r));
  assert.ok(!h.c.monitoring); h.finishPlayback(); await p; h.c.stop();
});
test('wake-only greeting still starts a command capture', async () => {
  const h = harness(); await h.c.enable(); h.c.send({kind:'wake'});
  let captured=0; h.c.record=async automatic => { assert.equal(automatic,true); captured++; };
  const p=h.c.response({id:'1',audio:'tts'}); h.finishPlayback(); await p;
  assert.equal(captured,1); h.c.stop();
});
test('push-to-talk answer returns to standby; a new manual recording still works', async () => {
  const h = harness(); await h.c.enable(); await h.c.record();
  h.c.capture(new Float32Array(4000).fill(0.1)); h.c.finish(); h.c.finish();
  const p=h.c.response({id:h.sent[0].id,audio:'tts'}); h.finishPlayback(); await p;
  await new Promise(r => setImmediate(r));
  h.c.capture(new Float32Array(4000).fill(0.1)); h.c.capture(new Float32Array(18000));
  assert.equal(h.sent.length,1); assert.equal(h.c.state,'STANDBY');
  await h.c.record(); h.c.capture(new Float32Array(4000).fill(0.1)); h.c.finish();
  assert.equal(h.sent.length,2); assert.notEqual(h.sent[0].id,h.sent[1].id); h.c.stop();
});
test('response completion starts only one wake recognizer while microphone permission is pending', async () => {
  let starts = 0, resolveMic;
  class SR { static available=async () => 'available'; start(){ starts++; } abort(){} }
  SR.prototype.processLocally = false;
  const h = harness({SR}); await h.c.enable(); h.c.interrupt();
  h.env.getUserMedia = () => new Promise(resolve => { resolveMic = resolve; });
  h.c.send({kind:'audio'}); const p=h.c.response({id:'1',audio:'tts'});
  assert.equal(resolveMic, undefined);
  h.finishPlayback(); await p;
  resolveMic({getTracks:() => [{stop(){}}]}); await new Promise(r => setImmediate(r));
  assert.equal(starts,2); assert.ok(h.c.recognition); assert.equal(h.c.state,'STANDBY'); h.c.stop();
});

test('interim and final results use en-IN and never emit duplicate wake or command events', async () => {
  const h = harness(); await h.c.enable('browser_default', true);
  const rec = h.c.recognition;
  assert.equal(rec.lang, 'en-IN'); assert.equal(rec.continuous, true); assert.equal(rec.interimResults, true);
  const interim = Object.assign([{transcript:'hey vaani'}], {isFinal:false});
  const final = Object.assign([{transcript:'Hey Vaani.'}], {isFinal:true});
  rec.onresult({resultIndex:0, results:[interim]});
  rec.onresult({resultIndex:0, results:[final]});
  await new Promise(r => setTimeout(r, 600));
  assert.equal(h.sent.length, 1); assert.equal(h.sent[0].kind, 'wake');
  const stages = h.traces.map(t => t.stage);
  assert.equal(stages.filter(s => s === 'wake_phrase_detected').length, 1);
  assert.ok(stages.includes('duplicate_event_rejected'));
  h.c.stop();
});
test('normal silence no-speech ends restart standby repeatedly without hitting quickEnds stop', async () => {
  const h = harness(); await h.c.enable('browser_default', true);
  for (let i = 0; i < 4; i++) {
    const rec = h.c.recognition;
    assert.ok(rec);
    rec.onerror({error:'no-speech'});
    rec.onend();
    await new Promise(r => setTimeout(r, 540));
    assert.equal(h.c.enabled, true);
    assert.equal(h.c.state, 'STANDBY');
  }
  h.c.stop();
});
test('privacy-safe diagnostics distinguish duplicate callback from two separate recordings', async () => {
  const h = harness();
  await h.c.record(false);
  const firstId = h.c.recordingId;
  h.c.capture(new Float32Array(4000).fill(0.1));
  h.c.finish();
  h.c.finish(); // duplicate finish on first recording
  const playPromise = h.c.response({id:firstId, audio:'tts'});
  h.finishPlayback();
  await playPromise;
  await h.c.response({id:firstId, audio:'tts'}); // duplicate response delivery
  await h.c.record(false);
  const secondId = h.c.recordingId;
  h.c.capture(new Float32Array(4000).fill(0.1));
  h.c.finish();
  assert.notEqual(firstId, secondId);
  assert.equal(h.sent.length, 2);
  const stagesForFirst = h.traces.filter(t => t.event_id === firstId).map(t => t.stage);
  assert.deepEqual(stagesForFirst, [
    'push_to_talk_recording_started',
    'push_to_talk_recording_stopped',
    'audio_event_created',
    'component_event_sent',
    'duplicate_event_rejected',
    'response_received',
    'response_playback_started',
    'response_playback_completed',
    'duplicate_event_rejected',
  ]);
  const stagesForSecond = h.traces.filter(t => t.event_id === secondId).map(t => t.stage);
  assert.deepEqual(stagesForSecond, [
    'push_to_talk_recording_started',
    'push_to_talk_recording_stopped',
    'audio_event_created',
    'component_event_sent',
  ]);
  for (const entry of h.traces) {
    assert.equal('transcript' in entry, false);
    assert.equal('audio' in entry, false);
  }
  h.c.stop();
});

test('external automatic wake-word starts on load when permitted, survives rerenders and panel close, isolates customer prefs, and cleans up on logout', async () => {
  let starts = 0, stoppedTracks = 0, observer;
  const listeners = {}, storage = new Map(), handlers = {}, sentMessages = [];
  const element = () => ({dataset:{}, isConnected:false, hidden:false, setAttribute(){},
    append(...items){for (const item of items) item.isConnected = true;}, remove(){this.isConnected = false;}});
  const externalHost = element(), micHost = element(), elements = [];
  const doc = {hidden:false, body:{}, createElement(){const el=element(); elements.push(el); return el;},
    querySelector(s){return s === '.st-key-hands-free-control' ? externalHost : s === '#vaani-manual-mic' ? micHost : null;},
    querySelectorAll(){return [];}, addEventListener(n,fn){(listeners[n] ||= new Set()).add(fn);},
    removeEventListener(n,fn){listeners[n].delete(fn);}};
  class SR { start(){starts++;} abort(){} }
  const perm = {state:'granted', onchange:null};
  const parent = {document:doc, SpeechRecognition:SR, AudioContext:harness().env.AudioContext,
    localStorage:{getItem:k => storage.get(k), setItem:(k,v) => storage.set(k,v)},
    postMessage(msg){sentMessages.push(msg);}};
  const frame = {isConnected:true};
  const sandbox = {window:{parent, frameElement:frame, addEventListener(n,fn){handlers[n]=fn;}},
    document:{getElementById:element}, navigator:{permissions:{query:async () => perm},
      mediaDevices:{getUserMedia:async () => ({getTracks:() => [{stop(){stoppedTracks++;}}]})}},
    MutationObserver:class {constructor(fn){observer=fn;} observe(){} disconnect(){}},
    crypto:{randomUUID:() => 'one'}, setTimeout, clearTimeout, Audio:class {}};
  vm.runInNewContext(fs.readFileSync(require.resolve('./components/voice_capture/voice.js'), 'utf8'), sandbox);
  const args = {external:true, scope:'auth-one', preference_key:'customer-one', recognition_mode:'browser_default',
    browser_consent:true, hands_free_allowed:true, auto_listen_setting:true, auto_listen_epoch:0, close_epoch:0, conversation_id:''};
  const render = () => handlers.message({source:parent, data:{type:'streamlit:render', args:{...args}}});
  render(); await new Promise(r => setImmediate(r));
  // Legacy "Hands-free OFF" button is gone; listening starts automatically without opening Vaani AI.
  assert.equal(elements.some(el => el.textContent === 'Hands-free OFF'), false);
  const statusLabel = elements.find(el => el.className === 'vaani-voice-label');
  const prefSwitch = elements.find(el => el.className === 'vaani-voice-pref');
  const manager = parent.__vaaniVoiceManager;
  assert.equal(starts, 1); assert.equal(manager.enabled, true); assert.equal(manager.state, 'STANDBY');
  assert.equal(statusLabel.textContent, 'Hey Vaani: Listening');
  assert.equal(prefSwitch.hidden, false); assert.equal(prefSwitch.textContent, 'Pause');
  // Rerenders never start duplicate recognizers.
  render(); render(); await new Promise(r => setImmediate(r)); assert.equal(starts, 1);
  // Active TTS playback suspends wake recognition and stream cleanly, then resumes standby.
  const nativeAudio = {tagName:'AUDIO', closest:() => true};
  for (const fn of listeners.play) fn({target:nativeAudio});
  assert.equal(manager.recognition, null); assert.equal(manager.stream, null);
  for (const fn of listeners.ended) fn({target:nativeAudio});
  await new Promise(r => setImmediate(r)); assert.equal(manager.state, 'STANDBY');
  await manager.record(); assert.equal(manager.recognition, null); assert.equal(manager.state, 'RECORDING');
  // Panel close rerender keeps standby alive.
  args.close_epoch++; render(); await new Promise(r => setImmediate(r));
  assert.equal(manager.state, 'STANDBY'); assert.equal(manager.enabled, true);
  // Pausing saves per-customer opt-out and notifies Streamlit without opening Vaani AI.
  prefSwitch.onclick(); assert.equal(manager.enabled, false); assert.equal(manager.stream, null);
  assert.equal(manager.state, 'PAUSED'); assert.equal(statusLabel.textContent, 'Paused');
  assert.equal(prefSwitch.textContent, 'Enable Hey Vaani');
  assert.equal(storage.get('vaani-hands-free:customer-one'), 'false');
  const prefEvent = sentMessages.filter(m => m.type === 'streamlit:setComponentValue').at(-1);
  assert.equal(prefEvent.value.kind, 'preference');
  assert.equal(prefEvent.value.enabled, false);
  // A reloaded session for the same opted-out customer respects their disabled preference.
  args.scope = 'auth-two'; render(); await new Promise(r => setImmediate(r));
  assert.equal(manager.enabled, false); assert.equal(manager.state, 'PAUSED');
  // Re-enabling starts wake listening and saves opt-in.
  prefSwitch.onclick(); await new Promise(r => setImmediate(r));
  assert.equal(manager.enabled, true); assert.equal(manager.state, 'STANDBY');
  assert.equal(storage.get('vaani-hands-free:customer-one'), 'true');
  // Pause customer-one again, then verify customer-two never inherits customer-one's opt-out.
  prefSwitch.onclick(); assert.equal(manager.enabled, false);
  args.scope = 'auth-three'; args.preference_key = 'customer-two'; render();
  await new Promise(r => setImmediate(r));
  assert.equal(manager.enabled, true); assert.equal(manager.state, 'STANDBY');
  assert.equal(statusLabel.textContent, 'Hey Vaani: Listening');
  frame.isConnected = false; observer(); assert.equal(parent.__vaaniVoiceManager, undefined);
  assert.ok(stoppedTracks >= 3); assert.equal(listeners.click.size, 0);
  assert.equal(listeners.visibilitychange.size, 0); assert.equal(listeners.pointerdown.size, 0);
});

test('two complete wake cycles greet and capture once each, with standby between answers', async () => {
  const h=harness(); await h.c.enable('browser_default',true);
  for (let cycle=0;cycle<2;cycle++) {
    const rec=h.c.recognition, event={resultIndex:0,results:[[{transcript:'Hey Vaani'}]]};
    rec.onresult(event); rec.onresult(event); await new Promise(r=>setTimeout(r,600));
    const greeting=h.sent.at(-1); assert.equal(greeting.kind,'wake');
    const p=h.c.response({id:greeting.id,audio:'greeting'});
    assert.equal(h.c.recognition,null); h.finishPlayback(); await p; await new Promise(r=>setImmediate(r));
    assert.equal(h.c.state,'RECORDING'); assert.equal(h.c.recognition,null);
    h.c.capture(new Float32Array(4000).fill(0.1)); h.c.capture(new Float32Array(18000)); h.c.finish();
    const question=h.sent.at(-1); assert.equal(question.kind,'audio'); assert.equal(question.hands_free,true);
    const answer=h.c.response({id:question.id,audio:'answer'}); h.finishPlayback(); await answer;
    await new Promise(r=>setImmediate(r)); assert.equal(h.c.state,'STANDBY');
    assert.equal(h.sent.length,(cycle+1)*2);
  }
  h.c.stop();
});

test('external wake-word handles prompt permission, perm.onchange, tab visibility pause/resume, and sidebar preference epoch', async () => {
  let starts = 0, stoppedTracks = 0, observer;
  const listeners = {}, storage = new Map(), handlers = {};
  const element = () => ({dataset:{}, isConnected:false, hidden:false, setAttribute(){},
    append(...items){for (const item of items) item.isConnected = true;}, remove(){this.isConnected = false;}});
  const wakeHost = element(), micHost = element(), elements = [];
  const doc = {hidden:false, body:{}, createElement(){const el=element(); elements.push(el); return el;},
    querySelector(s){return s === '.st-key-vaani-wake-host' ? wakeHost : s === '#vaani-manual-mic' ? micHost : null;},
    querySelectorAll(){return [];}, addEventListener(n,fn){(listeners[n] ||= new Set()).add(fn);},
    removeEventListener(n,fn){listeners[n].delete(fn);}};
  class SR { start(){starts++;} abort(){} }
  const perm = {state:'prompt', onchange:null};
  const parent = {document:doc, SpeechRecognition:SR, AudioContext:harness().env.AudioContext,
    localStorage:{getItem:k => storage.get(k), setItem:(k,v) => storage.set(k,v)}, postMessage(){}};
  const frame = {isConnected:true};
  const sandbox = {window:{parent, frameElement:frame, addEventListener(n,fn){handlers[n]=fn;}},
    document:{getElementById:element}, navigator:{permissions:{query:async () => perm},
      mediaDevices:{getUserMedia:async () => ({getTracks:() => [{stop(){stoppedTracks++;}}]})}},
    MutationObserver:class {constructor(fn){observer=fn;} observe(){} disconnect(){}},
    crypto:{randomUUID:() => 'two'}, setTimeout, clearTimeout, Audio:class {}};
  vm.runInNewContext(fs.readFileSync(require.resolve('./components/voice_capture/voice.js'), 'utf8'), sandbox);
  const args = {external:true, scope:'auth-prompt', preference_key:'customer-prompt', recognition_mode:'browser_default',
    browser_consent:true, hands_free_allowed:true, auto_listen_setting:true, auto_listen_epoch:0, close_epoch:0, conversation_id:''};
  const render = () => handlers.message({source:parent, data:{type:'streamlit:render', args:{...args}}});
  render(); await new Promise(r => setImmediate(r));
  const statusLabel = elements.find(el => el.className === 'vaani-voice-label');
  const allowMic = elements.find(el => el.textContent === 'Allow microphone');
  const manager = parent.__vaaniVoiceManager;
  // Never claim mic is active when permission is prompt; offer Allow microphone CTA instead.
  assert.equal(starts, 0); assert.equal(manager.enabled, false);
  assert.equal(manager.state, 'PERMISSION_REQUIRED');
  assert.equal(statusLabel.textContent, 'Microphone permission required');
  assert.equal(allowMic.hidden, false);
  // Once browser permission flips to granted, wake listening starts automatically without reload.
  perm.state = 'granted'; perm.onchange(); await new Promise(r => setImmediate(r));
  assert.equal(starts, 1); assert.equal(manager.enabled, true); assert.equal(manager.state, 'STANDBY');
  assert.equal(statusLabel.textContent, 'Hey Vaani: Listening'); assert.equal(allowMic.hidden, true);
  // Hiding the tab stops recognition & mic and shows Paused; returning auto-resumes Standby.
  doc.hidden = true;
  for (const fn of listeners.visibilitychange) fn();
  assert.equal(manager.state, 'PAUSED'); assert.equal(statusLabel.textContent, 'Paused');
  assert.equal(manager.stream, null); assert.ok(stoppedTracks >= 1);
  doc.hidden = false;
  for (const fn of listeners.visibilitychange) fn();
  await new Promise(r => setImmediate(r));
  assert.equal(starts, 2); assert.equal(manager.state, 'STANDBY');
  assert.equal(statusLabel.textContent, 'Hey Vaani: Listening');
  // Sidebar toggle updates sync via auto_listen_epoch.
  args.auto_listen_setting = false; args.auto_listen_epoch = 1; render();
  assert.equal(manager.enabled, false); assert.equal(manager.state, 'PAUSED');
  args.auto_listen_setting = true; args.auto_listen_epoch = 2; render();
  await new Promise(r => setImmediate(r));
  assert.equal(starts, 3); assert.equal(manager.enabled, true); assert.equal(manager.state, 'STANDBY');
  frame.isConnected = false; observer();
});

test('autoplay NotAllowedError during wake greeting continues to command recording and exposes Play audio replay', async () => {
  let starts = 0, observer, lastAudio = null, allowPlay = false;
  const listeners = {}, storage = new Map(), handlers = {}, sentMessages = [];
  const element = () => ({dataset:{}, isConnected:false, hidden:false, setAttribute(){},
    append(...items){for (const item of items) item.isConnected = true;}, remove(){this.isConnected = false;}});
  const wakeHost = element(), micHost = element(), elements = [];
  const doc = {hidden:false, body:{}, createElement(){const el=element(); elements.push(el); return el;},
    querySelector(s){return s === '.st-key-vaani-wake-host' ? wakeHost : s === '#vaani-manual-mic' ? micHost : null;},
    querySelectorAll(){return [];}, addEventListener(n,fn){(listeners[n] ||= new Set()).add(fn);},
    removeEventListener(n,fn){listeners[n].delete(fn);}};
  class SR { start(){starts++;} abort(){} }
  class MockAudio {
    constructor(src){ this.src = src; this.preload = 'auto'; lastAudio = this; }
    async play(){
      if (!allowPlay) { const err = new Error('play() blocked without gesture'); err.name = 'NotAllowedError'; throw err; }
    }
    pause(){}
  }
  const perm = {state:'granted', onchange:null};
  let seq = 0;
  const parent = {document:doc, SpeechRecognition:SR, AudioContext:harness().env.AudioContext,
    localStorage:{getItem:k => storage.get(k), setItem:(k,v) => storage.set(k,v)},
    postMessage(msg){sentMessages.push(msg);}};
  const frame = {isConnected:true};
  const sandbox = {window:{parent, frameElement:frame, addEventListener(n,fn){handlers[n]=fn;}},
    document:{getElementById:element}, navigator:{permissions:{query:async () => perm},
      mediaDevices:{getUserMedia:async () => ({getTracks:() => [{stop(){}}]})}},
    MutationObserver:class {constructor(fn){observer=fn;} observe(){} disconnect(){}},
    crypto:{randomUUID:() => 'wake-' + (++seq)}, setTimeout, clearTimeout, Audio:MockAudio};
  vm.runInNewContext(fs.readFileSync(require.resolve('./components/voice_capture/voice.js'), 'utf8'), sandbox);
  const args = {external:true, scope:'auth-autoplay', preference_key:'customer-autoplay', recognition_mode:'browser_default',
    browser_consent:true, hands_free_allowed:true, auto_listen_setting:true, auto_listen_epoch:0, close_epoch:0, conversation_id:''};
  const render = (extra = {}) => handlers.message({source:parent, data:{type:'streamlit:render', args:{...args, ...extra}}});
  render(); await new Promise(r => setImmediate(r));
  const manager = parent.__vaaniVoiceManager;
  const playBlocked = elements.find(el => el.textContent === 'Play audio');
  assert.equal(starts, 1); assert.equal(playBlocked.hidden, true);
  // Say "Hey Vaani" on freshly loaded page where autoplay throws NotAllowedError.
  manager.recognition.onresult({resultIndex:0, results:[[{transcript:'Hey Vaani'}]]});
  await new Promise(r => setTimeout(r, 600));
  const wakeVal = sentMessages.filter(m => m.type === 'streamlit:setComponentValue' && m.value.kind === 'wake').at(-1).value;
  render({response:{id:wakeVal.id, audio:'ZmFrZQ==', media_type:'audio/wav'}});
  await new Promise(r => setImmediate(r));
  // Even when greeting playback is blocked, Play audio appears and command capture STILL starts!
  assert.equal(playBlocked.hidden, false);
  assert.equal(manager.state, 'RECORDING');
  // Clicking Play audio replays the blocked audio and returns to wake listening on completion.
  allowPlay = true; playBlocked.onclick();
  await new Promise(r => setImmediate(r));
  assert.equal(playBlocked.hidden, true);
  lastAudio.onended();
  await new Promise(r => setImmediate(r));
  assert.equal(manager.state, 'STANDBY');
  frame.isConnected = false; observer();
});
