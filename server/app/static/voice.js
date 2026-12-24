const byId = id => document.getElementById(id);
const callButton = byId('call');
const muteButton = byId('mute');
const status = byId('status');
let activeCall;

function stopPlayback(call) {
  call.playing = false;
  for (const source of call.outputs) {
    source.stop();
  }
  call.outputs.clear();
  call.nextAudio = 0;
}

function closeCall(call, message) {
  if (activeCall !== call) return;
  activeCall = undefined;
  call.socket?.close();
  call.input?.getTracks().forEach(track => track.stop());
  stopPlayback(call);
  void call.context.close();
  callButton.textContent = '接通';
  muteButton.disabled = true;
  updateEnrollment(false, []);
  status.textContent = message;
  byId('speaker').textContent = '';
}

function playFrame(call, data) {
  if (!call.playing || data.byteLength % 2) return;
  const frame = new Int16Array(data);
  const buffer = call.context.createBuffer(1, frame.length, 16000);
  const audio = buffer.getChannelData(0);
  for (let index = 0; index < frame.length; index++) audio[index] = frame[index] / 32768;
  const source = call.context.createBufferSource();
  source.buffer = buffer;
  source.connect(call.context.destination);
  source.onended = () => {
    source.disconnect();
    call.outputs.delete(source);
  };
  call.outputs.add(source);
  call.nextAudio = Math.max(call.context.currentTime + 0.025, call.nextAudio);
  source.start(call.nextAudio);
  call.nextAudio += buffer.duration;
}

function updateEnrollment(ready, names) {
  const labels = byId('labels');
  labels.replaceChildren(...names.map(name => new Option(name, name)));
  byId('enroll-start').disabled = !ready;
  byId('enroll-cancel').disabled = !ready;
  byId('delete').disabled = !ready || !names.length;
}

function handleEvent(call, event) {
  switch (event.type) {
    case 'ready':
      call.ready = true;
      muteButton.disabled = false;
      status.textContent = '已接通，可以说话。';
      updateEnrollment(true, event.labels);
      break;
    case 'speech.start':
      status.textContent = '正在听…';
      break;
    case 'speech.final':
      byId('speaker').textContent = event.speaker ? '说话人 · ' + event.speaker : '说话人未识别';
      status.textContent = '正在处理…';
      break;
    case 'playback.start':
      call.playing = true;
      status.textContent = 'Phoeyain 正在说话…';
      break;
    case 'playback.stop':
      stopPlayback(call);
      break;
    case 'playback.end':
      call.playing = false;
      status.textContent = '已接通';
      break;
    case 'turn.complete':
      status.textContent = event.decision === 'reply' ? '已接通' : 'Phoeyain 保持沉默。';
      break;
    case 'enrollment.started':
      status.textContent = '请自然说话，累计至少四秒。';
      break;
    case 'enrollment.progress':
      status.textContent = '已采集 ' + event.seconds + ' 秒，请继续。';
      break;
    case 'enrollment.saved':
      updateEnrollment(true, event.labels);
      status.textContent = '已登记 ' + event.label;
      break;
    case 'enrollment.labels':
      updateEnrollment(true, event.labels);
      status.textContent = '已接通';
      break;
    case 'enrollment.error':
    case 'turn.error':
    case 'error':
      status.textContent = event.message;
      if (event.type === 'error') call.error = event.message;
      break;
  }
}

async function startCall() {
  const context = new AudioContext({sampleRate: 16000, latencyHint: 'interactive'});
  const call = {context, outputs: new Set(), nextAudio: 0};
  activeCall = call;
  callButton.textContent = '挂断';
  status.textContent = '正在打开麦克风…';
  try {
    await context.resume();
    if (activeCall !== call) return;
    call.input = await navigator.mediaDevices.getUserMedia({
      audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true},
    });
    if (activeCall !== call) {
      call.input.getTracks().forEach(track => track.stop());
      return;
    }
    await context.audioWorklet.addModule('/static/voice-capture.js');
    if (activeCall !== call) return;
    if (context.sampleRate !== 16000) throw new Error('当前设备无法打开 16 kHz 音频。');
    const url = new URL('/voice/audio', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(url);
    call.socket = socket;
    socket.binaryType = 'arraybuffer';
    socket.onmessage = ({data}) => {
      if (activeCall !== call) return;
      if (typeof data === 'string') handleEvent(call, JSON.parse(data));
      else playFrame(call, data);
    };
    socket.onclose = () => closeCall(call, call.error || '通话已断开。');
    const capture = new AudioWorkletNode(context, 'voice-pcm-capture');
    capture.port.onmessage = ({data}) => {
      if (activeCall !== call || !call.ready || socket.readyState !== WebSocket.OPEN) return;
      if (socket.bufferedAmount > 16 * 1024) {
        closeCall(call, '音频上行积压，请重新接通。');
        return;
      }
      socket.send(data);
    };
    context.createMediaStreamSource(call.input).connect(capture).connect(context.destination);
    status.textContent = '正在连接服务器语音模块…';
  } catch (error) {
    closeCall(call, error.message || '无法启动语音设备。');
  }
}

function control(data) {
  if (activeCall?.ready && activeCall.socket.readyState === WebSocket.OPEN) {
    activeCall.socket.send(JSON.stringify(data));
  }
}

callButton.addEventListener('click', () => {
  if (activeCall) closeCall(activeCall, '已挂断');
  else void startCall().catch(error => { status.textContent = error.message; });
});
muteButton.addEventListener('click', () => {
  if (!activeCall?.input) return;
  const track = activeCall.input.getAudioTracks()[0];
  track.enabled = !track.enabled;
  muteButton.textContent = track.enabled ? '静音麦克风' : '取消静音';
});
byId('enroll').addEventListener('submit', event => {
  event.preventDefault();
  control({type: 'enrollment.begin', label: byId('label').value});
});
byId('enroll-cancel').addEventListener('click', () => control({type: 'enrollment.cancel'}));
byId('delete').addEventListener('click', () => control({type: 'enrollment.delete', label: byId('labels').value}));
window.addEventListener('pagehide', () => {
  if (activeCall) closeCall(activeCall, '已挂断');
});
