/* Bounded PCM capture. Wake recognition uses the explicitly selected mode.
 * Browser-default recognition may send listening audio to the browser provider.
 */
(function(root) {
  'use strict';
  const WAKE_RE = /(?:^|[\s,.:;!?।|-])((?:(?:hey|hi|hello)[ ,.!-]+(?:vaa?ni(?:shield)?|bani|wani)\b|\b(?:vaa?ni(?:shield)?)\b|(?:(?:हे|हाय|हेलो|हॅलो|ಹೇ|ಹಾಯ್|ಹಲೋ)[ ,.!।|-]+)?(?:वाणी|वानी|ವಾಣಿ)))(?=$|[\s,.:;!?।|-])/i;
  function isWake(text) { return WAKE_RE.test(String(text || '')); }
  function wakeCommand(text) {
    const raw = String(text || ''), match = WAKE_RE.exec(raw);
    return match ? raw.slice(match.index + match[0].length).replace(/^[\s,.:;!?।|-]+/, '').trim() : null;
  }
  function wav(chunks, rate) {
    const size = chunks.reduce((n, x) => n + x.length, 0);
    const samples = new Float32Array(size);
    let offset = 0;
    for (const chunk of chunks) { samples.set(chunk, offset); offset += chunk.length; }
    const count = Math.floor(size * 16000 / rate);
    const buffer = new ArrayBuffer(44 + count * 2), view = new DataView(buffer);
    const word = (at, value) => [...value].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
    word(0, 'RIFF'); view.setUint32(4, 36 + count * 2, true); word(8, 'WAVE');
    word(12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true);
    view.setUint16(22, 1, true); view.setUint32(24, 16000, true);
    view.setUint32(28, 32000, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    word(36, 'data'); view.setUint32(40, count * 2, true);
    for (let i = 0; i < count; i++) {
      const a = Math.floor(i * rate / 16000), b = Math.max(a + 1, Math.floor((i + 1) * rate / 16000));
      let total = 0;
      for (let j = a; j < b && j < size; j++) total += samples[j];
      const s = Math.max(-1, Math.min(1, total / (b - a)));
      view.setInt16(44 + i * 2, s * (s < 0 ? 32768 : 32767), true);
    }
    return new Uint8Array(buffer);
  }
  class VoiceController {
    constructor(env) {
      this.env = env; this.state = 'IDLE'; this.enabled = false; this.generation = 0;
      this.pending = null; this.seenResponses = new Set(); this.chunks = [];
      this.installOffered = false; this.installing = false; this.installLock = env.installLock || {active:false};
      this.mode = 'on_device'; this.quickEnds = 0;
      // Voice chat: after each spoken answer, listen for the next question
      // automatically (ends on silence) instead of waiting for "Hey Vaani".
      this.conversational = false;
    }
    status(state, text) { this.state = state; this.statusText = text; this.env.status(state, text); }
    trace(stage, id, kind) { if (this.env.trace) this.env.trace(stage, id || null, kind || null); }
    stopRecognition() {
      clearTimeout(this.restart);
      clearTimeout(this.wakeTimer); this.wakePending = false; this.wakeAudioQueued = false;
      this.wakeDispatched = false; this.wakeEventId = null; this.wakeIndex = -1; this.wakeTranscript = '';
      if (this.recognition) {
        this.recognition.onstart = this.recognition.onend = this.recognition.onresult = this.recognition.onerror = null;
        this.recognition.abort(); this.recognition = null;
      }
    }
    release() {
      clearTimeout(this.captureTimer);
      if (this.processor) { this.processor.onaudioprocess = null; this.processor.disconnect(); this.processor = null; }
      if (this.source) { this.source.disconnect(); this.source = null; }
      if (this.stream) { this.stream.getTracks().forEach(t => t.stop()); this.stream = null; }
      if (this.context) { this.context.close().catch(() => {}); this.context = null; }
    }
    interrupt() { this.monitoring = false; this.monitorToken = null; this.bargeDucked = false; this.generation++; clearTimeout(this.recoveryTimer); this.env.stopPlayback(); this.stopRecognition(); this.release(); this.chunks = []; this.wakeChunks = []; this.wakeSamples = 0; this.finishing = false; }
    stop() {
      this.enabled = false; this.interrupt(); this.pending = null; this.pendingKind = null; this.installOffered = false;
      this.status('IDLE', 'Microphone off. Click mic to record.');
    }
    async enable(mode = 'on_device', browserConsent = false) {
      if (this.installing) return;
      if (this.enabled && this.mode === mode && (this.recognition || this.standbyTask) && !this.env.hidden()) return;
      this.stop(); const generation = this.generation;
      if (mode !== 'on_device' && mode !== 'browser_default') {
        this.status('UNAVAILABLE', 'Choose a valid wake recognition mode.'); return;
      }
      this.mode = mode; this.quickEnds = 0;
      if (mode === 'browser_default' && !browserConsent) {
        this.status('UNAVAILABLE', 'Consent to browser-default wake recognition in Voice Wake-Word settings before starting.'); return;
      }
      try {
        const SR = this.env.SR;
        if (!SR) { this.status('UNAVAILABLE', 'Browser wake recognition unavailable. Use the microphone button.'); return; }
        if (mode === 'browser_default') { this.enabled = true; await this.standby(); return; }
        if (!('processLocally' in SR.prototype) || typeof SR.available !== 'function') {
          this.status('UNAVAILABLE', 'On-device wake recognition unavailable. Use the microphone button.'); return;
        }
        const availability = await SR.available({langs:['en-US'], processLocally:true});
        if (generation !== this.generation) return;
        if (availability === 'downloadable' || availability === 'downloading') {
          if (typeof SR.install !== 'function') {
            this.status('UNAVAILABLE', 'The local English model is ' + availability + ', but this browser cannot install it from the app. Use push-to-talk or check browser settings.'); return;
          }
          this.installOffered = true;
          this.status('MODEL_' + availability.toUpperCase(), availability === 'downloadable'
            ? 'Local English voice model is available to download. Select Install local English voice model, or use push-to-talk.'
            : 'Local English voice model is downloading. Select Install local English voice model to wait for installation, or use push-to-talk.'); return;
        }
        if (availability !== 'available') {
          this.status('UNAVAILABLE', 'Local English voice model unavailable (' + String(availability) + '). Check browser support or use push-to-talk.'); return;
        }
        this.enabled = true; await this.standby();
      } catch (_) { if (generation === this.generation) { this.stop(); this.status('UNAVAILABLE', 'Could not check local voice model availability. Check browser settings and retry, or use push-to-talk.'); } }
    }
    async installModel() {
      if (!this.installOffered || this.installing || this.env.hidden()) return;
      if (this.installLock.active) {
        this.status('INSTALLING', 'A local voice model installation is already in progress. Wait, then retry hands-free.'); return;
      }
      const SR = this.env.SR, generation = this.generation;
      if (!SR || typeof SR.install !== 'function') {
        this.installOffered = false;
        this.status('UNAVAILABLE', 'This browser does not support installing the local voice model. Use push-to-talk.'); return;
      }
      this.installing = true; this.installLock.active = true;
      this.status('INSTALLING', 'Installing local English voice model. This may take a few minutes; push-to-talk remains available.');
      try {
        const installed = await SR.install({langs:['en-US']});
        if (generation !== this.generation || this.env.hidden()) return;
        if (installed !== true) {
          this.status('INSTALL_FAILED', 'Local voice model installation did not complete. Retry installation or use push-to-talk.'); return;
        }
        this.status('INSTALLING', 'Installation completed. Checking local model availability…');
        let availability;
        try { availability = await SR.available({langs:['en-US'], processLocally:true}); }
        catch (_) {
          if (generation === this.generation) this.status('INSTALL_FAILED', 'Could not verify the installed local voice model. Retry or use push-to-talk.');
          return;
        }
        if (generation !== this.generation || this.env.hidden()) return;
        if (availability !== 'available') {
          this.status('INSTALL_FAILED', 'Local voice model is not ready after installation (' + String(availability) + '). Retry or use push-to-talk.'); return;
        }
        this.installOffered = false;
        this.status('MODEL_READY', 'Local English voice model installed. Starting hands-free listening…');
        this.enabled = true; await this.standby();
        if (generation === this.generation && this.state === 'STANDBY')
          this.status('STANDBY', 'Local English voice model installed · Mic active · Say Hey Vaani (on-device)');
      } catch (_) {
        if (generation === this.generation) this.status('INSTALL_FAILED', 'Local voice model installation failed or was blocked. Retry or use push-to-talk.');
      } finally {
        this.installing = false; this.installLock.active = false;
        this.env.status(this.state, this.statusText);
      }
    }
    async standby(duringPlayback = false) {
      if (!this.enabled || this.env.hidden()) return;
      const generation = this.generation;
      if (this.standbyTask && this.standbyTask.generation === generation) {
        await this.standbyTask.promise;
        if (!duringPlayback && generation === this.generation && this.enabled && this.recognition)
          this.status('STANDBY', 'Mic active · Say Hey Vaani (' + (this.mode === 'on_device' ? 'on-device' : 'browser-default') + ')');
        return;
      }
      const task = {generation, promise:this.startStandby(duringPlayback)};
      this.standbyTask = task;
      try { await task.promise; }
      finally { if (this.standbyTask === task) this.standbyTask = null; }
    }
    async startStandby(duringPlayback = false) {
      if (!this.enabled || this.env.hidden()) return;
      this.stopRecognition();
      const generation = this.generation;
      if (!this.stream) {
        this.status('STARTING', 'Requesting microphone permission for wake listening…');
        try {
          const stream = await this.env.getUserMedia({audio:{echoCancellation:true, noiseSuppression:true, channelCount:1}});
          if (generation !== this.generation || !this.enabled || this.env.hidden()) { stream.getTracks().forEach(t => t.stop()); return; }
          this.stream = stream; this.context = new this.env.AudioContext();
          if (typeof this.context.resume === 'function') {
            try { await Promise.race([this.context.resume(), new Promise(r => setTimeout(r, 80))]); } catch (_) {}
          }
          if (generation !== this.generation || !this.enabled || this.env.hidden()) return;
          this.rate = this.context.sampleRate; this.wakeChunks = []; this.wakeSamples = 0;
          this.source = this.context.createMediaStreamSource(stream);
          this.processor = this.context.createScriptProcessor(4096, 1, 1);
          this.processor.onaudioprocess = event => this.captureWake(event.inputBuffer.getChannelData(0));
          this.source.connect(this.processor); this.processor.connect(this.context.destination);
        } catch (error) {
          if (generation !== this.generation) return;
          const isPerm = error && (error.name === 'NotAllowedError' || error.name === 'SecurityError');
          this.stop(); this.status(isPerm ? 'PERMISSION_REQUIRED' : 'ERROR', isPerm
            ? 'Microphone permission denied. Allow access and start hands-free again.'
            : 'Cannot start the microphone. Check the device and permission, then retry.'); return;
        }
      }
      if (generation !== this.generation || !this.enabled || this.env.hidden()) return;
      this.stopRecognition();
      let rec;
      try { rec = new this.env.SR(); }
      catch (_) { this.stop(); this.status('UNAVAILABLE', 'Wake recognition failed to initialize. Retry or use the microphone button.'); return; }
      if (this.mode === 'on_device') rec.processLocally = true;
      rec.lang = 'en-IN'; rec.continuous = true; rec.interimResults = true;
      let sessionStarted = Date.now(), hadNoSpeech = false, hadActivity = false;
      rec.onstart = () => { sessionStarted = Date.now(); hadNoSpeech = false; };
      rec.onresult = event => {
        if (!this.enabled || generation !== this.generation || this.recognition !== rec) return;
        if (this.wakeDispatched || this.state === 'RECORDING') {
          this.trace('duplicate_event_rejected', this.wakeEventId || this.recordingId, 'wake');
          return;
        }
        hadActivity = true;
        for (let i = event.resultIndex; i < event.results.length; i++) {
          const result = event.results[i];
          if (!result || !result[0]) continue;
          const transcript = result[0].transcript || '', command = wakeCommand(transcript);
          if (command !== null) {
            if (!this.wakePending) {
              this.wakePending = true; this.wakeIndex = i; this.wakeTranscript = transcript;
              this.wakeEventId = this.env.id();
              this.trace('wake_phrase_detected', this.wakeEventId, 'wake');
              this.status('WAKE_DETECTED', 'Wake phrase detected · Listening for your command…');
              // Every wake variant starts the greeting, then the existing recorder.
              clearTimeout(this.wakeTimer);
              this.wakeTimer = setTimeout(() => {
                if (generation !== this.generation || !this.wakePending || this.wakeDispatched) return;
                this.wakeDispatched = true;
                const wakeId = this.wakeEventId;
                this.interrupt();
                if (duringPlayback) this.record(true, wakeId);
                else { this.status('PROCESSING', 'Wake phrase detected · Preparing response…'); this.send({kind:'wake'}, wakeId); }
              }, 550);
            } else {
              this.wakeTranscript = transcript;
              // Every wake variant starts the greeting, then the existing recorder.
              this.trace('duplicate_event_rejected', this.wakeEventId, 'wake');
            }
          } else if (this.wakePending && i > this.wakeIndex && transcript.trim()) {
            this.trace('duplicate_event_rejected', this.wakeEventId, 'wake'); return;
          }
        }
      };
      rec.onerror = event => {
        this.trace('recognition_error', null, event.error);
        if (event.error === 'no-speech') { hadNoSpeech = true; return; }
        if (event.error === 'aborted') return;
        const isPerm = event.error === 'not-allowed' || event.error === 'service-not-allowed';
        this.stop();
        const message = isPerm
          ? 'Microphone or speech recognition permission denied. Allow it in browser settings, then retry.'
          : event.error === 'audio-capture' ? 'No microphone available. Check your input device, then retry.'
          : 'Wake recognition stopped (' + event.error + '). Retry hands-free or use push-to-talk.';
        this.status(isPerm ? 'PERMISSION_REQUIRED' : 'UNAVAILABLE', message);
      };
      rec.onend = () => {
        this.trace('recognition_end');
        if (this.enabled && generation === this.generation && this.recognition === rec) {
          // Some recognizers end immediately after delivering their final result.
          // Let the pending wake/command finish before treating this as a stop.
          if (this.wakePending || this.wakeAudioQueued || this.wakeDispatched) { this.recognition = null; return; }
          this.recognition = null;
          const elapsed = Date.now() - sessionStarted;
          this.quickEnds = (!hadNoSpeech && !hadActivity && elapsed < 300) ? this.quickEnds + 1 : 0;
          if (this.quickEnds >= 3) {
            this.stop(); this.status('ERROR', 'Wake recognition stopped repeatedly. Check browser permissions and start hands-free again.'); return;
          }
          if (!duringPlayback) this.status('STARTING', 'Wake recognition paused. Restarting listening…');
          this.restart = setTimeout(() => {
            if (this.enabled && generation === this.generation && !this.env.hidden()) this.standby(duringPlayback);
          }, 500);
        }
      };
      this.recognition = rec;
      try {
        rec.start();
        this.trace('recognition_started');
        if (!duringPlayback) this.status('STANDBY', 'Mic active · Say Hey Vaani (' + (this.mode === 'on_device' ? 'on-device' : 'browser-default') + ')');
      } catch (_) { this.stop(); this.status('UNAVAILABLE', 'Wake recognition failed to initialize. Retry or use push-to-talk.'); }
    }
    captureWake(data) {
      if (!this.enabled || this.env.hidden()) return;
      this.wakeChunks.push(new Float32Array(data)); this.wakeSamples += data.length;
      // Keep only a short rolling buffer in memory; it is discarded on stop.
      while (this.wakeChunks.length > 1 && this.wakeSamples - this.wakeChunks[0].length >= this.rate * 8)
        this.wakeSamples -= this.wakeChunks.shift().length;
    }
    queueWakeAudio(generation) {
      if (this.wakeDispatched || this.state === 'RECORDING') {
        this.trace('duplicate_event_rejected', this.wakeEventId || this.recordingId, 'audio');
        return;
      }
      if (this.wakeAudioQueued) {
        this.trace('duplicate_event_rejected', this.wakeEventId, 'audio');
        return;
      }
      this.wakeAudioQueued = true; clearTimeout(this.wakeTimer);
      const eventId = this.wakeEventId || (this.wakeEventId = this.env.id());
      this.trace('wake_command_recording_started', eventId, 'wake_command');
      this.status('CAPTURING', 'Wake phrase detected · Capturing command…');
      this.wakeTimer = setTimeout(() => {
        this.wakeAudioQueued = false;
        if (generation !== this.generation || !this.enabled || this.env.hidden() || this.wakeDispatched) return;
        this.wakeDispatched = true;
        const chunks = this.wakeChunks || [], rate = this.rate;
        this.interrupt();
        if (!chunks.length) { this.status('ERROR', 'No command audio captured. Click the microphone and try again.'); return; }
        const bytes = wav(chunks, rate);
        this.trace('wake_command_recording_stopped', eventId, 'wake_command');
        this.trace('audio_event_created', eventId, 'audio');
        this.status('PROCESSING', 'Uploading audio · Transcribing and preparing your response…');
        this.send({kind:'audio', audio:this.env.base64(bytes)}, eventId);
      }, 250);
    }
    async record(automatic = false, eventId = null) {
      this.interrupt(); this.pending = null;
      this.recordingId = eventId || this.env.id();
      const startStage = automatic ? 'wake_command_recording_started' : 'push_to_talk_recording_started';
      const kindLabel = automatic ? 'wake_followup' : 'push_to_talk';
      this.trace(startStage, this.recordingId, kindLabel);
      const generation = this.generation;
      this.status('STARTING', 'Requesting microphone permission…');
      try {
        // Voice chat turns automatic gain off: with it on, the browser boosts a
        // voice across the room until it is as loud as the customer's own, and
        // the "quieter than you" check below cannot tell them apart.
        const handsFreeChat = automatic && this.conversational;
        const audio = {echoCancellation:true, noiseSuppression:true, channelCount:1};
        if (handsFreeChat) audio.autoGainControl = false;
        const stream = await this.env.getUserMedia({audio});
        if (generation !== this.generation || this.env.hidden()) { stream.getTracks().forEach(t => t.stop()); return; }
        this.stream = stream; this.rawGain = handsFreeChat;
        this.context = new this.env.AudioContext(); await this.context.resume();
        if (generation !== this.generation) return;
        this.rate = this.context.sampleRate; this.chunks = []; this.samples = 0;
        this.speechMs = 0; this.silenceMs = 0; this.automatic = automatic; this.noiseFloor = 0.008; this.levels = [];
        // Voice chat opens the mic by itself, so first measure the room for 0.3 s.
        this.calibrateMs = automatic && this.conversational ? 300 : 0; this.calibration = [];
        this.source = this.context.createMediaStreamSource(stream);
        // ScriptProcessor is widely available in the supported Streamlit browsers.
        // It processes locally and is disconnected immediately after a bounded turn.
        this.processor = this.context.createScriptProcessor(4096, 1, 1);
        this.processor.onaudioprocess = event => this.capture(event.inputBuffer.getChannelData(0));
        this.source.connect(this.processor); this.processor.connect(this.context.destination);
        this.captureTimer = setTimeout(() => this.finish(), 30000);
        this.status('RECORDING', 'Mic active · Recording · Click mic to send, Cancel to discard');
      } catch (_) { this.stop(); this.status('ERROR', 'Cannot access microphone. Check permission/device and retry.'); }
    }
    capture(data) {
      if (this.state !== 'RECORDING') return;
      this.chunks.push(new Float32Array(data)); this.samples += data.length;
      const ms = data.length / this.rate * 1000;
      const rms = Math.sqrt(data.reduce((s, x) => s + x * x, 0) / data.length);
      // Speech must stand out from the room's own noise (fan, AC, traffic), which
      // the floor learns: it drops quickly to quiet levels and rises slowly.
      if (this.calibrateMs > 0) {
        this.calibrateMs -= ms; this.calibration.push(rms);
        if (this.calibrateMs <= 0) {
          this.noiseFloor = Math.max(0.008, this.calibration.reduce((a, b) => a + b, 0) / this.calibration.length);
        }
        if (this.samples / this.rate >= 30) this.finish();
        return;
      }
      const floor = this.noiseFloor || 0.008;
      // In voice chat, someone talking nearby (a phone call across the room)
      // reaches the mic much quieter than the customer, who sits close to it.
      // Once we know how loud the customer speaks, quieter voices are ignored.
      const nearGate = this.conversational && this.userLevel ? this.userLevel * 0.4 : 0;
      // Without automatic gain a normal voice is quieter, so the fixed minimum is lower.
      const voiced = rms > Math.max(this.rawGain ? 0.012 : 0.018, floor * 2.5, nearGate);
      if (voiced && this.levels && this.levels.length < 600) this.levels.push(rms);
      // Real speech has quiet gaps that pull the floor back down; steady noise does not.
      this.noiseFloor = rms < floor ? floor + (rms - floor) * 0.5 : floor + (rms - floor) * (voiced ? 0.02 : 0.05);
      if (voiced) { this.speechMs += ms; this.silenceMs = 0; } else this.silenceMs += ms;
      // Voice chat waits longer before it decides you've finished, so a pause
      // to think ("I sent money to my friend... ten thousand...") is not the end.
      const endSilence = this.conversational ? 1600 : 1100;
      if (this.samples / this.rate >= 30 ||
          (this.automatic && this.speechMs >= 200 && this.silenceMs >= endSilence)) this.finish();
      else if (this.automatic && this.speechMs === 0 && this.samples / this.rate >= 10) {
        this.interrupt();
        if (this.enabled) this.standby();
        else this.status('IDLE', this.conversational ? 'Voice chat paused · tap the mic to talk' : 'Microphone off. Click mic to record.');
      }
    }
    finish() {
      if (this.state !== 'RECORDING' || this.finishing) {
        if (this.recordingId) this.trace('duplicate_event_rejected', this.recordingId, this.automatic ? 'wake_followup' : 'push_to_talk');
        return;
      }
      this.finishing = true;
      let chunks = this.chunks; this.chunks = []; this.release();
      const minSpeech = this.automatic ? 250 : 100;
      if (chunks.length && this.speechMs >= minSpeech && this.silenceMs > 400 && this.rate) {
        // Drop the silence that ended the recording (keep 0.4 s): less to upload and transcribe.
        let drop = Math.floor((this.silenceMs - 400) / 1000 * this.rate);
        while (chunks.length > 1 && drop >= chunks[chunks.length - 1].length) drop -= chunks.pop().length;
      }
      if (!chunks.length || this.speechMs < minSpeech) {
        if (this.automatic && this.conversational && chunks.length) {
          // Only noise was heard in voice chat: keep listening instead of sending it.
          this.finishing = false; this.noSpeech();
          return;
        }
        const generation = this.generation;
        this.finishing = false;
        this.status('ERROR', 'No speech captured. Click mic to retry.');
        if (this.enabled) {
          this.recoveryTimer = setTimeout(() => {
            if (generation === this.generation && this.enabled && !this.env.hidden() && this.state === 'ERROR') this.standby();
          }, 1800);
        }
        return;
      }
      if (this.levels && this.levels.length >= 3) {
        const sorted = [...this.levels].sort((a, b) => a - b);
        this.lastLevel = sorted[Math.floor(sorted.length / 2)];   // the customer's typical speaking level
        this.lastRawGain = !!this.rawGain;
      }
      const bytes = wav(chunks, this.rate);
      const stopStage = this.automatic ? 'wake_command_recording_stopped' : 'push_to_talk_recording_stopped';
      const kindLabel = this.automatic ? 'wake_followup' : 'push_to_talk';
      this.trace(stopStage, this.recordingId, kindLabel);
      this.trace('audio_event_created', this.recordingId, 'audio');
      this.status('PROCESSING', 'Uploading audio · Transcribing and preparing your response…');
      this.send({kind:'audio', audio:this.env.base64(bytes)}, this.recordingId);
    }
    // Voice chat barge-in: while Vaani speaks, listen quietly. If you start
    // talking, she goes silent at once and records what you say (keeping the
    // words already spoken). If the server finds no question from you in it (a
    // fan, a bang, someone else talking), she picks up where she stopped. Vaani's own voice leaking into the mic is tracked as a
    // moving noise floor, so only speech clearly louder than it counts.
    async listenForBargeIn(generation) {
      if (!this.conversational || !this.env.getUserMedia || !this.env.AudioContext) return;
      const token = {}; this.monitorToken = token;
      const live = () => token === this.monitorToken && generation === this.generation && this.state === 'SPEAKING';
      let stream;
      try { stream = await this.env.getUserMedia({audio:{echoCancellation:true, noiseSuppression:true, autoGainControl:true, channelCount:1}}); }
      catch (_) { return; }
      if (!live()) { stream.getTracks().forEach(t => t.stop()); return; }
      const context = new this.env.AudioContext();
      try { await context.resume(); } catch (_) {}
      if (!live()) { stream.getTracks().forEach(t => t.stop()); context.close().catch(() => {}); return; }
      this.release();
      this.stream = stream; this.context = context; this.rate = context.sampleRate;
      this.monitoring = true; this.bargeChunks = []; this.bargeSamples = 0;
      this.bargeMs = 0; this.bargeLoudMs = 0; this.bargeFloor = 0.01;
      this.source = context.createMediaStreamSource(stream);
      this.processor = context.createScriptProcessor(4096, 1, 1);
      this.processor.onaudioprocess = event => this.monitor(event.inputBuffer.getChannelData(0));
      this.source.connect(this.processor); this.processor.connect(context.destination);
    }
    monitor(data) {
      if (!this.monitoring || this.state !== 'SPEAKING') return;
      const ms = data.length / this.rate * 1000;
      const rms = Math.sqrt(data.reduce((s, x) => s + x * x, 0) / data.length);
      this.bargeChunks.push(new Float32Array(data)); this.bargeSamples += data.length;
      while (this.bargeChunks.length > 1 && this.bargeSamples - this.bargeChunks[0].length >= this.rate) {
        this.bargeSamples -= this.bargeChunks.shift().length;   // keep about one second of pre-roll
      }
      this.bargeMs += ms;
      // Loud enough to stand out from Vaani's own echo; once the customer's level
      // is known, also close to it (so a voice across the room does not cut her off).
      const threshold = Math.max(0.035, this.bargeFloor * 2.5, this.userLevel ? Math.min(this.userLevel * 0.45, 0.08) : 0);
      const loud = rms > threshold;
      // The floor follows Vaani's echo quickly and the customer's voice slowly.
      this.bargeFloor += (rms - this.bargeFloor) * (this.bargeMs < 500 ? 0.5 : loud ? 0.02 : 0.15);
      if (this.bargeMs < 500) return;               // let the echo level settle first
      // Speech has short gaps between words, so quiet chunks only slowly undo progress.
      this.bargeLoudMs = loud ? this.bargeLoudMs + ms : Math.max(0, this.bargeLoudMs - ms / 3);
      if (this.bargeLoudMs >= 300) this.bargeIn();
    }
    bargeIn() {
      if (!this.monitoring) return;
      this.monitoring = false; this.monitorToken = null;
      this.generation++; clearTimeout(this.recoveryTimer);
      const preroll = this.bargeChunks; this.bargeChunks = []; this.bargeSamples = 0;
      this.pending = null; this.pendingKind = null;
      this.recordingId = this.env.id();
      this.trace('voice_chat_barge_in', this.recordingId, 'wake_followup');
      // Pause rather than discard: the server decides whether it was really you.
      // The interrupted answer's response() sees the new generation either way.
      this.bargeDucked = !!(this.env.duckPlayback && this.env.duckPlayback());
      if (!this.bargeDucked) this.env.stopPlayback();
      this.chunks = preroll; this.samples = preroll.reduce((n, c) => n + c.length, 0);
      this.speechMs = this.bargeLoudMs; this.silenceMs = 0; this.automatic = true; this.finishing = false;
      this.calibrateMs = 0; this.noiseFloor = Math.max(0.008, this.bargeFloor || 0); this.levels = [];
      this.rawGain = false;                         // the barge-in mic keeps automatic gain on
      if (this.processor) this.processor.onaudioprocess = event => this.capture(event.inputBuffer.getChannelData(0));
      this.captureTimer = setTimeout(() => this.finish(), 30000);
      this.status('RECORDING', 'Mic active · Recording · Click mic to send, Cancel to discard');
    }
    stopMonitor() {
      this.monitorToken = null;
      if (this.monitoring) { this.monitoring = false; this.bargeChunks = []; this.release(); }
    }
    // Voice chat heard noise but no question: listen again, and pause after a few
    // empty tries rather than looping forever.
    noSpeech() {
      this.noSpeechStreak = (this.noSpeechStreak || 0) + 1;
      if (this.noSpeechStreak >= 3 || this.env.hidden()) {
        this.noSpeechStreak = 0;
        if (this.enabled) this.standby();
        else this.status('IDLE', 'Voice chat paused · tap the mic to talk');
        return;
      }
      this.ignoredSound = true;                     // the status says why nothing happened
      this.record(true);
    }
    send(value, recordingId) {
      const id = recordingId || this.env.id(); this.pending = id; this.pendingKind = value.kind;
      this.trace('component_event_sent', id, value.kind);
      this.env.emit({...value, id, hands_free:value.kind === 'wake' || (value.kind === 'audio' && !!this.automatic)});
    }
    async response(result) {
      if (!result) return;
      if (this.seenResponses.has(result.id)) {
        this.trace('duplicate_event_rejected', result.id, 'response');
        return;
      }
      this.seenResponses.add(result.id);
      if (result.id !== this.pending) return; // stopped/interrupted response must never speak
      const pendingKind = this.pendingKind;
      this.pending = null; this.pendingKind = null; const generation = this.generation;
      this.trace('response_received', result.id, pendingKind);
      this.stopRecognition(); this.release();
      if (this.bargeDucked) {
        this.bargeDucked = false;
        const ignored = result.error && result.no_speech && this.conversational && pendingKind === 'audio';
        const resumed = ignored && this.env.unduckPlayback ? this.env.unduckPlayback() : null;
        if (resumed) {
          // Noise or another voice, not the customer: Vaani picks up where she paused.
          this.trace('voice_chat_barge_in_ignored', result.id, pendingKind);
          this.status('SPEAKING', 'Speaking - Click mic / Stop to interrupt');
          const carryOn = this.generation;
          this.listenForBargeIn(carryOn);
          await resumed;
          if (carryOn !== this.generation) return;
          this.stopMonitor();
          if (this.conversational && !this.env.hidden()) this.record(true);
          else if (this.enabled) this.standby();
          else this.status('IDLE', 'Microphone off. Click mic to record.');
          return;
        }
        this.env.stopPlayback();                    // it was the customer: the old answer gives way
      }
      if (result.error && result.no_speech && this.conversational && pendingKind === 'audio') { this.noSpeech(); return; }
      if (!result.error) {
        this.noSpeechStreak = 0; this.ignoredSound = false;
        // The question was understood, so the voice in it was the customer's: learn its level.
        // Only voice-chat recordings (no automatic gain) teach the level, so all levels share one scale.
        // It rises quickly but falls slowly: one quiet voice from across the room that slipped
        // through must not lower the bar for the next one.
        if (this.lastLevel && this.lastRawGain) {
          const rate = !this.userLevel || this.lastLevel > this.userLevel ? 0.5 : 0.1;
          this.userLevel = this.userLevel ? this.userLevel + (this.lastLevel - this.userLevel) * rate : this.lastLevel;
        }
      }
      this.lastLevel = null;
      if (result.error) {
        this.status('ERROR', result.message || 'Voice request failed. Use Retry this message or record again.');
        if (this.enabled) {
          this.recoveryTimer = setTimeout(() => {
            if (generation === this.generation && this.enabled && !this.env.hidden() && this.state === 'ERROR') this.standby();
          }, 2500);
        }
        return;
      }
      if (pendingKind === 'wake' && !result.audio) {
        this.status('ERROR', 'Greeting audio unavailable. Use the microphone button or retry hands-free.'); return;
      }
      if (result.audio) {
        this.env.stopPlayback();
        this.status('SPEAKING', 'Speaking - Click mic / Stop to interrupt');
        this.trace('response_playback_started', result.id, pendingKind);
        if (this.conversational) this.listenForBargeIn(generation);
        try { await this.env.play(result.audio, result.media_type, result.id); }
        catch (err) {
          if (generation !== this.generation) return;
          this.stopMonitor();
          this.stopRecognition();
          const blocked = err && (err.name === 'NotAllowedError' || err.name === 'AbortError' ||
            /notallowed|interact|autoplay/i.test(String(err.message || '')));
          if (blocked) {
            this.trace('response_playback_blocked', result.id, pendingKind);
            if (this.env.onAutoplayBlocked) this.env.onAutoplayBlocked(result);
            if (pendingKind === 'wake' && this.enabled) { this.record(true); return; }
            if (this.enabled) { this.standby(); return; }
          }
          this.status('ERROR', 'Playback blocked. Use the response audio controls.');
          if (this.enabled) {
            this.recoveryTimer = setTimeout(() => {
              if (generation === this.generation && this.enabled && !this.env.hidden() && this.state === 'ERROR') this.standby();
            }, 2500);
          }
          return;
        }
        if (generation === this.generation) { this.trace('response_playback_completed', result.id, pendingKind); this.stopMonitor(); }
      }
      if (generation !== this.generation) return;
      this.stopRecognition();
      // Only a wake-only greeting requests a follow-up command. Normal voice
      // answers return to wake standby instead of recording unsolicited audio.
      if (this.enabled && pendingKind === 'wake') this.record(true);
      else if (this.conversational && !this.env.hidden()) this.record(true);
      else if (this.enabled) this.standby();
      else this.status('IDLE', 'Microphone off. Click mic to record.');
    }
  }
  if (typeof module !== 'undefined') { module.exports = {VoiceController, wav, isWake, wakeCommand}; return; }
  const parent = window.parent, doc = parent.document, mic = document.getElementById('mic');
  let audio = null, ducked = null, resolvePlayback = null, allowed = false, scope = null, mode = 'on_device', browserConsent = false, disposed = false;
  const post = (type, extra) => parent.postMessage({isStreamlitMessage:true,type,...extra}, '*');
  parent.__vaaniStopAllAudio = () => {
    if (audio) { try { audio.pause(); } catch (_) {} audio = null; }
    if (resolvePlayback) { resolvePlayback(); resolvePlayback = null; }
    doc.querySelectorAll('audio').forEach(el => { try { el.pause(); } catch (_) {} el.removeAttribute('autoplay'); });
  };
  const toolbar = doc.createElement('div'); toolbar.className = 'vaani-compact-voice';
  const dot = doc.createElement('span'); dot.className = 'vaani-voice-dot'; dot.setAttribute('aria-hidden', 'true');
  const label = doc.createElement('span'); label.className = 'vaani-voice-label'; label.setAttribute('role','status'); label.setAttribute('aria-live','polite');
  label.title = 'Say Hey Vaani when listening is active';
  const modeLabel = doc.createElement('span'); modeLabel.textContent = 'Recognition: strict on-device';
  const listen = doc.createElement('button'); listen.textContent = 'Start hands-free';
  listen.title = 'Start wake listening in the selected mode while this tab is active.';
  const allowMic = doc.createElement('button'); allowMic.textContent = 'Allow microphone';
  allowMic.title = 'Grant microphone permission for automatic Hey Vaani activation.'; allowMic.hidden = true;
  const playBlocked = doc.createElement('button'); playBlocked.textContent = 'Play audio';
  playBlocked.title = 'Browser autoplay prevented automatic speech; click to play.'; playBlocked.hidden = true;
  const install = doc.createElement('button'); install.textContent = 'Install local English voice model';
  install.title = 'Download the browser’s on-device English voice model.';
  const stop = doc.createElement('button'); stop.textContent = 'Stop / mute';
  const stopAudio = doc.createElement('button'); stopAudio.textContent = 'Stop audio';
  stopAudio.title = 'Stop current audio playback without cancelling your conversation or ticket draft.';
  const cancel = doc.createElement('button'); cancel.textContent = 'Cancel';
  const prefSwitch = doc.createElement('button'); prefSwitch.className = 'vaani-voice-pref';
  prefSwitch.textContent = 'Pause'; prefSwitch.setAttribute('type', 'button'); prefSwitch.hidden = true;
  const chatToggle = doc.createElement('button'); chatToggle.className = 'vaani-voice-chat';
  chatToggle.setAttribute('type', 'button'); chatToggle.setAttribute('role', 'switch');
  chatToggle.setAttribute('aria-checked', 'false'); chatToggle.textContent = 'Voice chat';
  chatToggle.title = 'Talk with Vaani hands-free: after each answer it listens for your next question.';
  toolbar.append(modeLabel, dot, label, allowMic, playBlocked, listen, install, stop, stopAudio, cancel, prefSwitch, chatToggle);
  let external = false, preferenceKey = null, preferred = true, restored = false;
  let pausedByVisibility = false, micPermission = null, permStatus = null, blockedAudio = null, audioUnlocked = false;
  let lastPrefEpoch = null, autoListenSetting = true, chatKey = null;
  let conversation = null, closeEpoch = null, nativePlayback = null;
  const toggle = doc.createElement('button'); toggle.textContent = 'Pause Hey Vaani';
  toggle.setAttribute('role', 'switch'); toggle.setAttribute('aria-checked', 'true');
  toolbar.append(toggle); toggle.hidden = true;
  const manualMic = doc.createElement('button'); manualMic.textContent = '\u{1F399}';
  manualMic.setAttribute('aria-label', 'Record voice message');
  manualMic.setAttribute('type', 'button');
  let msgCount = 0, userScrolledUp = false;
  function preference(value) {
    preferred = !!value;
    if (!preferenceKey) return;
    try { parent.localStorage.setItem(preferenceKey, String(preferred)); } catch (_) {}
  }
  function emitPreference(value) {
    try { post('streamlit:setComponentValue', {value:{kind:'preference', id:crypto.randomUUID(), enabled:!!value}, dataType:'json'}); } catch (_) {}
  }
  function unlockAudio() {
    if (audioUnlocked || disposed) return;
    audioUnlocked = true;
    try {
      const AC = parent.AudioContext || parent.webkitAudioContext;
      if (AC) {
        const ctx = new AC();
        if (typeof ctx.resume === 'function') ctx.resume().catch(() => {});
        setTimeout(() => { try { if (typeof ctx.close === 'function') ctx.close().catch(() => {}); } catch (_) {} }, 150);
      }
    } catch (_) {}
    doc.removeEventListener('pointerdown', unlockAudio, true);
    doc.removeEventListener('keydown', unlockAudio, true);
  }
  function renderChatToggle() {
    const on = !!controller.conversational;
    chatToggle.dataset.on = String(on);
    chatToggle.setAttribute('aria-checked', String(on));
    chatToggle.textContent = on ? 'Voice chat on' : 'Voice chat';
  }
  function setVoiceChat(on) {
    controller.conversational = !!on;
    if (chatKey) { try { parent.localStorage.setItem(chatKey, String(!!on)); } catch (_) {} }
    renderChatToggle();
  }
  function externalStatus(state, rawText) {
    const raw = String(rawText || '');
    if (controller.conversational) {
      if (state === 'RECORDING' || state === 'CAPTURING')
        return ['RECORDING', controller.ignoredSound ? 'Voice chat · Background sound ignored · Listening…' : 'Voice chat · Listening…'];
      if (state === 'PROCESSING') return ['PROCESSING', 'Voice chat · Thinking…'];
      if (state === 'SPEAKING') return ['SPEAKING', 'Voice chat · Vaani speaking'];
    }
    if (state === 'STANDBY') return ['STANDBY', 'Hey Vaani: Listening'];
    if (state === 'STARTING') return ['STANDBY', controller.recognition ? 'Hey Vaani: Listening' : 'Hey Vaani: Starting…'];
    if (state === 'WAKE_DETECTED') return ['WAKE_DETECTED', 'Wake word detected'];
    if (state === 'RECORDING' || state === 'CAPTURING') return ['RECORDING', 'Recording command'];
    if (state === 'PROCESSING') return ['PROCESSING', 'Processing'];
    if (state === 'SPEAKING') return ['SPEAKING', 'Assistant speaking'];
    if (state === 'PERMISSION_REQUIRED') return ['PERMISSION_REQUIRED', 'Microphone permission required'];
    if (state === 'PAUSED' || state === 'IDLE') return ['PAUSED', 'Paused'];
    if (state === 'ERROR' || state === 'UNAVAILABLE') {
      if (/permission|not-allowed|microphone available/i.test(raw)) return ['PERMISSION_REQUIRED', 'Microphone permission required'];
      if (/unavailable|initialize/i.test(raw)) return ['UNAVAILABLE', 'Paused · Browser voice unavailable'];
      return ['ERROR', 'Paused · Retry voice'];
    }
    return ['PAUSED', 'Paused'];
  }
  function syncPermissionAndStart(stored) {
    if (!preferred) {
      controller.status('PAUSED', 'Paused');
      return;
    }
    if (doc.hidden) {
      pausedByVisibility = true;
      controller.status('PAUSED', 'Paused');
      return;
    }
    const nav = parent.navigator || navigator;
    const perms = nav && nav.permissions;
    if (perms && typeof perms.query === 'function') {
      controller.status('STARTING', 'Checking microphone permission…');
      try {
        perms.query({ name: 'microphone' }).then(perm => {
          if (disposed || !preferred) return;
          permStatus = perm;
          micPermission = perm.state;
          perm.onchange = () => {
            if (disposed) return;
            micPermission = perm.state;
            if (perm.state === 'granted' && preferred && !doc.hidden && !controller.enabled) {
              preference(true);
              controller.enable('browser_default', true);
            } else if (perm.state === 'denied') {
              pausedByVisibility = false;
              controller.stop();
              controller.status('PERMISSION_REQUIRED', 'Microphone permission required');
            }
          };
          if (perm.state === 'granted') {
            pausedByVisibility = false;
            controller.enable('browser_default', true);
          } else {
            controller.status('PERMISSION_REQUIRED', 'Microphone permission required');
          }
        }).catch(() => {
          if (disposed || !preferred || doc.hidden) return;
          if (stored === 'true') controller.enable('browser_default', true);
          else controller.status('PERMISSION_REQUIRED', 'Microphone permission required');
        });
      } catch (_) {
        if (stored === 'true' && !doc.hidden) controller.enable('browser_default', true);
        else controller.status('PERMISSION_REQUIRED', 'Microphone permission required');
      }
      return;
    }
    if (stored === 'true') controller.enable('browser_default', true);
    else controller.status('PERMISSION_REQUIRED', 'Microphone permission required');
  }
  function cancelTurn() {
    controller.interrupt(); controller.pending = null; controller.pendingKind = null;
    if (controller.enabled && !doc.hidden) {
      controller.status('STARTING', 'Returning to wake listening…');
      controller.standby();
    } else {
      controller.status(preferred && pausedByVisibility ? 'PAUSED' : 'IDLE', 'Interaction cancelled.');
    }
  }
  function attachControls() {
    const host = (external ? (doc.querySelector('.st-key-hands-free-control') || doc.querySelector('.st-key-vaani-wake-host')) : doc.querySelector('.st-key-copilot-sticky-composer'));
    if (host && toolbar.parentElement !== host) host.append(toolbar);
    const micHost = doc.querySelector('#vaani-manual-mic');
    if (external && micHost && manualMic.parentElement !== micHost) micHost.append(manualMic);
  }
  function setupCopilotScrollAndComposer() {
    const area = doc.querySelector('.st-key-copilot-chat-scroll-area');
    if (!area) return;
    if (!area.dataset.vaaniScrollBound) {
      area.dataset.vaaniScrollBound = 'true';
      area.addEventListener('scroll', () => { userScrolledUp = area.scrollHeight - area.scrollTop - area.clientHeight > 65; }, {passive:true});
    }
    const count = area.querySelectorAll('[data-testid="stChatMessage"]').length;
    if (count > msgCount || !userScrolledUp) area.scrollTop = area.scrollHeight;
    msgCount = count;
  }
  const frame = window.frameElement;
  const scrollObserver = new MutationObserver(() => {
    if (frame && !frame.isConnected) cleanup();
    else { setupCopilotScrollAndComposer(); attachControls(); }
  });
  scrollObserver.observe(doc.body,{childList:true,subtree:true});
  const controller = new VoiceController({
    SR:parent.SpeechRecognition || parent.webkitSpeechRecognition,
    AudioContext:parent.AudioContext || parent.webkitAudioContext,
    installLock:parent.__vaaniVoiceInstallLock || (parent.__vaaniVoiceInstallLock = {active:false}),
    hidden:() => doc.hidden,
    getUserMedia: constraints => navigator.mediaDevices.getUserMedia(constraints),
    id:() => crypto.randomUUID(),
    base64: bytes => { let s = ''; for (let i=0;i<bytes.length;i+=8192) s += String.fromCharCode(...bytes.subarray(i,i+8192)); return btoa(s); },
    trace:(stage, id, kind) => {
      const log = parent.__vaaniVoiceDiagnostics || (parent.__vaaniVoiceDiagnostics = []);
      log.push({stage, event_id:id || null, kind:kind || null});
      if (log.length > 100) log.splice(0, log.length - 100);
      if (parent.console && typeof parent.console.info === 'function') parent.console.info('[Vaani voice]', {stage, event_id:id, kind});
    },
    emit:value => post('streamlit:setComponentValue', {value, dataType:'json'}),
    onAutoplayBlocked:result => {
      if (result && result.audio) blockedAudio = {audio: result.audio, media_type: result.media_type};
      playBlocked.hidden = !blockedAudio;
    },
    status:(state, text) => {
      if (external) {
        const [badgeState, badgeText] = externalStatus(state, text);
        label.textContent = badgeText;
        label.title = String(text || badgeText) + ' · Say Hey Vaani';
        dot.dataset.state = badgeState;
        toolbar.dataset.state = badgeState;
        modeLabel.hidden = true;
        listen.hidden = true;
        install.hidden = true;
        toggle.hidden = true;
        stop.hidden = true;
        allowMic.hidden = !(badgeState === 'PERMISSION_REQUIRED' && preferred);
        playBlocked.hidden = !blockedAudio;
        stopAudio.hidden = badgeState !== 'SPEAKING' && !audio && !nativePlayback;
        cancel.hidden = badgeState !== 'RECORDING';
        const showPref = ['STANDBY', 'PAUSED', 'ERROR', 'UNAVAILABLE'].includes(badgeState) && !controller.installing;
        const isListening = badgeState === 'STANDBY';
        prefSwitch.hidden = !showPref;
        prefSwitch.textContent = isListening ? 'Pause' : (preferred ? 'Resume' : 'Enable Hey Vaani');
        prefSwitch.setAttribute(
          'aria-label',
          isListening
            ? 'Disable automatic Hey Vaani listening'
            : (preferred ? 'Resume automatic Hey Vaani listening' : 'Enable automatic Hey Vaani listening')
        );
        toggle.textContent = isListening ? 'Pause Hey Vaani' : 'Enable Hey Vaani';
        toggle.setAttribute('aria-checked', String(isListening));
        const speaking = badgeState === 'SPEAKING';
        manualMic.textContent = state === 'RECORDING' || speaking ? '\u25A0' : '\u{1F399}';
        manualMic.setAttribute('aria-label', state === 'RECORDING' ? 'Stop recording and send'
          : (speaking ? 'Stop Vaani speaking' : 'Record voice message'));
        manualMic.title = speaking ? 'Stop Vaani speaking' : (state === 'RECORDING' ? 'Stop recording and send' : 'Record voice message');
        renderChatToggle();
      } else {
        label.textContent = text;
        dot.dataset.state = state;
        modeLabel.hidden = false;
        allowMic.hidden = true;
        playBlocked.hidden = true;
        prefSwitch.hidden = true;
        toggle.hidden = true;
        cancel.hidden = state !== 'RECORDING' && state !== 'CAPTURING';
        stop.hidden = state === 'IDLE';
        stopAudio.hidden = state !== 'SPEAKING' && !audio && !nativePlayback;
        listen.hidden = !allowed || controller.enabled;
        listen.disabled = controller.installing;
        install.hidden = !allowed || !controller.installOffered;
        install.disabled = controller.installing;
      }
      mic.dataset.recording = String(state === 'RECORDING');
      mic.textContent = state === 'RECORDING' ? '■' : '🎙';
      mic.setAttribute('aria-label', state === 'RECORDING' ? 'Stop recording and send' : 'Record voice message');
    },
    // Barge-in: Vaani goes silent at once (paused, not discarded) while the
    // server checks who spoke, so nothing plays over the customer.
    duckPlayback:() => {
      if (!audio || audio.paused || audio.ended) return false;
      const el = audio; ducked = el;
      el.pause();                                   // onpause ignores a held answer
      return true;
    },
    // Not the customer after all (noise, another voice): pick the answer up a
    // moment before where it stopped. Resolves when it finishes; null when it
    // can no longer be resumed.
    unduckPlayback:() => {
      const el = ducked; ducked = null;
      if (!el || el !== audio || el.ended) return null;
      try { el.currentTime = Math.max(0, el.currentTime - 0.6); } catch (_) {}
      const finished = new Promise(done => {
        el.addEventListener('ended', () => done(), {once:true});
        el.addEventListener('pause', () => done(), {once:true});
      });
      const started = el.play();
      if (started && started.catch) started.catch(() => { if (audio === el) audio = null; el.dispatchEvent(new Event('pause')); });
      return finished;
    },
    stopPlayback:() => {
      nativePlayback = null;
      ducked = null;
      if (audio) { audio.pause(); if (!audio.isConnected) audio.src = ''; audio = null; }
      if (resolvePlayback) { resolvePlayback(); resolvePlayback = null; }
      doc.querySelectorAll('audio').forEach(el => { el.pause(); el.removeAttribute('autoplay'); });
    },
    play:(encoded, media, eventId) => new Promise((resolve, reject) => {
      blockedAudio = null;
      playBlocked.hidden = true;
      resolvePlayback = resolve;
      // Prefer the reply's visible chat player so there is exactly one copy of
      // the audio and its own pause control really stops what you hear.
      const findVisiblePlayer = () => {
        if (!eventId) return null;
        const marker = doc.querySelector('.vs-audio-marker[data-event="' + String(eventId).replace(/"/g, '') + '"]');
        if (!marker) return null;
        let node = marker.closest('[data-testid="stElementContainer"]') || marker;
        for (let i = 0; i < 6 && node; i++) {
          node = node.nextElementSibling;
          const el = node && node.querySelector && node.querySelector('audio');
          if (el) return el;
        }
        return null;
      };
      const start = el => {
        audio = el;
        el.onended = () => { if (audio === el) audio = null; resolve(); };
        el.onpause = () => { if (audio === el && !el.ended && ducked !== el) { audio = null; if (resolvePlayback) { resolvePlayback(); resolvePlayback = null; } } };
        el.onerror = reject;
        try { el.currentTime = 0; } catch (_) {}
        el.play().catch(reject);
      };
      // The reply's player is rendered in the same rerun as this response, so one
      // lookup suffices; otherwise (e.g. wake greetings) play a private copy.
      const visible = findVisiblePlayer();
      start(visible || new Audio('data:' + (media || 'audio/wav') + ';base64,' + encoded));
    }),
  });
  let resumePrevious = null;
  if (parent.__vaaniVoiceManager) {
    const previous = parent.__vaaniVoiceManager;
    if (previous.enabled && ['STANDBY', 'STARTING'].includes(previous.state) && !doc.hidden)
      resumePrevious = {mode:previous.mode, scope:previous.voiceScope};
    if (typeof previous.dispose === 'function') previous.dispose();
    else if (typeof previous.stop === 'function') previous.stop();
    else if (typeof previous.stopAll === 'function') previous.stopAll();
  }
  if (parent.__vaaniScrollInterval) { parent.clearInterval(parent.__vaaniScrollInterval); parent.__vaaniScrollInterval = null; }
  parent.__vaaniVoiceManager = controller;
  mic.onclick = () => controller.state === 'RECORDING' ? controller.finish() : controller.record();
  listen.onclick = () => { if (allowed) controller.enable(mode, browserConsent); };
  install.onclick = () => { if (allowed) controller.installModel(); };
  // While Vaani speaks, the composer mic becomes a Stop button so audio can be
  // stopped without reaching for the strip at the top of the panel.
  manualMic.onclick = () => {
    if (controller.state === 'SPEAKING' || audio || nativePlayback) { stopAudio.onclick(); return; }
    mic.onclick();
  };
  chatToggle.onclick = () => {
    unlockAudio();
    const on = !controller.conversational;
    setVoiceChat(on);
    if (on && !['PROCESSING', 'SPEAKING', 'RECORDING'].includes(controller.state) && !doc.hidden) {
      controller.record(true);
    } else if (!on && controller.state === 'RECORDING' && controller.automatic) {
      controller.interrupt();
      if (controller.enabled && !doc.hidden) controller.standby();
      else controller.status(preferred ? 'PAUSED' : 'IDLE', 'Voice chat off. Click mic to record.');
    } else {
      controller.status(controller.state, controller.statusText);
    }
  };
  allowMic.onclick = () => {
    unlockAudio();
    preference(true);
    emitPreference(true);
    pausedByVisibility = false;
    controller.enable('browser_default', true);
  };
  playBlocked.onclick = () => {
    unlockAudio();
    const pendingPlay = blockedAudio;
    blockedAudio = null;
    playBlocked.hidden = true;
    if (!pendingPlay || !pendingPlay.audio) return;
    controller.env.stopPlayback();
    controller.stopRecognition();
    controller.status('SPEAKING', 'Assistant speaking');
    controller.env.play(pendingPlay.audio, pendingPlay.media_type).then(() => {
      if (!disposed && controller.enabled && !doc.hidden) controller.standby();
      else if (!disposed) controller.status(preferred ? 'PAUSED' : 'IDLE', 'Paused');
    }).catch(() => {});
  };
  prefSwitch.onclick = () => {
    unlockAudio();
    if (preferred && controller.state === 'STANDBY') {
      preference(false);
      emitPreference(false);
      pausedByVisibility = false;
      controller.stop();
      controller.status('PAUSED', 'Paused');
    } else {
      preference(true);
      emitPreference(true);
      pausedByVisibility = false;
      syncPermissionAndStart('true');
    }
  };
  toggle.onclick = () => prefSwitch.onclick();
  stop.onclick = () => { if (external) { preference(false); emitPreference(false); pausedByVisibility = false; } controller.stop(); };
  stopAudio.onclick = () => {
    controller.env.stopPlayback();
    nativePlayback = null;
    if (controller.state === 'SPEAKING') {
      if (controller.conversational && !doc.hidden) {
        // Voice chat: stopping Vaani means "let me talk", so listen right away.
        controller.record(true);
      } else if (controller.enabled && !doc.hidden) {
        controller.status('STANDBY', 'Audio stopped. Listening for "Hey Vaani"...');
        controller.standby();
      } else {
        controller.status('IDLE', 'Audio stopped. Microphone off.');
      }
    }
    stopAudio.hidden = true;
  };
  cancel.onclick = () => { controller.interrupt(); controller.status(preferred ? 'STARTING' : 'IDLE', 'Recording discarded. Click mic to retry.'); if (controller.enabled) controller.standby(); };
  const onHide = () => {
    if (doc.hidden) {
      if (external) {
        const wasActive = controller.enabled || preferred;
        controller.stop();
        if (preferred && wasActive) {
          pausedByVisibility = true;
          controller.status('PAUSED', 'Paused');
        }
      } else {
        controller.stop();
        controller.status('IDLE', 'Hands-free paused while the tab is hidden. Return and select Start hands-free to reactivate.');
      }
    } else if (external && pausedByVisibility && preferred && allowed && micPermission !== 'denied') {
      pausedByVisibility = false;
      syncPermissionAndStart('true');
    }
  };
  const onText = event => {
    if (event.target.closest('.st-key-floating-assistant-close')) { cancelTurn(); return; }
    if (event.target.closest('.st-key-copilot_send_button') ||
        (event.key === 'Enter' && !event.shiftKey && event.target.closest('.st-key-copilot-composer-pill textarea'))) {
      controller.interrupt(); controller.pending = null; controller.pendingKind = null;
      if (controller.enabled && !doc.hidden) {
        controller.status('STARTING', 'Text sent · Returning to wake listening…'); controller.standby();
      } else controller.status(preferred ? 'PAUSED' : 'IDLE', 'Microphone off. Click mic to record.');
    }
  };
  // Native response/replay controls share the same microphone exclusion rule.
  const onNativePlay = event => {
    if (!event.target.closest || !event.target.closest('.st-key-floating-assistant-dock')) return;
    if (event.target.tagName !== 'AUDIO') return;
    nativePlayback = event.target;
    controller.stopRecognition(); controller.release();
    controller.status('SPEAKING', 'Playing response audio. Wake listening is paused.');
  };
  const onNativeEnd = event => {
    if (nativePlayback !== event.target) return;
    nativePlayback = null;
    if (controller.state === 'SPEAKING' && controller.enabled && !doc.hidden) controller.standby();
  };
  doc.addEventListener('pointerdown', unlockAudio, true);
  doc.addEventListener('keydown', unlockAudio, true);
  doc.addEventListener('play', onNativePlay, true);
  doc.addEventListener('ended', onNativeEnd, true);
  doc.addEventListener('pause', onNativeEnd, true);
  doc.addEventListener('visibilitychange', onHide);
  doc.addEventListener('click', onText, true); doc.addEventListener('keydown', onText, true);
  function cleanup() {
    if (disposed) return;
    disposed = true;
    if (permStatus) { permStatus.onchange = null; permStatus = null; }
    controller.stop(); scrollObserver.disconnect(); toolbar.remove(); manualMic.remove();
    doc.removeEventListener('pointerdown', unlockAudio, true);
    doc.removeEventListener('keydown', unlockAudio, true);
    doc.removeEventListener('play',onNativePlay,true);
    doc.removeEventListener('ended',onNativeEnd,true);
    doc.removeEventListener('pause',onNativeEnd,true);
    doc.removeEventListener('visibilitychange',onHide);
    doc.removeEventListener('click',onText,true); doc.removeEventListener('keydown',onText,true);
    if (parent.__vaaniVoiceManager === controller) delete parent.__vaaniVoiceManager;
  }
  controller.dispose = cleanup;
  window.addEventListener('pagehide', cleanup);
  window.addEventListener('unload', cleanup);
  window.addEventListener('message', event => {
    if (event.source !== parent || event.data.type !== 'streamlit:render') return;
    const args = event.data.args;
    external = !!args.external;
    if (scope && scope !== args.scope) {
      controller.stop(); restored = false; pausedByVisibility = false; micPermission = null; lastPrefEpoch = null;
      if (permStatus) { permStatus.onchange = null; permStatus = null; }
    }
    scope = args.scope;
    controller.voiceScope = scope;
    const nextMode = args.recognition_mode === 'browser_default' ? 'browser_default' : 'on_device';
    const nextConsent = !!args.browser_consent;
    if (mode !== nextMode || (mode === 'browser_default' && browserConsent && !nextConsent)) controller.stop();
    mode = nextMode; browserConsent = nextConsent;
    modeLabel.textContent = mode === 'on_device' ? 'Recognition: strict on-device' : 'Recognition: browser-default (audio may be sent to browser provider)';
    if (allowed && !args.hands_free_allowed) controller.stop();
    allowed = !!args.hands_free_allowed;
    listen.textContent = external ? 'Resume' : 'Start hands-free';
    if (external) {
      autoListenSetting = args.auto_listen_setting !== undefined ? !!args.auto_listen_setting : true;
      if (!restored) {
        restored = true;
        preferenceKey = 'vaani-hands-free:' + args.preference_key;
        chatKey = 'vaani-voice-chat:' + args.preference_key;
        let storedChat = null;
        try { storedChat = parent.localStorage.getItem(chatKey); } catch (_) {}
        // Restoring the switch never opens the microphone by itself; the loop
        // resumes after the next answer or when the switch is tapped.
        controller.conversational = storedChat === 'true'; renderChatToggle();
        lastPrefEpoch = args.auto_listen_epoch !== undefined ? args.auto_listen_epoch : 0;
        let stored = null;
        try { stored = parent.localStorage.getItem(preferenceKey); } catch (_) {}
        preferred = args.auto_listen_epoch > 0 ? autoListenSetting : (stored !== 'false');
        if (!preferred) {
          controller.status('PAUSED', 'Paused');
          if (args.auto_listen_setting !== false) emitPreference(false);
        } else {
          syncPermissionAndStart(stored);
        }
      } else if (args.auto_listen_epoch !== undefined && args.auto_listen_epoch !== lastPrefEpoch) {
        lastPrefEpoch = args.auto_listen_epoch;
        preference(autoListenSetting);
        pausedByVisibility = false;
        if (!preferred) {
          controller.stop();
          controller.status('PAUSED', 'Paused');
        } else {
          syncPermissionAndStart('true');
        }
      }
    } else {
      listen.hidden = !allowed || controller.enabled;
      install.hidden = !allowed || !controller.installOffered;
      toggle.hidden = true;
    }
    if (resumePrevious) {
      const prior = resumePrevious; resumePrevious = null;
      if (!external && allowed && !doc.hidden && prior.scope === scope && prior.mode === mode &&
          (mode !== 'browser_default' || browserConsent)) controller.enable(mode, browserConsent);
    }
    if ((closeEpoch !== null && closeEpoch !== args.close_epoch) ||
        (conversation && conversation !== args.conversation_id)) cancelTurn();
    closeEpoch = args.close_epoch; conversation = args.conversation_id || null;
    attachControls();
    controller.response(args.response);
    post('streamlit:setFrameHeight', {height:external ? 0 : 42});
  });
  controller.status('IDLE','Microphone off. Click mic to record.');
  post('streamlit:componentReady',{apiVersion:1});
})(globalThis);
