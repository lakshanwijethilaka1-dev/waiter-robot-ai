/**
 * Hands-Free Continuous Far-Field Voice Control + HD Male Robot Voice Player
 * Built specifically for Android Phone / Tablet mounted on Robot Siri:
 *   1. echoCancellation:false & noiseSuppression:false (prevents Android 30cm VoIP near-talk mute gate!)
 *   2. 3.6x / 5.2x Far-Field WebAudio Pre-Amp + 85Hz Rumble Filter + DynamicsCompressor Limiter
 *   3. Auto-Calibrating Adaptive Noise-Floor VAD (0.014 threshold @ 45ms loop) + Software Echo Gate
 *   4. Parallel WebSpeech (si-LK) Hint Booster + 16kHz Server Gemini / STT Multimodal Pipeline
 *   5. Dual WebAudio Male DSP + Blob <audio> Fallback (100% immune to Android MediaElement mute)
 */
window.WaiterVoiceController = (function () {
  let audioCtx = null;
  let analyser = null;
  let preAmpNode = null;
  let rawMicStream = null;
  let boostedStream = null;
  let recorder = null;
  let chunks = [];
  let handsFree = false;
  let recording = false;
  let manualTapActive = false;
  let busy = false;
  let postSpeakMuteUntil = 0;
  let ambientNoiseFloor = 0.008;
  let lastLoudTs = 0;
  let recStartTs = 0;
  let vadTimer = null;
  let currentBufSource = null;
  let currentAudioEl = null;

  // Optional parallel browser SpeechRecognition transcript hint (speeds up & reinforces server audio)
  let webSpeechRec = null;
  let latestBrowserHint = '';
  let latestBrowserHintTs = 0;

  const GAIN_PRESETS = [
    { gain: 3.6, label: '3.6× (දුර සවන්දීම)' },
    { gain: 5.2, label: '5.2× (උපරිම මයික් බලය)' },
    { gain: 2.0, label: '2.0× (සාමාන්‍ය)' },
  ];
  let gainIdx = 0;

  let cfg = {
    buttonId: 'voiceToggleBtn',
    talkNowButtonId: '',
    gainButtonId: '',
    meterBarId: '',
    statusId: 'voiceStatusText',
    surface: 'robot_head',
    getTableId: () => 1,
    getCart: () => [],
    onResponse: () => {},
    onMicLevel: () => {},
    onStateChange: () => {},
  };

  function getSupportedAudioMime() {
    if (!window.MediaRecorder) return '';
    const types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg'];
    for (const t of types) {
      try {
        if (MediaRecorder.isTypeSupported(t)) return t;
      } catch (_) {}
    }
    return '';
  }

  function setStatus(label, stateName) {
    const btn = document.getElementById(cfg.buttonId);
    if (btn) {
      btn.textContent = handsFree ? '🟢 ස්වයංක්‍රීය හඬ: ON' : '🎤 කටහඬ පාලනය ON කරන්න';
      btn.dataset.vstate = handsFree ? (stateName || 'listening') : '';
    }
    const talkBtn = cfg.talkNowButtonId ? document.getElementById(cfg.talkNowButtonId) : null;
    if (talkBtn) {
      talkBtn.textContent = recording ? '⏹️ අසමින් සිටී (යවන්න ඔබන්න)' : '🎙️ දැන් කතා කරන්න';
      talkBtn.dataset.vstate = recording ? 'recording' : '';
    }
    const st = document.getElementById(cfg.statusId);
    if (st) st.textContent = label;
    cfg.onStateChange(stateName || '', label);
  }

  function stopPlayback() {
    if (currentBufSource) {
      try { currentBufSource.stop(); } catch (_) {}
      currentBufSource = null;
    }
    if (currentAudioEl) {
      try { currentAudioEl.pause(); } catch (_) {}
      currentAudioEl = null;
    }
  }

  function startParallelWebSpeechHint() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR || webSpeechRec) return;
    try {
      webSpeechRec = new SR();
      webSpeechRec.continuous = true;
      webSpeechRec.interimResults = true;
      webSpeechRec.lang = 'si-LK';
      webSpeechRec.onresult = (ev) => {
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const t = (ev.results[i][0].transcript || '').trim();
          if (t) {
            latestBrowserHint = t;
            latestBrowserHintTs = Date.now();
            // If MediaRecorder wasn't available at all, dispatch final WebSpeech directly
            if (!boostedStream && ev.results[i].isFinal && handsFree && !busy) {
              sendTextTurn(t);
            }
          }
        }
      };
      webSpeechRec.onend = () => {
        if (handsFree) {
          setTimeout(() => {
            try { webSpeechRec.start(); } catch (_) {}
          }, 300);
        }
      };
      webSpeechRec.onerror = () => {};
      webSpeechRec.start();
    } catch (_) {}
  }

  function buildBoostedMicGraph(rawStream) {
    rawMicStream = rawStream;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!audioCtx) audioCtx = new AC();
    try {
      const src = audioCtx.createMediaStreamSource(rawStream);
      // Cut <85Hz wheel/table rumble before high-gain boost
      const hp = audioCtx.createBiquadFilter();
      hp.type = 'highpass';
      hp.frequency.value = 85;

      preAmpNode = audioCtx.createGain();
      preAmpNode.gain.value = GAIN_PRESETS[gainIdx].gain;

      const comp = audioCtx.createDynamicsCompressor();
      comp.threshold.value = -14;
      comp.knee.value = 10;
      comp.ratio.value = 4.0;
      comp.attack.value = 0.003;
      comp.release.value = 0.15;

      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;

      const dest = audioCtx.createMediaStreamDestination();
      src.connect(hp);
      hp.connect(preAmpNode);
      preAmpNode.connect(comp);
      comp.connect(analyser);
      comp.connect(dest);

      // Verify destination has live audio track; fallback to rawStream if browser doesn't support MediaStreamDestination recording
      boostedStream = dest.stream && dest.stream.getAudioTracks().length ? dest.stream : rawStream;
    } catch (_) {
      boostedStream = rawStream;
    }
    startVadLoop();
  }

  async function attachExistingAudioStream(rawStream) {
    if (!rawStream || !rawStream.getAudioTracks().length) return false;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!audioCtx) audioCtx = new AC();
    await audioCtx.resume();
    buildBoostedMicGraph(rawStream);
    handsFree = true;
    postSpeakMuteUntil = Date.now() + 900;
    startParallelWebSpeechHint();
    setStatus('🎙️ සජීවීව අසාගෙන සිටී — කෙලින්ම කතා කරන්න!', 'listening');
    return true;
  }

  async function ensureMic() {
    if (boostedStream) {
      if (audioCtx && audioCtx.state === 'suspended') {
        try { await audioCtx.resume(); } catch (_) {}
      }
      return true;
    }
    if (location.protocol !== 'https:' && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') {
      const httpsTarget = `https://${location.hostname}:8443${location.pathname}${location.search}`;
      location.href = httpsTarget;
      return false;
    }
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!audioCtx) audioCtx = new AC();
      await audioCtx.resume();

      // CRITICAL ON ANDROID: echoCancellation:false & noiseSuppression:false prevents Android's 30cm VoIP mute gate!
      let rawStream = null;
      try {
        rawStream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: true,
            channelCount: 1,
          },
        });
      } catch (_) {
        rawStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      }
      buildBoostedMicGraph(rawStream);
      startParallelWebSpeechHint();
      return true;
    } catch (err) {
      setStatus('⚠️ මයික් අවසරය ලබා දෙන්න (Allow Microphone)', 'error');
      alert('මයික්‍රොෆෝනය ක්‍රියාත්මක කිරීමට Chrome හි Lock/Site Settings -> Microphone -> Allow ලබා දෙන්න.\n(' + err.message + ')');
      return false;
    }
  }

  async function playMaleRobotAudio(b64, replyText, audioMime) {
    if (!b64) return;
    postSpeakMuteUntil = Date.now() + 12000;
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const rawBuf = bytes.buffer;

    // Path 1: WebAudio Male Robot DSP (175Hz warmth + 3.1kHz clarity)
    if (audioCtx) {
      try {
        await audioCtx.resume();
        const decoded = await audioCtx.decodeAudioData(rawBuf.slice(0));
        await new Promise((resolve) => {
          const src = audioCtx.createBufferSource();
          src.buffer = decoded;
          currentBufSource = src;

          const bass = audioCtx.createBiquadFilter();
          bass.type = 'lowshelf';
          bass.frequency.value = 175;
          bass.gain.value = 4.0;

          const clar = audioCtx.createBiquadFilter();
          clar.type = 'peaking';
          clar.frequency.value = 3000;
          clar.Q.value = 0.85;
          clar.gain.value = 3.5;

          const outGain = audioCtx.createGain();
          outGain.gain.value = 1.4;

          src.connect(bass);
          bass.connect(clar);
          clar.connect(outGain);
          outGain.connect(audioCtx.destination);
          src.onended = () => {
            if (currentBufSource === src) currentBufSource = null;
            postSpeakMuteUntil = Date.now() + 450;
            resolve();
          };
          src.start(0);
        });
        return;
      } catch (_) {}
    }

    // Path 2: Clean Blob URL <audio> fallback
    try {
      const mime = audioMime || (b64.startsWith('UklGR') ? 'audio/wav' : 'audio/mpeg');
      const url = URL.createObjectURL(new Blob([rawBuf], { type: mime }));
      await new Promise((resolve) => {
        const audio = new Audio(url);
        currentAudioEl = audio;
        const done = () => {
          URL.revokeObjectURL(url);
          if (currentAudioEl === audio) currentAudioEl = null;
          postSpeakMuteUntil = Date.now() + 450;
          resolve();
        };
        audio.onended = done;
        audio.onerror = done;
        audio.play().catch(done);
      });
    } catch (_) {
      postSpeakMuteUntil = Date.now() + 350;
    }
  }

  function startRecordingPhrase(isManualTap = false) {
    if (!boostedStream || recording) return;
    if (isManualTap && busy) {
      stopPlayback();
      busy = false;
    }
    if (busy) return;
    if (!isManualTap && Date.now() < postSpeakMuteUntil) return;

    manualTapActive = !!isManualTap;
    chunks = [];
    latestBrowserHint = '';
    const mime = getSupportedAudioMime();
    try {
      recorder = mime
        ? new MediaRecorder(boostedStream, { mimeType: mime, audioBitsPerSecond: 64000 })
        : new MediaRecorder(boostedStream);
    } catch (_) {
      try {
        recorder = new MediaRecorder(rawMicStream || boostedStream);
      } catch (e2) {
        return;
      }
    }

    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };

    recorder.onstop = async () => {
      recording = false;
      const wasManual = manualTapActive;
      manualTapActive = false;
      const dur = Date.now() - recStartTs;
      const totalBytes = chunks.reduce((acc, b) => acc + (b.size || 0), 0);
      const hintFresh = (Date.now() - latestBrowserHintTs < 6000) ? latestBrowserHint.trim() : '';

      if ((!chunks.length || dur < 260 || totalBytes < 350) && !hintFresh) {
        setStatus(
          handsFree ? '🎙️ සජීවීව අසාගෙන සිටී — කතා කරන්න...' : '🎤 කටහඬ පාලනය ON කරන්න',
          handsFree ? 'listening' : ''
        );
        return;
      }

      busy = true;
      setStatus(hintFresh ? `🧠 "${hintFresh}"...` : '🧠 රොබෝ සිරි හඬ හඳුනාගනිමින්...', 'thinking');
      const blob = new Blob(chunks, { type: recorder.mimeType || mime || 'audio/webm' });
      const fd = new FormData();
      if (totalBytes >= 300) fd.append('audio', blob, 'voice.webm');
      if (hintFresh) fd.append('text_hint', hintFresh);
      if (wasManual) fd.append('manual_tap', '1');
      fd.append('surface', cfg.surface);
      fd.append('table_id', String(cfg.getTableId() || 1));
      fd.append('cart', JSON.stringify(cfg.getCart() || []));

      try {
        const res = await fetch('/api/voice_audio', { method: 'POST', body: fd });
        const data = await res.json();
        if (data && !data.ignore) {
          cfg.onResponse(data);
          if (data.audio_b64) {
            setStatus('🔊 ' + (data.reply || '').slice(0, 40), 'speaking');
            await playMaleRobotAudio(data.audio_b64, data.reply, data.audio_mime);
          }
        }
      } catch (_) {}

      busy = false;
      postSpeakMuteUntil = Math.max(postSpeakMuteUntil, Date.now() + 320);
      setStatus(
        handsFree ? '🎙️ සජීවීව අසාගෙන සිටී — කතා කරන්න...' : '🎤 කටහඬ පාලනය ON කරන්න',
        handsFree ? 'listening' : ''
      );
    };

    recStartTs = Date.now();
    lastLoudTs = Date.now();
    recording = true;
    recorder.start(100);
    setStatus('🔴 ඔබ කතා කරනවා ඇසේ — දිගටම කියන්න...', 'recording');
  }

  function stopRecordingPhrase() {
    if (recorder && recording && recorder.state !== 'inactive') {
      try { recorder.stop(); } catch (_) {}
    }
  }

  function startVadLoop() {
    if (vadTimer) clearInterval(vadTimer);
    const timeBuf = new Uint8Array(256);
    vadTimer = setInterval(() => {
      if (!analyser) return;
      analyser.getByteTimeDomainData(timeBuf);
      let sumSq = 0;
      for (let i = 0; i < timeBuf.length; i++) {
        const v = (timeBuf[i] - 128) / 128;
        sumSq += v * v;
      }
      const rms = Math.sqrt(sumSq / timeBuf.length);
      const pct = Math.max(4, Math.min(100, Math.round(rms * 560)));
      cfg.onMicLevel(pct);
      if (cfg.meterBarId) {
        const bar = document.getElementById(cfg.meterBarId);
        if (bar) {
          bar.style.width = pct + '%';
          bar.style.background = recording ? '#ef4444' : (pct > 18 ? '#22c55e' : '#00e5ff');
        }
      }

      const now = Date.now();
      if (busy || now < postSpeakMuteUntil) return;
      if (!handsFree && !recording) return;

      // Continuously track room ambient noise floor when not speaking
      if (!recording && rms < ambientNoiseFloor * 1.9) {
        ambientNoiseFloor = Math.max(0.004, ambientNoiseFloor * 0.96 + rms * 0.04);
      }
      // Sensitive Far-Field threshold (hears conversational speech 0.5m - 2.5m away!)
      const dynamicThreshold = Math.max(0.014, Math.min(0.068, ambientNoiseFloor * 1.85 + 0.007));

      if (rms > dynamicThreshold) {
        lastLoudTs = now;
        if (!recording && handsFree) startRecordingPhrase(false);
      } else if (recording) {
        const silenceWait = (manualTapActive && (now - recStartTs < 2600)) ? 1900 : 980;
        if (now - lastLoudTs > silenceWait || now - recStartTs > 10500) {
          stopRecordingPhrase();
        }
      }
    }, 45);
  }

  async function sendTextTurn(text) {
    if (!text || !text.trim()) return;
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) audioCtx = new AC();
    }
    if (audioCtx && audioCtx.state === 'suspended') {
      try { await audioCtx.resume(); } catch (_) {}
    }
    busy = true;
    setStatus(`🧠 "${text.trim().slice(0, 28)}"...`, 'thinking');
    try {
      const fd = new FormData();
      fd.append('text_hint', text.trim());
      fd.append('surface', cfg.surface);
      fd.append('table_id', String(cfg.getTableId() || 1));
      fd.append('cart', JSON.stringify(cfg.getCart() || []));
      const res = await fetch('/api/voice_audio', { method: 'POST', body: fd });
      const data = await res.json();
      if (data && !data.ignore) {
        cfg.onResponse(data);
        if (data.audio_b64) {
          setStatus('🔊 ' + (data.reply || '').slice(0, 40), 'speaking');
          await playMaleRobotAudio(data.audio_b64, data.reply, data.audio_mime);
        }
      }
    } catch (_) {}
    busy = false;
    setStatus(
      handsFree ? '🎙️ සජීවීව අසාගෙන සිටී — කතා කරන්න...' : '🎤 කටහඬ පාලනය ON කරන්න',
      handsFree ? 'listening' : ''
    );
  }

  async function enableHandsFree() {
    const ok = await ensureMic();
    if (!ok) return false;
    handsFree = true;
    postSpeakMuteUntil = Date.now() + 500;
    startParallelWebSpeechHint();
    setStatus('🎙️ සජීවීව අසාගෙන සිටී — කෙලින්ම කතා කරන්න!', 'listening');
    return true;
  }

  async function toggleHandsFree() {
    if (!handsFree) {
      return enableHandsFree();
    }
    handsFree = false;
    if (recording) stopRecordingPhrase();
    if (webSpeechRec) {
      try { webSpeechRec.stop(); } catch (_) {}
    }
    setStatus('🎤 කටහඬ පාලනය OFF (නැවත ON කිරීමට ඔබන්න)', '');
    return false;
  }

  async function tapToTalkNow() {
    const ok = await ensureMic();
    if (!ok) return;
    handsFree = true;
    if (recording) {
      stopRecordingPhrase();
    } else {
      startRecordingPhrase(true);
    }
  }

  function cycleMicGain() {
    gainIdx = (gainIdx + 1) % GAIN_PRESETS.length;
    const p = GAIN_PRESETS[gainIdx];
    if (preAmpNode) preAmpNode.gain.value = p.gain;
    const gBtn = cfg.gainButtonId ? document.getElementById(cfg.gainButtonId) : null;
    if (gBtn) gBtn.textContent = '🎚️ මයික්: ' + p.label;
    return p;
  }

  function holdEchoMute(ms) {
    postSpeakMuteUntil = Math.max(postSpeakMuteUntil, Date.now() + (ms || 1500));
  }

  function init(options) {
    cfg = Object.assign(cfg, options || {});
    const btn = document.getElementById(cfg.buttonId);
    if (btn) btn.addEventListener('click', () => toggleHandsFree());
    const talkBtn = cfg.talkNowButtonId ? document.getElementById(cfg.talkNowButtonId) : null;
    if (talkBtn) talkBtn.addEventListener('click', () => tapToTalkNow());
    const gBtn = cfg.gainButtonId ? document.getElementById(cfg.gainButtonId) : null;
    if (gBtn) gBtn.addEventListener('click', () => cycleMicGain());
  }

  return {
    init,
    attachExistingAudioStream,
    enableHandsFree,
    toggleHandsFree,
    tapToTalkNow,
    cycleMicGain,
    sendTextTurn,
    playMaleRobotAudio,
    holdEchoMute,
    isHandsFree: () => handsFree,
  };
})();
