'use strict';

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const readline = require('node:readline');
const { spawn, execFile } = require('node:child_process');
const { promisify } = require('node:util');

const PORT = Number(process.env.JARVIS_PORT || 8787);
const HOME = process.env.JARVIS_DATA_DIR || path.join(os.homedir(), '.jarvis');
const BASE_URL = `http://127.0.0.1:${PORT}`;
const UI_PATH = path.join(__dirname, 'jarvis-web');
const PYTHON = process.env.JARVIS_PYTHON || 'python';
const mime = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.webmanifest': 'application/manifest+json', '.svg': 'image/svg+xml', '.png': 'image/png' };
const SLUG = /^[a-z0-9][a-z0-9-]{1,31}$/;
// Misma regla que cloud.accounts.callback_path: Google y Spotify conservan sus URIs antiguas.
const callbackPath = provider => provider === 'google' ? '/oauth/callback'
  : provider === 'spotify' ? '/oauth/spotify/callback' : `/oauth/${provider}/callback`;
let activity = { state: 'idle' };
let browserMicUntil = 0;
const activityListeners = new Set();

function failure(message, status) {
  return Object.assign(new Error(message), { status });
}

function json(res, status, data) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(data));
}

async function readBody(req) {
  if (!/^application\/json\b/i.test(req.headers['content-type'] || '')) throw failure('Se requiere JSON.', 415);
  const chunks = [];
  let length = 0;
  for await (const chunk of req) {
    length += chunk.length;
    if (length > 1_000_000) throw failure('Solicitud demasiado grande.', 413);
    chunks.push(chunk);
  }
  try {
    const body = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
    if (body && typeof body === 'object' && !Array.isArray(body)) return body;
  } catch { /* respuesta común para JSON no válido */ }
  throw failure('JSON no válido.', 400);
}

// El intérprete permanece caliente entre órdenes. Cada petición tiene su conexión SQLite.
let worker, sequence = 0;
const pending = new Map();
function startWorker() {
  const child = spawn(PYTHON, ['-X', 'utf8', '-m', 'cloud.assistant', HOME], {
    cwd: __dirname, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit']
  });
  worker = child;
  function stopped() {
    if (worker !== child) return;
    worker = null;
    for (const request of pending.values()) request.reject(failure('Se ha detenido el asistente. Comprueba Python y consulta el estado de la orden.', 503));
    pending.clear();
  }
  child.once('error', stopped);
  child.once('close', stopped);
  child.stdin.on('error', stopped);
  readline.createInterface({ input: child.stdout, crlfDelay: Infinity }).on('line', line => {
    let message;
    try { message = JSON.parse(line); } catch { child.kill(); return; }
    const request = pending.get(message.id);
    if (!request) return;
    const item = message.item;
    if (item.error) {
      pending.delete(message.id);
      request.reject(failure(item.error, item.status || 500));
      return;
    }
    request.onEvent?.(item);
    if (request.op !== 'chat' || item.done) {
      pending.delete(message.id);
      request.resolve(item);
    }
  });
  return child;
}

function assistant(op, args, onEvent) {
  if (pending.size >= 32) throw failure('Jarvis está ocupado. Espera un momento.', 429);
  const child = worker || startWorker(), id = ++sequence;
  return new Promise((resolve, reject) => {
    pending.set(id, { op, resolve, reject, onEvent });
    child.stdin.write(JSON.stringify({ id, op, args }) + '\n');
  });
}

async function speak(res, body) {
  const text = String(body.text || '').trim().slice(0, 2000);
  if (!text) throw failure('No hay texto para hablar.', 400);
  const voice = await assistant('voice', {});
  const dir = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'jarvis-voz-'));
  const input = path.join(dir, 'texto.txt'), output = path.join(dir, 'voz.wav');
  try {
    await fs.promises.writeFile(input, text, { mode: 0o600 });
    const intensity = Number(body.intensity ?? voice.intensity);
    await promisify(execFile)(PYTHON, [path.join(__dirname, 'jarvis-voice.py'), '--text-file', input, '--out', output,
      '--preset', voice.presets.includes(body.preset) ? body.preset : voice.preset,
      '--intensity', String(Number.isFinite(intensity) ? Math.min(2, Math.max(0, intensity)) : voice.intensity)],
    { timeout: 90000, windowsHide: true });
    const audio = await fs.promises.readFile(output);
    res.writeHead(200, { 'Content-Type': 'audio/wav', 'Content-Length': audio.length, 'Cache-Control': 'no-store' });
    res.end(audio);
  } catch {
    throw failure('No pude preparar el efecto de voz.', 503);
  } finally {
    await fs.promises.rm(dir, { recursive: true, force: true });
  }
}

