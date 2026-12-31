/**
 * Hands-Free Continuous Far-Field Voice Control + HD Male Robot Voice Player
 * Works across ALL screens:
 *   - Robot Face & Head ("robot_head")
 *   - Full 56-Item Customer Menu ("menu")
 *   - Kitchen Order & Robot Dispatch KDS ("kitchen")
 */
window.WaiterVoiceController = (function () {
  let audioCtx = null;
  let analyser = null;
  let boostedStream = null;
  let recorder = null;
  let chunks = [];
  let handsFree = false;
  let recording = false;
  let busy = false;
  let lastLoudTs = 0;
  let recStartTs = 0;
  let vadTimer = null;
  let cfg = {
    buttonId: 'voiceToggleBtn',
    statusId: 'voiceStatusText',
    surface: 'robot_head',
    getTableId: () => 1,
    getCart: () => [],
    onResponse: () => {},
    onMicLevel: () => {},
  };

  function setStatus(label, stateClass) {
    const btn = document.getElementById(cfg.buttonId);
    if (btn) {
      btn.textContent = label;
      btn.dataset.vstate = stateClass || '';
    }
    const st = document.getElementById(cfg.statusId);
    if (st) st.textContent = label;
  }

  async function ensureMic() {
    if (boostedStream) return true;
    if (location.protocol !== 'https:' && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') {
      const httpsTarget = `https://${location.hostname}:8443${location.pathname}${location.search}`;
      if (confirm('කටහඬ (Microphone) ක්‍රියාත්මක කිරීමට ආරක්ෂිත HTTPS පිටුවට දැන් මාරු වන්නද?')) {
        location.href = httpsTarget;
      }
      return false;
    }
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      audioCtx = new AC();
      await audioCtx.resume();
      const rawStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });
      const src = audioCtx.createMediaStreamSource(rawStream);
      const hp = audioCtx.createBiquadFilter();
      hp.type = 'highpass';
      hp.frequency.value = 85;
      const preAmp = audioCtx.createGain();
      preAmp.gain.value = 3.2; // 3.2x Far-Field mic boost for 1-2.5m distance
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      const dest = audioCtx.createMediaStreamDestination();

      src.connect(hp);
      hp.connect(preAmp);
      preAmp.connect(analyser);
      preAmp.connect(dest);
      boostedStream = dest.stream;
      startVadLoop();
      return true;
    } catch (err) {
      alert('මයික්‍රොෆෝන අවසරය ලබා දෙන්න (Allow Microphone): ' + err.message);
      return false;
    }
  }

  async function playMaleRobotAudio(b64, replyText) {
    if (!b64 || !audioCtx) return;
    try {
      await audioCtx.resume();
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const decoded = await audioCtx.decodeAudioData(bytes.buffer.slice(0));
      await new Promise((resolve) => {
        const src = audioCtx.createBufferSource();
        src.buffer = decoded;
        // 175Hz masculine warmth + 3.1kHz vocal clarity boost
        const bass = audioCtx.createBiquadFilter();
        bass.type = 'lowshelf';
        bass.frequency.value = 175;
        bass.gain.value = 3.5;
        const clar = audioCtx.createBiquadFilter();
        clar.type = 'peaking';
        clar.frequency.value = 3100;
        clar.Q.value = 0.85;
        clar.gain.value = 4.0;
        const outGain = audioCtx.createGain();
        outGain.gain.value = 1.35;

        src.connect(bass);
        bass.connect(clar);
        clar.connect(outGain);
        outGain.connect(audioCtx.destination);
        src.onended = resolve;
        src.start(0);
      });
    } catch (_) {}
  }

  function startRecordingPhrase() {
    if (!boostedStream || recording || busy) return;
    chunks = [];
    try {
      recorder = new MediaRecorder(boostedStream);
    } catch (e) {
      return;
    }
    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };
    recorder.onstop = async () => {
      recording = false;
      const dur = Date.now() - recStartTs;
      if (!chunks.length || dur < 320) {
        setStatus(handsFree ? '🎙️ සජීවී හඬ: අසාගෙන සිටී...' : '🎤 කටහඬ පාලනය ON කරන්න', handsFree ? 'listening' : '');
        return;
      }
      busy = true;
      setStatus('🧠 රොබෝ සිරි සිතමින්...', 'thinking');
      const blob = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' });
      const fd = new FormData();
      fd.append('audio', blob, 'voice.webm');
      fd.append('surface', cfg.surface);
      fd.append('table_id', String(cfg.getTableId() || 1));
      fd.append('cart', JSON.stringify(cfg.getCart() || []));

      try {
        const res = await fetch('/api/voice_audio', { method: 'POST', body: fd });
        const data = await res.json();
        if (data && !data.ignore) {
          cfg.onResponse(data);
          if (data.audio_b64) {
            setStatus('🔊 ' + (data.reply || '').slice(0, 34), 'speaking');
            await playMaleRobotAudio(data.audio_b64, data.reply);
          }
        }
      } catch (_) {}
      setTimeout(() => {
        busy = false;
        setStatus(handsFree ? '🎙️ සජීවී හඬ: අසාගෙන සිටී...' : '🎤 කටහඬ පාලනය ON කරන්න', handsFree ? 'listening' : '');
      }, 280);
    };

    recStartTs = Date.now();
    lastLoudTs = Date.now();
    recording = true;
    recorder.start(100);
    setStatus('🔴 කතා කරන්න (අසමින් සිටී)...', 'recording');
  }

  function stopRecordingPhrase() {
    if (recorder && recording && recorder.state !== 'inactive') {
      try { recorder.stop(); } catch (_) {}
    }
  }

  function startVadLoop() {
    if (vadTimer) clearInterval(vadTimer);
    const timeBuf = new Uint8Array(128);
    vadTimer = setInterval(() => {
      if (!analyser) return;
      analyser.getByteTimeDomainData(timeBuf);
      let sumSq = 0;
      for (let i = 0; i < timeBuf.length; i++) {
        const v = (timeBuf[i] - 128) / 128;
        sumSq += v * v;
      }
      const rms = Math.sqrt(sumSq / timeBuf.length);
      cfg.onMicLevel(Math.min(100, Math.round(rms * 320)));

      if (!handsFree || busy) return;
      const now = Date.now();
      if (rms > 0.042) {
        lastLoudTs = now;
        if (!recording) startRecordingPhrase();
      } else if (recording && (now - lastLoudTs > 950 || now - recStartTs > 9500)) {
        stopRecordingPhrase();
      }
    }, 70);
  }

  async function sendTextTurn(text) {
    if (!text || !text.trim()) return;
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) audioCtx = new AC();
    }
    busy = true;
    setStatus('🧠 රොබෝ සිරි සිතමින්...', 'thinking');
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
          setStatus('🔊 ' + (data.reply || '').slice(0, 34), 'speaking');
          await playMaleRobotAudio(data.audio_b64, data.reply);
        }
      }
    } catch (_) {}
    busy = false;
    setStatus(handsFree ? '🎙️ සජීවී හඬ: අසාගෙන සිටී...' : '🎤 කටහඬ පාලනය ON කරන්න', handsFree ? 'listening' : '');
  }

  async function enableHandsFree() {
    const ok = await ensureMic();
    if (!ok) return false;
    handsFree = true;
    setStatus('🎙️ සජීවී හඬ: අසාගෙන සිටී...', 'listening');
    return true;
  }

  async function toggleHandsFree() {
    if (!handsFree) {
      return enableHandsFree();
    }
    handsFree = false;
    if (recording) stopRecordingPhrase();
    setStatus('🎤 කටහඬ පාලනය ON කරන්න', '');
    return false;
  }

  function init(options) {
    cfg = Object.assign(cfg, options || {});
    const btn = document.getElementById(cfg.buttonId);
    if (btn) {
      btn.addEventListener('click', () => toggleHandsFree());
    }
  }

  return {
    init,
    enableHandsFree,
    toggleHandsFree,
    sendTextTurn,
    playMaleRobotAudio,
    isHandsFree: () => handsFree,
  };
})();
