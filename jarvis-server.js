'use strict';

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const { execFile, execFileSync } = require('node:child_process');

const PORT = Number(process.env.JARVIS_PORT || 8787);
const HOME = path.join(os.homedir(), '.jarvis');
const CONFIG_PATH = path.join(HOME, 'config.json');
const CLIENT_PATH = path.join(HOME, 'google-client.json');
const UI_PATH = path.join(__dirname, 'jarvis-web');
const VOICE_SCRIPT = path.join(__dirname, 'jarvis-voice.py');
const VOICE_TMP = path.join(os.tmpdir(), 'jarvis-voice');
const VOICE_PRESETS = ['jarvis', 'radio', 'deep', 'natural'];
const BASE_URL = `http://127.0.0.1:${PORT}`;
fs.mkdirSync(HOME, { recursive: true });
fs.mkdirSync(VOICE_TMP, { recursive: true });

function readConfig() {
  try { return JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf8')); }
  catch { return null; }
}

let config = readConfig();
if (!config) {
  config = { memories: [], google: null, location: '', voice: { preset: 'jarvis', intensity: 1.0 } };
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2), { mode: 0o600 });
}
if (!config.voice || !VOICE_PRESETS.includes(config.voice.preset)) {
  config.voice = { preset: 'jarvis', intensity: 1.0 };
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2), { mode: 0o600 });
}
config.voice.intensity = Number.isFinite(Number(config.voice.intensity)) ? Math.min(2, Math.max(0, Number(config.voice.intensity))) : 1.0;
let activity = 'idle';
const mime = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.webmanifest': 'application/manifest+json', '.svg': 'image/svg+xml', '.png': 'image/png' };

function json(res, status, data, extra = {}) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', ...extra });
  res.end(JSON.stringify(data));
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let raw = '';
    req.on('data', chunk => { raw += chunk; if (raw.length > 1_000_000) reject(new Error('Solicitud demasiado grande')); });
    req.on('end', () => { try { resolve(raw ? JSON.parse(raw) : {}); } catch { reject(new Error('JSON no válido')); } });
    req.on('error', reject);
  });
}

function googleClient() {
  try {
    const raw = JSON.parse(fs.readFileSync(CLIENT_PATH, 'utf8'));
    return raw.installed || raw.web || raw;
  } catch { return null; }
}

async function googleToken() {
  if (!config.google?.refresh_token) throw new Error('Primero conecta tu cuenta de Google desde Ajustes.');
  if (config.google.expires_at > Date.now() + 60_000) return config.google.access_token;
  const client = googleClient();
  if (!client) throw new Error('No encuentro google-client.json en la carpeta privada de Jarvis.');
  const form = new URLSearchParams({ client_id: client.client_id, client_secret: client.client_secret, refresh_token: config.google.refresh_token, grant_type: 'refresh_token' });
  const response = await fetch('https://oauth2.googleapis.com/token', { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: form });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error_description || data.error || 'No se pudo renovar el acceso de Google.');
  config.google.access_token = data.access_token;
  config.google.expires_at = Date.now() + data.expires_in * 1000;
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2), { mode: 0o600 });
  return data.access_token;
}

async function googleApi(url) {
  const response = await fetch(url, { headers: { Authorization: `Bearer ${await googleToken()}` } });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error?.message || 'Error al consultar Google.');
  return data;
}

async function googleContext(text) {
  const lower = text.toLowerCase();
  if (/correo|email|gmail|mensaje/.test(lower)) {
    const q = /no leído|sin leer/.test(lower) ? 'is:unread' : 'newer_than:14d';
    const list = await googleApi(`https://gmail.googleapis.com/gmail/v1/users/me/messages?maxResults=5&q=${encodeURIComponent(q)}`);
    const messages = await Promise.all((list.messages || []).slice(0, 5).map(m => googleApi(`https://gmail.googleapis.com/gmail/v1/users/me/messages/${m.id}?format=metadata&metadataHeaders=From&metadataHeaders=Subject`)));
    return `Correos recientes: ${JSON.stringify(messages.map(m => ({ snippet: m.snippet, headers: m.payload?.headers })))}`;
  }
  if (/calendario|calendar|evento|agenda|cita/.test(lower)) {
    const now = new Date();
    const end = new Date(now.getTime() + 14 * 86400000);
    const data = await googleApi(`https://www.googleapis.com/calendar/v3/calendars/primary/events?maxResults=15&orderBy=startTime&singleEvents=true&timeMin=${encodeURIComponent(now.toISOString())}&timeMax=${encodeURIComponent(end.toISOString())}`);
    return `Eventos próximos: ${JSON.stringify((data.items || []).map(e => ({ summary: e.summary, start: e.start?.dateTime || e.start?.date, end: e.end?.dateTime || e.end?.date })))}`;
  }
  if (/recordatorio|tarea|pendiente|tasks/.test(lower)) {
    return (await tasksForToday()).text;
  }
  return null;
}

