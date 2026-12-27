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
   Opcional pero recomendado: añade `JARVIS_PUBLIC_URL` con esa URL HTTPS (asegura
   cookies seguras y el retorno exacto de OAuth de Google).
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
memorias y la conexión de Google aunque reinicies el contenedor.

## Voz

Por defecto usa **Edge TTS `es-ES-AlvaroNeural`** (voz neural española, mucho más
natural que la SAPI de Windows) y le aplica el mismo efecto `jarvis-voice.py`:
tono ligeramente grave, modulación metálica, filtro de comunicador, eco sutil y reverb.
Puedes cambiar el efecto y la intensidad desde el botón ♫ de la propia app; se guarda
en la nube y afecta también al PC si comparten carpeta de datos.

## Datos personales

- El PIN se verifica con hash SHA-256 y sesión firmada (cookie HttpOnly).
- Google (Gmail, Calendar, Tasks) se conecta desde el botón **Conectar Google** usando
  la URL pública HTTPS. Para OAuth en producción, añade esa URL como URI de redirección
  autorizada en Google Cloud Console: `https://TU-URL/oauth/callback`.
- `JARVIS_DATA_DIR` en Render apunta a `/tmp` (efímero); para conservar memorias y
  tokens de Google entre reinicios, conecta un **Persistent Disk** en Render y cambia
  `JARVIS_DATA_DIR` a `/data`.

## Probar en este PC antes de desplegar

```powershell
$env:JARVIS_PIN='123456'
$env:GEMINI_API_KEY='tu_clave'
python cloud\server.py
```
Abre http://localhost:8090. Si no hay clave de IA, el resto de la app y la voz siguen
funcionando, pero `/api/chat` avisará de que falta configurar el proveedor.
