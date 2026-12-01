// Wrong Number simulator: a fake phone (hook, rotary dial, handset mic/earpiece)
// and a fake TV channel knob. It speaks the same WebSocket protocol as the real
// phone-agent and tv-agent on the Raspberry Pis, so the brain can't tell the difference.

const NS = "http://www.w3.org/2000/svg";
const $ = (id) => document.getElementById(id);
const wsURL = (path) => `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${path}`;

// ---------------------------------------------------------------- log
function log(text, cls = "") {
  const li = document.createElement("li");
  li.className = cls;
  li.textContent = `${new Date().toLocaleTimeString([], { hour12: false })}  ${text}`;
  $("log").append(li);
  while ($("log").children.length > 200) $("log").firstChild.remove();
}

// ---------------------------------------------------------------- sockets
function socket(path, onMessage, connEl, onOpen) {
  let ws;
  let retry = 500;
  const api = { send: (msg) => ws && ws.readyState === 1 && ws.send(JSON.stringify(msg)) };
  (function open() {
    ws = new WebSocket(wsURL(path));
    ws.onopen = () => { retry = 500; connEl.classList.add("on"); connEl.textContent = connEl.textContent.replace("○", "●"); onOpen && onOpen(); };
    ws.onmessage = (e) => onMessage(JSON.parse(e.data));
    ws.onclose = () => {
      connEl.classList.remove("on");
      connEl.textContent = connEl.textContent.replace("●", "○");
      setTimeout(open, (retry = Math.min(retry * 2, 5000)));
    };
  })();
  return api;
}

// ---------------------------------------------------------------- audio out (earpiece)
let actx;
const ctx = () => (actx ??= new AudioContext());
let current = null; // { el, id }

function stopAudio() {
  if (current) { current.el.pause(); current.el.src = ""; current = null; }
  $("audio-now").textContent = "silent";
}

function playSound(msg) {
  stopAudio();
  const el = new Audio(msg.url);
  el.loop = !!msg.loop;
  current = { el, id: msg.id };
  $("audio-now").textContent = `♪ ${msg.url.split("/").pop()}`;
  el.onended = () => {
    if (current && current.el === el) { current = null; $("audio-now").textContent = "silent"; }
    phoneSend({ type: "play_done", id: msg.id });
  };
  el.play().catch((err) => {
    log(`audio blocked: ${err.message}`, "err");
    phoneSend({ type: "play_done", id: msg.id });
  });
}

function pulseClick() {
  const c = ctx();
  const buf = c.createBuffer(1, c.sampleRate * 0.015, c.sampleRate);
  const d = buf.getChannelData(0);
  for (let i = 0; i < d.length; i++) d[i] = (Math.random() * 2 - 1) * Math.exp(-i / (c.sampleRate * 0.002)) * 0.4;
  const src = c.createBufferSource();
  src.buffer = buf;
  src.connect(c.destination);
  src.start();
}

// ---------------------------------------------------------------- recording (handset mic)
let micStream = null;
let rec = null; // { recorder, chunks, id, started, stopTimer, raf, resolve }

async function getMic() {
  if (micStream) return micStream;
  try {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch (err) {
    log(`no microphone (${err.message}); will upload silence`, "err");
    micStream = null;
  }
  return micStream;
}

function silentWav(seconds = 1, rate = 16000) {
  const n = seconds * rate;
  const buf = new ArrayBuffer(44 + n * 2);
  const v = new DataView(buf);
  const w = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, n * 2, true);
  return new Blob([buf], { type: "audio/wav" });
}

async function startRecording(msg) {
  const stream = await getMic();
  const id = msg.id;
  const started = performance.now();
  $("rec").hidden = false;

  if (!stream) {
    rec = { id, started, fake: true };
    tickRecording(msg);
    return;
  }

  const recorder = new MediaRecorder(stream);
  const chunks = [];
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  recorder.onstop = () => finishRecording(new Blob(chunks, { type: recorder.mimeType }), id, started);
  recorder.start(250);

  const analyser = ctx().createAnalyser();
  analyser.fftSize = 2048;
  ctx().createMediaStreamSource(stream).connect(analyser);
  rec = { id, started, recorder, analyser, spoke: false, lastLoud: performance.now() };
  log(`recording ${id} (max ${msg.max_s}s, stops after ${msg.silence_stop_s}s of silence)`);
  tickRecording(msg);
}