const weatherDescriptions = {
  0: 'despejado', 1: 'mayormente despejado', 2: 'parcialmente nublado', 3: 'nublado',
  45: 'niebla', 48: 'niebla con escarcha', 51: 'llovizna ligera', 53: 'llovizna', 55: 'llovizna intensa',
  56: 'llovizna helada ligera', 57: 'llovizna helada', 61: 'lluvia ligera', 63: 'lluvia', 65: 'lluvia intensa',
  66: 'lluvia helada ligera', 67: 'lluvia helada', 71: 'nieve ligera', 73: 'nieve', 75: 'nieve intensa',
  77: 'granizo menudo', 80: 'chubascos ligeros', 81: 'chubascos', 82: 'chubascos intensos',
  85: 'chubascos de nieve', 86: 'chubascos de nieve intensos', 95: 'tormenta', 96: 'tormenta con granizo', 99: 'tormenta fuerte con granizo'
};

async function weatherFor(city) {
  if (!city) return { text: 'Indícame una ciudad para consultar el tiempo.', error: true };
  const search = await fetch(`https://geocoding-api.open-meteo.com/v1/search?name=${encodeURIComponent(city)}&count=1&language=es&format=json`);
  const place = (await search.json()).results?.[0];
  if (!search.ok || !place) return { text: `No encontré la ubicación “${city}”.`, error: true };
  const params = new URLSearchParams({ latitude: place.latitude, longitude: place.longitude, current: 'temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m', timezone: 'auto' });
  const response = await fetch(`https://api.open-meteo.com/v1/forecast?${params}`);
  const data = await response.json();
  if (!response.ok || !data.current) return { text: 'No pude consultar el tiempo ahora.', error: true };
  const current = data.current;
  const description = weatherDescriptions[current.weather_code] || 'condiciones variables';
  const feels = Math.round(current.apparent_temperature);
  return {
    text: `${place.name}${place.admin1 ? ', ' + place.admin1 : ''}: ${description}, ${Math.round(current.temperature_2m)} °C (sensación ${feels} °C), viento ${Math.round(current.wind_speed_10m)} km/h.`,
    timezone: data.timezone
  };
}

async function tasksForToday() {
  if (!config.google?.refresh_token) return { text: 'Conecta Google para consultar las tareas de hoy.', connected: false };
  const today = new Date().toLocaleDateString('sv-SE');
  const lists = await googleApi('https://tasks.googleapis.com/tasks/v1/users/@me/lists');
  const all = await Promise.all((lists.items || []).map(async list => {
    const data = await googleApi(`https://tasks.googleapis.com/tasks/v1/lists/${encodeURIComponent(list.id)}/tasks?showCompleted=false&maxResults=100`);
    return (data.items || []).filter(task => task.status !== 'completed' && task.due?.slice(0, 10) === today).map(task => task.title);
  }));
  const items = all.flat();
  return { text: items.length ? `Tareas de hoy: ${items.join('; ')}.` : 'No tienes tareas de Google Tasks para hoy.', connected: true, items };
}

async function dailyBriefing() {
  let weather = { text: 'Tiempo no configurado.', error: true };
  let tasks = { text: 'Conecta Google para consultar las tareas de hoy.', connected: false };
  try { weather = await weatherFor(config.location); } catch { weather = { text: 'No pude consultar el tiempo ahora.', error: true }; }
  try { tasks = await tasksForToday(); } catch { tasks = { text: 'No pude consultar las tareas de Google ahora.', connected: false }; }
  return { weather: weather.text, weatherError: Boolean(weather.error), tasks: tasks.text, tasksConnected: tasks.connected, location: config.location || '' };
}

