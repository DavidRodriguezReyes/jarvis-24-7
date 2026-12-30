# Jarvis 24/7 en la nube (iPhone sin PC encendido)

El PC ya no hace falta: la app, el cerebro (IA) y la voz neural con el efecto metálico
viven en un servidor con HTTPS. El iPhone abre la URL desde Safari y la añade a la
pantalla de inicio como una app (PWA). Va protegida con PIN.

## Opción A: Render (gratis, recomendada)

1. Crea una cuenta en https://render.com y conecta GitHub.
2. Sube esta carpeta a un repositorio privado de GitHub (`jarvis`).
3. En Render → **New → Blueprint** y selecciona ese repositorio: detecta `render.yaml`.
4. Rellena las variables cuando te las pida:
   - `JARVIS_PIN`: el PIN de 4-6 cifras que usarás en el iPhone.
   - `GEMINI_API_KEY`: créala gratis en https://aistudio.google.com/apikey.
   - `GEMINI_MODEL`: déjalo en `gemini-3.5-flash-lite` (si falla por demanda, el
     servidor prueba automáticamente `gemini-3.1-flash-lite`).
   - (Alternativa) Si prefieres OpenAI o Groq, deja `GEMINI_API_KEY` vacía y añade
     `OPENAI_API_KEY` y, para Groq, `OPENAI_BASE_URL=https://api.groq.com/openai/v1`
     y `OPENAI_MODEL=llama-3.3-70b-versatile`.
5. Pulsa **Apply**. En 2-3 minutos tendrás `https://jarvis-24-7-xxxx.onrender.com`.
   Añade `JARVIS_PUBLIC_URL` con esa URL HTTPS (cookies seguras y retorno exacto de OAuth).
6. Ábrelo en el iPhone → Safari → **Compartir → Añadir a pantalla de inicio**.
7. Escribe el PIN y listo. Las frases repetidas se sirven desde caché en <1 s.

> En el plan gratis de Render el servidor se duerme tras 15 min sin uso: la primera
> petición tarda ~30-60 s en despertar, y después responde al instante. Si quieres
> respuesta inmediata siempre, cambia el plan a Starter (~7 €/mes) o usa un VPS.

## Opción B: VPS propio con Docker (siempre encendido, sin suspensiones)

```bash
docker build -t jarvis-24-7 .
docker run -d --name jarvis --restart always -p 8090:8090 \
  -e JARVIS_PIN=123456 \
  -e GEMINI_API_KEY=tu_clave \
  -e JARVIS_PUBLIC_URL=https://jarvis.tudominio.com \
  -v jarvis_data:/app/data jarvis-24-7
```

Detrás de un reverse proxy con HTTPS (Caddy/Nginx). El volumen `jarvis_data` conserva
historial, tareas, memorias y conexiones aunque reinicies el contenedor. Configura
un `JARVIS_SECRET` estable si quieres conservar las sesiones entre despliegues.

## Voz

Por defecto el navegador lee por frases según llega la respuesta. En **⚙ Ajustes**
puedes desactivar la voz inmediata para usar **Edge TTS `es-ES-AlvaroNeural`**
con los efectos de `jarvis-voice.py`. El efecto y la intensidad se guardan en el servidor.

## Datos personales

- El PIN se verifica con hash SHA-256 y sesión firmada (cookie HttpOnly).
- Google y Spotify se autorizan desde **⚙ Ajustes**. Configura la URI de Google
  `https://TU-URL/oauth/callback` y la de Spotify `https://TU-URL/oauth/spotify/callback`.
  Los permisos y las variables de cada proveedor se explican en
  [CONFIGURAR-INTEGRACIONES.md](../CONFIGURAR-INTEGRACIONES.md).
- `JARVIS_DATA_DIR` en Render apunta a `/tmp` (efímero); para conservar memorias y
  historial, tareas y tokens entre despliegues, conecta un **Persistent Disk** en Render y cambia
  `JARVIS_DATA_DIR` a `/data`.

## Probar en este PC antes de desplegar

```powershell
$env:JARVIS_PIN='123456'
$env:GEMINI_API_KEY='tu_clave'
python cloud\server.py
```
Abre http://127.0.0.1:8090. Si no hay clave de IA, las órdenes de tareas,
aplicaciones, memoria y servicios conectados siguen funcionando.
