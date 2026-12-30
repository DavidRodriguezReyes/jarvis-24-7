'use strict';

async function readDialogue(text, onDelta) {
  const streaming = 'ReadableStream' in window && 'TextDecoder' in window;
  const response = await fetch(streaming ? '/api/chat/stream' : '/api/chat', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      offset: -new Date().getTimezoneOffset() })
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw Error(data.error || 'No pude conectar con Jarvis.');
  }
  if (!streaming) return response.json();
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let buffer = '', result;
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split('\n');
      buffer = done ? '' : lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.error) throw Error(event.error);
        if (event.delta) onDelta(event.delta);
        if (event.done) result = event;
      }
      if (done) break;
    }
  } finally { reader.releaseLock(); }
  if (!result) throw Error('Se ha cortado la conexión. Consulta el estado antes de repetir una orden.');
  return result;
}

// Muestra el texto en cuanto llega y lo lee mientras se escribe.
class SpokenReply {
  constructor(render, onSpeaking, onEnd) {
    this.render = render;
    this.onSpeaking = onSpeaking;
    this.onEnd = onEnd;
    this.text = '';
    this.offset = 0;
    this.closed = false;
    this.cancelled = false;
    this.retries = 0;
    this.spoke = false;
    this.silent = false;
    this.utterance = null;
    this.timer = null;
    this.startTimer = null;
    this.keepAlive = null;
  }
  add(delta) {
    this.text += delta;
    this.render(this.text);
    this.schedule();
    this.advance();
  }
  finish(answer) {
    this.text = answer;
    this.offset = Math.min(this.offset, answer.length);
    this.closed = true;
    clearTimeout(this.startTimer);
    this.startTimer = null;
    this.render(this.text);
    this.advance();
  }
  cancel() {
    this.cancelled = true;
    clearTimeout(this.timer);
    clearTimeout(this.startTimer);
    this.stopKeepAlive();
    window.speechSynthesis?.cancel();
  }
  end() {
    this.stopKeepAlive();
    this.onEnd();
  }
  stopKeepAlive() {
    clearInterval(this.keepAlive);
    this.keepAlive = null;
  }
  // En móvil conviene empezar en cuanto hay palabras: no se espera al punto final.
  schedule() {
    if (this.cancelled || this.spoke || this.closed || this.startTimer) return;
    this.startTimer = setTimeout(() => {
      this.startTimer = null;
      if (!this.closed && this.text.trim().length < 40) { this.schedule(); return; }
      this.advance(true);
    }, 650);
  }
  advance(force) {
    if (this.cancelled || this.utterance) return;
    if (this.silent) {
      this.render(this.text);
      if (this.closed) this.end();
      return;
    }
    this.offset += this.text.slice(this.offset).match(/^\s*/)[0].length;
    const rest = this.text.slice(this.offset);
    if (!rest.trim()) {
      if (this.closed) { this.render(this.text); this.end(); }
      return;
    }
    // Frases grandes, no trozos cortos: así no se escuchan cortes entre frases.
    const boundary = /[.!?…](?=\s|$)|\n/.exec(rest);
    let length = 0;
    if (boundary && boundary.index + 1 <= 200) length = boundary.index + 1;
    else if (rest.length >= 130) length = rest.lastIndexOf(' ', 130);
    if (length <= 0) {
      if (this.closed) length = rest.length;
      else if (force) { const cut = rest.lastIndexOf(' ', 70); length = cut > 0 ? cut : Math.min(rest.length, 90); }
      else return;
    }
    this.offset += length;
    const utterance = new SpeechSynthesisUtterance(rest.slice(0, length).trim());
    this.utterance = utterance;
    utterance.lang = 'es-ES';
    const voices = speechSynthesis.getVoices();
    utterance.voice = voices.find(v => /^es[-_]ES/i.test(v.lang)) || voices.find(v => /^es/i.test(v.lang)) || null;
    utterance.onstart = () => {
      if (this.cancelled || this.silent || this.utterance !== utterance) return;
      clearTimeout(this.timer);
      this.spoke = true;
      this.retries = 0;
      this.onSpeaking();
      // Android deja la síntesis en pausa si nadie la reanuda: se mantiene viva.
      if (!this.keepAlive) this.keepAlive = setInterval(() => { try { speechSynthesis.resume(); } catch {} }, 4000);
      this.timer = setTimeout(unavailable, Math.max(9000, length * 170));
    };
    utterance.onend = () => {
      if (this.cancelled || this.silent || this.utterance !== utterance) return;
      clearTimeout(this.timer);
      this.utterance = null;
      this.advance();
    };
    const unavailable = () => {
      if (this.cancelled || this.silent || this.utterance !== utterance) return;
      clearTimeout(this.timer);
      // Se corta lo que sonara antes de reintentar: así nunca hablan dos voces a la vez.
      this.utterance = null;
      try { speechSynthesis.cancel(); } catch {}
      this.retries += 1;
      if (this.retries > 2) {
        this.silent = true;
        this.stopKeepAlive();
        this.advance();
        return;
      }
      this.offset = Math.max(0, this.offset - length);
      setTimeout(() => this.advance(), 200 + this.retries * 250);
    };
    utterance.onerror = unavailable;
    this.timer = setTimeout(unavailable, this.spoke ? 2600 : 3500);
    try { speechSynthesis.speak(utterance); } catch { unavailable(); }
  }
}