async function createReminder(title, dueText) {
  const lists = await googleApi('https://tasks.googleapis.com/tasks/v1/users/@me/lists');
  let list = (lists.items || [])[0];
  if (!list) {
    const response = await fetch('https://tasks.googleapis.com/tasks/v1/users/@me/lists', {
      method: 'POST', headers: { Authorization: `Bearer ${await googleToken()}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: 'Jarvis' })
    });
    list = await response.json();
    if (!response.ok) throw new Error(list.error?.message || 'No pude crear una lista de recordatorios.');
  }
  let due;
  if (dueText) {
    const date = new Date();
    if (dueText === 'mañana') date.setDate(date.getDate() + 1);
    const day = dueText === 'hoy' || dueText === 'mañana' ? date : new Date(dueText);
    if (!Number.isNaN(day.getTime())) due = `${day.toISOString().slice(0, 10)}T00:00:00.000Z`;
  }
  const response = await fetch(`https://tasks.googleapis.com/tasks/v1/lists/${encodeURIComponent(list.id)}/tasks`, {
    method: 'POST', headers: { Authorization: `Bearer ${await googleToken()}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ title, ...(due ? { due } : {}) })
  });
  const task = await response.json();
  if (!response.ok) throw new Error(task.error?.message || 'No pude crear el recordatorio.');
  return task;
}

function runPython(args) {
  return new Promise((resolve, reject) => {
    execFile('python', args, { timeout: 120000, maxBuffer: 10 * 1024 * 1024 }, (error, stdout, stderr) => {
      if (error) reject(new Error(stderr.trim() || error.message));
      else resolve(stdout);
    });
  });
}

async function synthesizeJarvis(text, preset = config.voice.preset, intensity = config.voice.intensity) {
  const chosenPreset = VOICE_PRESETS.includes(preset) ? preset : config.voice.preset;
  const chosenIntensity = Math.min(2, Math.max(0, Number(intensity)));
  const id = crypto.randomBytes(12).toString('hex');
  const textFile = path.join(VOICE_TMP, `${id}.txt`);
  const wavFile = path.join(VOICE_TMP, `${id}.wav`);
  fs.writeFileSync(textFile, text, 'utf8');
  try {
    await runPython([VOICE_SCRIPT, '--text-file', textFile, '--out', wavFile, '--preset', chosenPreset, '--intensity', String(chosenIntensity)]);
    return fs.readFileSync(wavFile);
  } finally {
    for (const file of [textFile, wavFile]) {
      try { fs.unlinkSync(file); } catch { /* ya borrado */ }
    }
  }
}

async function handle(req, res) {
  const url = new URL(req.url, BASE_URL);
  if (req.method === 'GET' && url.pathname === '/api/activity') return json(res, 200, { state: activity });
  if (req.method === 'POST' && url.pathname === '/api/activity') {
    const body = await readBody(req);
    if (!['idle', 'listening', 'thinking', 'speaking'].includes(body.state)) return json(res, 400, { error: 'Estado no válido.' });
    activity = body.state;
    return json(res, 200, { ok: true });
  }
  if (url.pathname === '/oauth/callback') {
    if (url.searchParams.get('state') !== oauthState || !url.searchParams.get('code')) return json(res, 400, { error: 'Autorización no válida.' });
    const client = googleClient();
    const form = new URLSearchParams({ code: url.searchParams.get('code'), client_id: client.client_id, client_secret: client.client_secret, redirect_uri: `${BASE_URL}/oauth/callback`, grant_type: 'authorization_code' });
    const response = await fetch('https://oauth2.googleapis.com/token', { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: form });
    const data = await response.json();
    if (!response.ok) return json(res, 400, { error: data.error_description || data.error });
    config.google = { access_token: data.access_token, refresh_token: data.refresh_token, expires_at: Date.now() + data.expires_in * 1000 };
    fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2), { mode: 0o600 });
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    return res.end('<meta name="viewport" content="width=device-width"><h2>Google conectado. Ya puedes cerrar esta pestaña y volver a Jarvis.</h2>');
  }

  if (req.method === 'GET' && url.pathname === '/api/briefing') {
    return json(res, 200, await dailyBriefing());
  }

  if (req.method === 'GET' && url.pathname === '/api/voice') {
    return json(res, 200, { ...config.voice, presets: VOICE_PRESETS });
  }
  if (req.method === 'POST' && url.pathname === '/api/voice') {
    const body = await readBody(req);
    if (body.preset !== undefined) {
      if (!VOICE_PRESETS.includes(body.preset)) return json(res, 400, { error: 'Efecto de voz no válido.' });
      config.voice.preset = body.preset;
    }
    if (body.intensity !== undefined) {
      const intensity = Number(body.intensity);
      if (!Number.isFinite(intensity) || intensity < 0 || intensity > 2) return json(res, 400, { error: 'Intensidad fuera de rango (0 a 2).' });
      config.voice.intensity = intensity;
    }
    fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2), { mode: 0o600 });
    return json(res, 200, { ...config.voice });
  }
  if (req.method === 'POST' && url.pathname === '/api/speak') {
    const body = await readBody(req);
    const text = String(body.text || '').trim().slice(0, 2000);
    if (!text) return json(res, 400, { error: 'No hay texto para hablar.' });
    const audio = await synthesizeJarvis(text, body.preset, body.intensity);
    res.writeHead(200, { 'Content-Type': 'audio/wav', 'Content-Length': audio.length, 'Cache-Control': 'no-store' });
    return res.end(audio);
  }

  if (!url.pathname.startsWith('/api/')) return serveStatic(url.pathname, res);

  if (req.method === 'GET' && url.pathname === '/api/status') return json(res, 200, { cloud: false, google: Boolean(config.google?.refresh_token), googleClient: Boolean(googleClient()?.client_id), memories: config.memories.length, model: 'qwen2.5:3b', location: config.location || '', voice: { ...config.voice } });
  if (req.method === 'POST' && url.pathname === '/api/google/client') {
    const body = await readBody(req);
    const client = body.installed || body.web || body;
    if (!client.client_id || !client.client_secret) return json(res, 400, { error: 'Ese archivo no parece un cliente OAuth de Google.' });
    fs.writeFileSync(CLIENT_PATH, JSON.stringify(body, null, 2), { mode: 0o600 });
    return json(res, 200, { ok: true });
  }
  if (req.method === 'POST' && url.pathname === '/api/location') {
    const body = await readBody(req);
    config.location = String(body.location || '').trim().slice(0, 120);
    fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2), { mode: 0o600 });
    return json(res, 200, { ok: true, location: config.location });
  }
  if (req.method === 'GET' && url.pathname === '/api/google/connect') {
    const client = googleClient();
    if (!client?.client_id || !client?.client_secret) return json(res, 400, { error: `Pon el JSON OAuth de Google en ${CLIENT_PATH} y vuelve a intentarlo.` });
    oauthState = crypto.randomBytes(24).toString('base64url');
    const params = new URLSearchParams({ client_id: client.client_id, redirect_uri: `${BASE_URL}/oauth/callback`, response_type: 'code', access_type: 'offline', prompt: 'consent', state: oauthState, scope: ['openid', 'email', 'https://www.googleapis.com/auth/gmail.readonly', 'https://www.googleapis.com/auth/calendar.events', 'https://www.googleapis.com/auth/tasks'].join(' ') });
    res.writeHead(302, { Location: `https://accounts.google.com/o/oauth2/v2/auth?${params}` });
    return res.end();
  }
  if (req.method === 'POST' && url.pathname === '/api/teach') {
    const body = await readBody(req);
    const fact = String(body.fact || '').trim().slice(0, 1000);
    if (!fact) return json(res, 400, { error: 'Escribe qué quieres que recuerde.' });
    if (!config.memories.includes(fact)) config.memories.push(fact);
    fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2), { mode: 0o600 });
    return json(res, 200, { ok: true });
  }
  if (req.method === 'POST' && url.pathname === '/api/chat') {
    const body = await readBody(req);
    const text = String(body.text || '').trim().slice(0, 4000);
    if (!text) return json(res, 400, { error: 'Escribe un mensaje.' });
    const reminder = text.match(/^recuérdame\s+(.+?)(?:\s+(?:para\s+)?(hoy|mañana))?\.?$/i);
    if (reminder) {
      if (!config.google?.refresh_token) return json(res, 200, { answer: 'Señor, conecta primero tu cuenta de Google para crear recordatorios.' });
      try {
        const task = await createReminder(reminder[1].trim(), reminder[2]?.toLowerCase());
        return json(res, 200, { answer: `Señor, listo. Te recordaré “${task.title}”${task.due ? ' para ' + task.due.slice(0, 10) : ''}.` });
      } catch (error) { return json(res, 200, { answer: `Señor, no pude crear el recordatorio: ${error.message}` }); }
    }
    let extra = '';
    if (config.google?.refresh_token && /correo|email|gmail|mensaje|calendario|calendar|evento|agenda|cita|recordatorio|tarea|pendiente|tasks/i.test(text)) {
      try { extra = await googleContext(text); }
      catch (error) { extra = `No pude consultar Google: ${error.message}`; }
    }
    const memory = config.memories.length ? config.memories.map(x => `- ${x}`).join('\n') : 'Sin enseñanzas guardadas todavía.';
    if (/tiempo|clima|temperatura|llueve/.test(text.toLowerCase())) {
      try { extra += ` Tiempo actual: ${(await weatherFor(config.location)).text}`; }
      catch { extra += ' No pude consultar el tiempo ahora.'; }
    }
    const prompt = `Eres Jarvis, un asistente personal que responde en español, de forma breve y natural. Dirígete siempre al usuario como “señor”. Usa estas enseñanzas del usuario: ${memory}\nDatos conectados (úsalos como fuente y no inventes): ${extra || 'No se consultaron servicios externos.'}`;
    const response = await fetch('http://127.0.0.1:11434/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model: 'qwen2.5:3b', stream: false, messages: [{ role: 'system', content: prompt }, { role: 'user', content: text }] }) });
    if (!response.ok) return json(res, 502, { error: 'No responde el modelo local de Ollama.' });
    let answer = String((await response.json()).message.content || '').trim();
    if (!/\bseñor\b/i.test(answer)) answer = `Señor, ${answer}`;
    return json(res, 200, { answer });
  }
  return json(res, 404, { error: 'Ruta no encontrada.' });
}

let oauthState = '';

function serveStatic(route, res) {
  const requested = route === '/' ? '/index.html' : decodeURIComponent(route);
  const file = path.resolve(UI_PATH, `.${requested}`);
  if (!file.startsWith(path.resolve(UI_PATH) + path.sep)) return json(res, 403, { error: 'Prohibido.' });
  fs.readFile(file, (error, data) => {
    if (error) return json(res, 404, { error: 'No encontrado.' });
    res.writeHead(200, { 'Content-Type': mime[path.extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
    res.end(data);
  });
}

const handler = (req, res) => {
  handle(req, res).catch(error => json(res, 500, { error: error.message || 'Error interno.' }));
};
const localServer = http.createServer(handler);
localServer.listen(PORT, '127.0.0.1', () => {
  console.log(`Jarvis web: http://localhost:${PORT}`);
  let boundIp = '';
  const bindTailnet = () => {
    if (boundIp) return;
    try {
      const ip = execFileSync('C:\\Program Files\\Tailscale\\tailscale.exe', ['ip', '-4'], { encoding: 'utf8', timeout: 3000 }).trim().split(/\s+/)[0];
      if (!ip) return;
      const remoteServer = http.createServer(handler);
      remoteServer.once('error', error => console.error(`No pude abrir el acceso Tailscale: ${error.message}`));
      remoteServer.listen(PORT, ip, () => { boundIp = ip; console.log(`iPhone (con Tailscale conectado): http://${ip}:${PORT}`); });
    } catch { /* Tailscale puede iniciar sesión después que Jarvis. */ }
  };
  bindTailnet();
  setInterval(bindTailnet, 5000).unref();
});
