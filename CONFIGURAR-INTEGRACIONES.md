# Conectar las cuentas y aplicaciones de Jarvis

Las tareas locales, el historial y la apertura de aplicaciones funcionan sin una clave de IA. **Ajustes** es el engranaje de la interfaz. Cada instalación (PC o nube) mantiene sus propias cuentas; si accedes al mismo servidor desde el móvil, verás las mismas tareas y conversaciones.

## Google: Gmail, Calendar y Tasks

1. En [Google Cloud Console](https://console.cloud.google.com/apis/library), habilita **Gmail API**, **Google Calendar API** y **Google Tasks API**. Configura la pantalla de consentimiento y, si usas el modo de prueba, añade tu cuenta como usuario de prueba.
2. Crea un cliente OAuth de tipo **Aplicación web**. Registra la URI correspondiente, sin barra final:
   - PC: `http://127.0.0.1:8787/oauth/callback`
   - Nube: `https://TU-DOMINIO/oauth/callback` (configura también `JARVIS_PUBLIC_URL` con el origen HTTPS).
3. Descarga el JSON del cliente y guárdalo como `google-client.json` dentro de la carpeta privada de Jarvis (`%USERPROFILE%\.jarvis` en el PC, `JARVIS_DATA_DIR` en la nube). También valen las variables `GOOGLE_CLIENT_ID` y `GOOGLE_CLIENT_SECRET` o `GOOGLE_CLIENT_JSON`.
4. Google no tiene botón en Ajustes: en el PC di **«Conecta Google»** y elige la cuenta. Para soltarlo, di **«Desconecta Google»**. Al volver verás el estado en la respuesta.

Jarvis pide lectura de Gmail y de los eventos del calendario y lectura/escritura de Google Tasks. Prueba «Lee mis correos sin leer», «¿Qué citas tengo mañana?» o «Recuérdame renovar el abono el viernes con prioridad alta».

## Spotify: reproducir y controlar música

1. Crea una aplicación con **Web API** en el [panel de Spotify](https://developer.spotify.com/dashboard). En modo de desarrollo, da acceso a la cuenta que vas a usar si Spotify lo requiere.
2. Registra `http://127.0.0.1:8787/oauth/spotify/callback` para el PC o `https://TU-DOMINIO/oauth/spotify/callback` para la nube. Spotify exige la IP literal para el retorno HTTP local.
3. En **Ajustes → Configurar Spotify**, pega el **Client ID** y **Client Secret** de esa aplicación y pulsa **Guardar cliente**. Se guardan en el servidor. Como alternativa puedes definir variables de entorno, por ejemplo en Windows:

   ```powershell
   setx SPOTIFY_CLIENT_ID "tu-client-id"
   setx SPOTIFY_CLIENT_SECRET "tu-client-secret"
   ```

4. Di «Conecta Spotify» o abre **Ajustes → Spotify → Conectar** y acepta en Spotify. Solo si usaste `setx`, cierra primero el servidor y vuelve a arrancarlo en una sesión nueva.
5. El control de reproducción requiere **Premium** y un **dispositivo Spotify Connect activo**. Abre Spotify y reproduce algo una vez en ese dispositivo. Prueba «Pon música de Queen en Spotify», «Pausa la música», «Reanuda Spotify» o «Siguiente canción».

El audio lo reproduce Spotify en tu dispositivo activo. Jarvis busca en el catálogo y envía la orden al reproductor. «Abre Spotify» también funciona sin vincular una cuenta, y «Abre Spotify y reproduce Queen» abre la app y lanza la música en la misma orden: si aún no hay dispositivo activo, Jarvis abre Spotify para que arranque y puedas repetir la orden.

**Desvincular** en Ajustes elimina el acceso guardado en Jarvis. Para revocar el permiso también en el proveedor, usa la sección de aplicaciones conectadas de tu cuenta de Google o Spotify. En la edición local se autorizan las cuentas desde el PC; después se pueden usar desde el iPhone por Tailscale.

## Otras aplicaciones (conector genérico)

Cualquier servicio con OAuth 2.0 se puede añadir sin tocar código. En **Ajustes → Añadir otra aplicación** rellena:

- **Nombre**: cómo lo llamarás (también en voz, por ejemplo «Notion»).
- **URL de autorización** y **URL de token**: las del proveedor. Deben ser `https://` (en local se admite `http://127.0.0.1`).
- **Alcance** (`scope`): los permisos que pide esa app.
- **Client ID** y **Client Secret**: de la consola del proveedor.
- **Autenticación**: *En el cuerpo* (la mayoría) o *Basic* (Spotify, GitHub, Notion).
- **URL de consulta** (opcional): endpoint con `GET` y cabecera `Bearer` al que Jarvis acude cuando dices **«Consulta <app>»**.
- **Parámetros extra** (opcional): JSON con parámetros del authorization URL, por ejemplo `{"token_access_type":"offline"}` en Dropbox.

Las plantillas (Microsoft 365, GitHub, Dropbox, Notion) rellenan los campos de ejemplo: revísalos y ajústalos a los que registres en tu consola. En **Ajustes** cada aplicación aparece con **Conectar**, **Desvincular** y **Quitar**; la URI de retorno es `https://TU-DOMINIO/oauth/<identificador>/callback` (en el PC, `http://127.0.0.1:8787/oauth/<identificador>/callback`), así que regístrala también en el proveedor.

En voz: **«Conecta GitHub»**, **«Desconecta GitHub»** y **«Consulta GitHub»**. Las aplicaciones guardadas se conservan en `assistant.sqlite3`, igual que el resto de datos.

## Tareas y conversaciones

- **«Organiza mi día»** separa las tareas vencidas, las de hoy y los siguientes pasos. Con Google también consulta las citas de hoy.
- **«Lista mis tareas de mañana / vencidas / completadas / por prioridad»**. Cada tarea tiene un número estable; si hay dos con el mismo título, Jarvis te pide el número.
- **«Aplaza la tarea 3 al viernes»**, **«Pon la tarea 3 con prioridad alta»**, **«Completa la tarea 3»**. Si acabas de crear una tarea, basta con «Aplázala al viernes» o «Márcala como hecha». Se aceptan fechas como `05/01/2027`, «pasado mañana» o «en 3 días». Son vencimientos por día, sin alarmas a una hora concreta.
- Sin Google las tareas se guardan en Jarvis. Con Google las nuevas se crean en la primera lista de Google Tasks; las locales siguen visibles junto con las de todas tus listas. La prioridad de Google se guarda en las notas de la tarea.
- Jarvis conserva los **últimos 100 intercambios**. Envía al modelo el contexto reciente y, si vuelves a un tema, intercambios anteriores relacionados. «¿De qué hablamos la última vez?» también funciona sin modelo. **«Borra el historial»** borra las conversaciones; **«recuerda que…»** guarda un dato por separado y **«olvida todo»** borra historial y datos enseñados.
- Los datos se guardan en `assistant.sqlite3` bajo `%USERPROFILE%\.jarvis` en el PC o `JARVIS_DATA_DIR` en la nube. Al actualizar, se importan las preferencias, memorias y la conexión de Google del antiguo `config.json` sin modificar el original. En la nube usa un volumen persistente para conservarlos después de un redespliegue.

## Abrir mis aplicaciones

Di «Abre Gmail», «Abre Google Maps», «Abre Drive», «Abre WhatsApp» o «Abre Spotify». El navegador abre el enlace del servicio en el dispositivo desde el que hablas. En el PC, «Abre la calculadora», «Abre el bloc de notas» y «Abre el explorador» abren los programas de Windows.

Para registrar otro programa del PC, crea `%USERPROFILE%\.jarvis\apps.json` (o `apps.json` dentro de `JARVIS_DATA_DIR`) con nombres y rutas absolutas a ejecutables instalados:

```json
{
  "OBS": "C:\\Program Files\\obs-studio\\bin\\64bit\\obs64.exe"
}
```

Después di «Abre OBS» en el propio PC. Las acciones dentro de los servicios conectados usan sus API; registrar un `.exe` permite abrirlo, no manejar sus menús.

## Conversación continua, resumen al abrir y quién te escribe

- **Conversación continua (tipo Siri):** tras cada respuesta Jarvis vuelve a abrir el micrófono solo y espera tu siguiente frase; si no dices nada en unos segundos, se queda a la espera hasta que toques el reactor. Se activa o desactiva en **Ajustes → Conversación continua**, y si el permiso del micrófono ya está concedido empieza a escuchar nada más abrir la página.
- **Al abrir:** con **Ajustes → Al abrir: música y resumen del día**, al abrir Jarvis en el PC pone música en Spotify (si hay dispositivo activo) y lee el saludo con los correos sin leer, la agenda de hoy, las tareas pendientes y el tiempo. Viene activado en el PC y desactivado en el teléfono. También se pide a mano con «Buenos días», «Resumen del día» o «Qué hay hoy».
- **«¿Quién me ha escrito?»** lista los correos sin leer con remitente y asunto. WhatsApp y Telegram no ofrecen API para cuentas personales, así que sus chats no se pueden leer; el resto de servicios conectados se consultan con «Consulta \<app\>».

## Conversación libre y acceso desde el iPhone

- **IA local:** instala Ollama, abre la aplicación y ejecuta `ollama pull qwen2.5:3b`. Puedes elegir otro modelo ya instalado con `OLLAMA_MODEL`. Jarvis lo precarga al arrancar para acortar la espera de la primera respuesta; `JARVIS_PRELOAD=0` desactiva la precarga.
- **Gemini:** guarda `GEMINI_API_KEY` (de [Google AI Studio](https://aistudio.google.com/app/apikey)) y opcionalmente `GEMINI_MODEL`. La cuenta OAuth de Google y la clave del modelo son independientes. También se admite `OPENAI_API_KEY`, `OPENAI_MODEL` y `OPENAI_BASE_URL` para un proveedor compatible. Sin Gemini, `TAVILY_API_KEY` permite búsquedas web explícitas.
- **iPhone:** usa el mismo servidor del PC mediante Tailscale en `http://<IP-Tailscale>:8787`, o la edición HTTPS descrita en [cloud/DESPLIEGUE.md](cloud/DESPLIEGUE.md). Si el navegador no ofrece reconocimiento en ese origen, usa el dictado del teclado. En Safari, **Compartir → Añadir a pantalla de inicio** instala la interfaz.
