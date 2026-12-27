# Jarvis: conexión privada e integraciones Google

## iPhone

1. Inicia sesión en Tailscale en el PC usando el enlace que muestra `tailscale status`.
2. Instala **Tailscale** desde App Store en el iPhone e inicia sesión con la misma cuenta.
3. Jarvis estará disponible en `http://<IP-Tailscale-del-PC>:8787`. La IP se puede consultar con `tailscale ip -4` en el PC.
4. Jarvis abre directamente, sin contraseña propia. En Safari puedes usar **Compartir → Añadir a pantalla de inicio**.

El servidor escucha en localhost y en la interfaz privada de Tailscale, nunca en una dirección pública de internet. Tailscale debe estar conectado en ambos dispositivos.

## Google (Gmail, Calendar y Tasks/recordatorios)

Classroom queda desactivado por ahora.

1. En Google Cloud Console, crea un proyecto y habilita **Gmail API**, **Google Calendar API** y **Google Tasks API**.
2. Configura la pantalla de consentimiento OAuth y añade tu propia cuenta como usuario de prueba si la app está en modo de pruebas.
3. Crea un ID de cliente OAuth de tipo **Aplicación de escritorio** y descarga el JSON.
4. Copia el archivo a `%USERPROFILE%\.jarvis\google-client.json`.
5. Abre Jarvis en el PC y pulsa **Conectar Google**. Autoriza los permisos desde tu cuenta.

Jarvis pide lectura de Gmail, acceso a eventos del calendario y lectura/escritura de Google Tasks. No pide permiso para enviar correos. Para crear recordatorios desde el chat, di o escribe: `Recuérdame llamar al médico mañana`.

La conexión a Google se autoriza desde el navegador del PC, ya que el retorno OAuth usa una dirección local del propio ordenador. Una vez conectada, el iPhone puede usar la integración a través de Tailscale.