function tickRecording(msg) {
  if (!rec) return;
  const elapsed = (performance.now() - rec.started) / 1000;
  $("rec-time").textContent = `${elapsed.toFixed(0)}s`;
  if (rec.analyser) {
    const data = new Float32Array(rec.analyser.fftSize);
    rec.analyser.getFloatTimeDomainData(data);
    const rms = Math.sqrt(data.reduce((s, x) => s + x * x, 0) / data.length);
    $("level").value = rms;
    if (rms > 0.02) { rec.spoke = true; rec.lastLoud = performance.now(); }
    const quietFor = (performance.now() - rec.lastLoud) / 1000;
    if (rec.spoke && quietFor > msg.silence_stop_s) return stopRecording("silence");
  }
  if (elapsed > msg.max_s) return stopRecording("max length");
  rec.raf = requestAnimationFrame(() => tickRecording(msg));
}

function stopRecording(reason, { upload = true } = {}) {
  if (!rec) return;
  const r = rec;
  rec = null;
  cancelAnimationFrame(r.raf);
  $("rec").hidden = true;
  log(`recording stopped (${reason})`);
  if (!upload) { r.discard = true; if (r.recorder && r.recorder.state !== "inactive") { r.recorder.onstop = null; r.recorder.stop(); } return; }
  if (r.fake) finishRecording(silentWav(), r.id, r.started);
  else r.recorder.stop();
}

async function finishRecording(blob, id, started) {
  const duration = (performance.now() - started) / 1000;
  const ext = blob.type.includes("wav") ? "wav" : blob.type.includes("ogg") ? "ogg" : blob.type.includes("mp4") ? "m4a" : "webm";
  const form = new FormData();
  form.append("file", blob, `${id}.${ext}`);
  const res = await fetch(`/audio/${id}?duration_s=${duration.toFixed(2)}`, { method: "POST", body: form });
  if (!res.ok) return log(`upload failed: ${res.status}`, "err");
  phoneSend({ type: "recording_done", id, duration_s: +duration.toFixed(2) });
}

// ---------------------------------------------------------------- phone socket
const phone = socket("/ws/phone", (msg) => {
  log(`← ${JSON.stringify(msg)}`, "in");
  if (msg.type === "play") playSound(msg);
  else if (msg.type === "stop_audio") stopAudio();
  else if (msg.type === "record_start") startRecording(msg);
  else if (msg.type === "record_stop") stopRecording("brain asked", { upload: false });
}, $("phone-conn"));

function phoneSend(msg) {
  if (msg.type !== "pulse") log(`→ ${JSON.stringify(msg)}`, "out");
  phone.send(msg);
}

// ---------------------------------------------------------------- hook
let offHook = false;
function toggleHook() {
  offHook = !offHook;
  $("hook").textContent = offHook ? "Hang up" : "Lift handset";
  $("hook").classList.toggle("offhook", offHook);
  if (offHook) {
    ctx().resume();
    getMic(); // ask for mic permission early, while the visitor is listening to the dial tone
    phoneSend({ type: "offhook" });
  } else {
    stopAudio();
    stopRecording("hung up", { upload: false });
    phoneSend({ type: "onhook" });
  }
}
$("hook").onclick = toggleHook;
$("done-talking").onclick = () => stopRecording("done button");

// ---------------------------------------------------------------- rotary dial
// Holes sit 30° apart. The finger stop is at 60° (about 4 o'clock); the hole for
// digit d (d pulses, 0 = 10) starts 30°·(pulses+1) before the stop.
const STOP_DEG = 60;
const pulsesFor = (d) => (d === 0 ? 10 : d);
const holeAngle = (d) => STOP_DEG - 30 * (pulsesFor(d) + 1);
const polar = (r, deg) => [150 + r * Math.cos((deg * Math.PI) / 180), 150 + r * Math.sin((deg * Math.PI) / 180)];

const dial = $("dial");
function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  parent && parent.appendChild(e);
  return e;
}
el("circle", { cx: 150, cy: 150, r: 146, class: "plate" }, dial);
for (let d = 0; d <= 9; d++) {
  const [x, y] = polar(108, holeAngle(d));
  el("text", { x, y, class: "plate-num" }, dial).textContent = d;
}
const wheel = el("g", {}, dial);
const mask = el("mask", { id: "holes" }, wheel);
el("rect", { x: 0, y: 0, width: 300, height: 300, fill: "white" }, mask);
for (let d = 0; d <= 9; d++) {
  const [x, y] = polar(108, holeAngle(d));
  el("circle", { cx: x, cy: y, r: 22, fill: "black" }, mask);
}
el("circle", { cx: 150, cy: 150, r: 140, class: "wheel", mask: "url(#holes)" }, wheel);
for (let d = 0; d <= 9; d++) {
  const [x, y] = polar(108, holeAngle(d));
  const hole = el("circle", { cx: x, cy: y, r: 22, class: "hole" }, wheel);
  hole.addEventListener("click", () => dialDigit(d));
}
el("circle", { cx: 150, cy: 150, r: 58, class: "center" }, dial);
el("text", { x: 150, y: 142, class: "center-text" }, dial).textContent = "WRONG";
el("text", { x: 150, y: 160, class: "center-text" }, dial).textContent = "NUMBER";
const [sx, sy] = polar(140, STOP_DEG + 12);
el("path", { d: `M ${sx} ${sy} l -14 -6 l 4 -10 z`, class: "stop" }, dial);