function redirect(res, url, headers = {}) {
  res.writeHead(302, { Location: url, 'Cache-Control': 'no-store', ...headers });
  res.end();
}

async function handle(req, res) {
  const url = new URL(req.url, BASE_URL);
  const route = url.pathname;
  const loopback = req.socket.remoteAddress === '127.0.0.1';
  const host = new URL(`http://${req.headers.host}`).hostname;
  if (!['localhost', '127.0.0.1', req.socket.localAddress].includes(host) && !(host.endsWith('.ts.net') && !loopback)) {
    throw failure('Dirección de Jarvis no válida.', 403);
  }
  if (req.headers.origin && req.headers.origin !== `http://${req.headers.host}`) throw failure('Origen no permitido.', 403);
  const context = { local: true, desktop: loopback };
  if (route === '/api/microphone' && req.method === 'POST' && loopback) {
    const body = await readBody(req);
    // El reconocedor de Windows puede entregar el mismo dictado un poco más tarde.
    browserMicUntil = Date.now() + (body.active === true ? 60000 : 2500);
    return json(res, 200, { ok: true });
  }
  if (route === '/api/activity/stream' && req.method === 'GET') {
    res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-store' });
    res.write(`data: ${JSON.stringify(activity)}\n\n`);
    activityListeners.add(res);
    res.on('close', () => activityListeners.delete(res));
    return;
  }
  if (route === '/api/activity') {
    if (req.method === 'GET') return json(res, 200, { ...activity, browserMic: browserMicUntil > Date.now() });
    if (req.method === 'POST') {
      const body = await readBody(req);
      if (!['idle', 'listening', 'thinking', 'speaking'].includes(body.state)) throw failure('Estado no válido.', 400);
      activity = { state: body.state, text: String(body.text || '').slice(0, 6000) };
      for (const listener of activityListeners) listener.write(`data: ${JSON.stringify(activity)}\n\n`);
      return json(res, 200, { ok: true });
    }
  }
  if (req.method === 'GET' && ['/api/status', '/api/briefing', '/api/voice'].includes(route)) {
    return json(res, 200, await assistant(route.slice(5), context));
  }
  if (req.method === 'POST' && ['/api/voice', '/api/teach', '/api/location', '/api/google/client', '/api/spotify/client', '/api/apps'].includes(route)) {
    if (route === '/api/apps' && !loopback) throw failure('Añade las aplicaciones desde el PC.', 403);
    if (route.endsWith('/client') && !loopback) throw failure('Configura el cliente desde el PC.', 403);
    return json(res, 200, await assistant(route.slice(5).replace('/', '_'), await readBody(req)));
  }
  if (req.method === 'POST' && route === '/api/speak') return speak(res, await readBody(req));
  if (req.method === 'POST' && ['/api/chat', '/api/chat/stream'].includes(route)) {
    const body = await readBody(req);
    if (!String(body.text || '').trim()) throw failure('Escribe un mensaje.', 400);
    const args = { text: body.text, timezone: body.timezone, offset: body.offset, ...context };
    if (route === '/api/chat') {
      const { done, ...result } = await assistant('chat', args);
      return json(res, 200, result);
    }
    res.writeHead(200, { 'Content-Type': 'application/x-ndjson; charset=utf-8', 'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no' });
    res.flushHeaders();
    await assistant('chat', args, event => { if (!res.destroyed) res.write(JSON.stringify(event) + '\n'); });
    return res.end();
  }
  const accountRoute = route.match(/^\/api\/([a-z0-9][a-z0-9-]*)\/(connect|disconnect)$/);
  if (accountRoute) {
    const [, provider, action] = accountRoute;
    if (!loopback) throw failure('Gestiona las cuentas desde Jarvis en el propio PC.', 403);
    if (action === 'disconnect' && req.method === 'POST') {
      await readBody(req);
      return json(res, 200, await assistant('disconnect', { provider }));
    }
    if (action === 'connect' && req.method === 'GET') {
      if (req.headers.host !== new URL(BASE_URL).host) return redirect(res, BASE_URL + route);
      const auth = await assistant('authorize', { provider, redirect: BASE_URL + callbackPath(provider) });
      return redirect(res, auth.url, { 'Set-Cookie': `jarvis_${provider}=${auth.state}; HttpOnly; SameSite=Lax; Path=/oauth/; Max-Age=600` });
    }
  }
  const provider = route === '/oauth/callback' ? 'google'
    : (route.match(/^\/oauth\/([a-z0-9][a-z0-9-]*)\/callback$/) || [])[1];
  if (provider && SLUG.test(provider) && req.method === 'GET' && loopback) {
    const cookie = (req.headers.cookie || '').split(/;\s*/).find(s => s.startsWith(`jarvis_${provider}=`));
    const state = cookie?.slice(cookie.indexOf('=') + 1) || '';
    try {
      await assistant('callback', { provider, redirect: BASE_URL + route, state: url.searchParams.get('state'),
        browser_state: state, code: url.searchParams.get('code') });
    } catch (error) {
      const message = error.message.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
      res.writeHead(error.status || 400, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
      return res.end(`<meta name="viewport" content="width=device-width"><p>${message}</p><a href="/?ajustes">Volver a los ajustes de Jarvis</a>`);
    }
    return redirect(res, '/?ajustes', { 'Set-Cookie': `jarvis_${provider}=; HttpOnly; SameSite=Lax; Path=/oauth/; Max-Age=0` });
  }
  if (req.method !== 'GET' || route.startsWith('/api/')) throw failure('Ruta no encontrada.', 404);
  const file = path.resolve(UI_PATH, `.${route === '/' ? '/index.html' : decodeURIComponent(route)}`);
  if (!file.startsWith(UI_PATH + path.sep)) throw failure('Prohibido.', 403);
  let data;
  try { data = await fs.promises.readFile(file); }
  catch { throw failure('No encontrado.', 404); }
  res.writeHead(200, { 'Content-Type': mime[path.extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  res.end(data);
}

const handler = (req, res) => {
  handle(req, res).catch(error => {
    if (res.destroyed) return;
    const message = error.status ? error.message : 'No se pudo completar la solicitud.';
    if (res.headersSent) res.end(JSON.stringify({ error: message }) + '\n');
    else json(res, error.status || 500, { error: message });
  });
};
const server = http.createServer(handler);
server.once('error', error => {
  console.error(error.code === 'EADDRINUSE' ? `El puerto ${PORT} ya está en uso. Comprueba si Jarvis está abierto.` : error.message);
  process.exitCode = 1;
});
server.listen(PORT, '127.0.0.1', () => {
  console.log(`Jarvis web: http://localhost:${PORT}`);
  if (!process.env.GEMINI_API_KEY && !process.env.OPENAI_API_KEY && process.env.JARVIS_PRELOAD !== '0') {
    // Sin prompt: Ollama solo carga en memoria el modelo ya instalado.
    fetch('http://127.0.0.1:11434/api/generate', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: process.env.OLLAMA_MODEL || 'qwen2.5:3b', keep_alive: process.env.OLLAMA_KEEP_ALIVE || '15m', stream: false }),
      signal: AbortSignal.timeout(60000) }).then(response => response.arrayBuffer()).catch(() => {});
  }
  let bound = false;
  const bindTailnet = async () => {
    if (bound || process.platform !== 'win32') return;
    bound = true;
    try {
      const { stdout } = await promisify(execFile)('C:\\Program Files\\Tailscale\\tailscale.exe', ['ip', '-4'], { encoding: 'utf8', windowsHide: true, timeout: 3000 });
      const ip = stdout.trim().split(/\s+/)[0];
      if (!ip) { bound = false; return; }
      const remote = http.createServer(handler);
      remote.once('error', () => { bound = false; });
      remote.listen(PORT, ip, () => console.log(`Tailscale: http://${ip}:${PORT}`));
    } catch { bound = false; }
  };
  bindTailnet();
  setInterval(bindTailnet, 5000).unref();
});