let dialing = false;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function rotateWheel(deg, ms) {
  wheel.style.transition = `transform ${ms}ms linear`;
  wheel.style.transformOrigin = "150px 150px";
  wheel.style.transform = `rotate(${deg}deg)`;
}

async function dialDigit(d) {
  if (dialing) return;
  if (!offHook) return log("lift the handset first", "err");
  dialing = true;
  dial.classList.add("disabled");
  const pulses = pulsesFor(d);
  const travel = 30 * (pulses + 1);
  rotateWheel(travel, travel * 2.2);           // the finger pulls the wheel to the stop
  await sleep(travel * 2.2 + 120);
  // Let go: the governor returns the wheel at ~10 pulses/sec.
  const back = pulses * 100 + 100;
  rotateWheel(0, back);
  await sleep(100);
  for (let i = 0; i < pulses; i++) { pulseClick(); phone.send({ type: "pulse" }); await sleep(100); }
  phoneSend({ type: "digit", d });
  dialing = false;
  dial.classList.remove("disabled");
}

// ---------------------------------------------------------------- TV knob
const KNOB_POSITIONS = Array.from({ length: 12 }, (_, i) => i + 2); // 2..13, like a VHF tuner
let channelPositions = { 2: 1, 4: 2, 6: 3 }; // replaced by what the brain says via the TV socket
let knobPos = 4;
const knobSvg = $("knob");
const kpolar = (r, deg) => [110 + r * Math.cos((deg * Math.PI) / 180), 110 + r * Math.sin((deg * Math.PI) / 180)];
const knobAngle = (pos) => -90 + (pos - 2) * 30;

function drawKnob() {
  knobSvg.innerHTML = "";
  const g = (tag, a) => el(tag, a, knobSvg);
  for (const pos of KNOB_POSITIONS) {
    const [x, y] = kpolar(96, knobAngle(pos));
    const t = g("text", { x, y, class: `label ${channelPositions[pos] ? "channel" : ""} ${pos === knobPos ? "active" : ""}` });
    t.textContent = pos;
    t.addEventListener("click", () => setKnob(pos));
  }
  g("circle", { cx: 110, cy: 110, r: 70, class: "body" });
  for (let i = 0; i < 24; i++) {
    const [x1, y1] = kpolar(62, i * 15);
    const [x2, y2] = kpolar(70, i * 15);
    g("line", { x1, y1, x2, y2, class: "grip" });
  }
  const [px, py] = kpolar(60, knobAngle(knobPos));
  const [qx, qy] = kpolar(20, knobAngle(knobPos));
  g("line", { x1: qx, y1: qy, x2: px, y2: py, class: "pointer" });
}

const knob = socket("/ws/tv-knob", () => {}, $("knob-conn"), () => knob.send({ type: "knob", position: knobPos }));
function setKnob(pos) {
  if (pos < 2) pos = 13;
  if (pos > 13) pos = 2;
  knobPos = pos;
  drawKnob();
  pulseClick();
  log(`→ knob ${pos}${channelPositions[pos] ? ` (channel ${channelPositions[pos]})` : " (static)"}`, "out");
  knob.send({ type: "knob", position: pos });
}
$("knob-left").onclick = () => setKnob(knobPos - 1);
$("knob-right").onclick = () => setKnob(knobPos + 1);
drawKnob();

// Learn the brain's knob→channel map so the labels are right.
socket("/ws/tv", (msg) => {
  if (msg.type === "hello") {
    channelPositions = Object.fromEntries(Object.entries(msg.knob_to_channel).map(([k, v]) => [+k, v]));
    drawKnob();
    // Channels come from the rotary dial (MVP) or the TV knob, depending on the brain's CHANNEL_SELECT.
    const dialMode = msg.channel_select !== "knob";
    document.querySelector(".knob-row").hidden = dialMode;
    $("channel-hint").hidden = !dialMode;
  }
}, document.createElement("span"));

// ---------------------------------------------------------------- keyboard
document.addEventListener("keydown", (e) => {
  if (e.target.tagName === "INPUT" || e.repeat) return;
  if (e.key === " ") { e.preventDefault(); toggleHook(); }
  else if (/^[0-9]$/.test(e.key)) dialDigit(+e.key);
  else if (e.key === "[") setKnob(knobPos - 1);
  else if (e.key === "]") setKnob(knobPos + 1);
  else if (e.key === "Enter" && rec) stopRecording("enter key");
});
