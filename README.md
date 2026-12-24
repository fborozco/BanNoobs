# BanNoobs — Detector de Reincidentes para League of Legends

Aplicación de escritorio para Windows que te ayuda a detectar cuando te vuelve a tocar un jugador que ya arruinó una de tus partidas de League of Legends, ver el perfil de desempeño de jugadores conocidos, llevar estadísticas de LP, horarios tóxicos y matchups por rol, y generar expedientes para Soporte de Riot.

## ⬇️ Descargar e instalar en Windows (sin instalar Python)

> **No descargues el botón verde `Code → Download ZIP`** (eso es solo el código fuente).

1. Descarga el instalador oficial desde [**Releases (última versión)**](https://github.com/fborozco/BanNoobs/releases/latest): haz clic en **`BanNoobs_Setup_v1.2.0.exe`**.
2. Ejecuta el instalador (*Siguiente → Instalar*).
3. ¡Listo! Se instalará en `%LOCALAPPDATA%\BanNoobs\`, creará el acceso directo **BanNoobs** en tu Escritorio y Menú Inicio, e incluirá desinstalador oficial en Windows.

Cuando haya una nueva versión en GitHub Releases, BanNoobs detectará automáticamente la actualización y podrás actualizarla en 1 clic sin perder tus datos locales.

## Funcionalidades principales

- **Inicio (Home)**: tus 5 reportados más recientes, buscador global (incluye jugadores de partidas pasadas no reportados), gráfico SVG de motivos, contraste *Sancionados por Riot vs. Reportados*, panel de **Reincidentes**, exportación de expediente `.txt` para Soporte de Riot y escalamiento automático a partir de 3+ reportes sin sanción.
- **Partida Actual / Post-Partida**:
  - *Selección y Baneo*: cuadrícula con retratos oficiales de tus matchups en tu rol + bans del rival de tu rol.
  - *Pantalla de Carga / En Partida*: alerta sonora y visual si detecta jugadores reportados anteriormente (con rastreo por `PUUID` anti-cambio de nombre y soporte para **Modo Streamer**), además de tarjetas de **jugadores conocidos** de partidas anteriores con su estilo de juego (`Asesino / Carry`, `Ayuda mucho`, `Seguro`, `Muere mucho`, etc.).
  - *Fin de Partida*: lista de ambos equipos con marcado de reportes en 1 clic.
- **Detección automática de sanciones de Riot**: lee pasivamente las notificaciones de sanción del cliente (`/lol-remedy/v1/remedy-notifications`) con deduplicación por `transgressionId` y contador de sanciones múltiples.
- **Historial de Partidas + Progreso de LP**: gráfica de evolución real de LP y proyección lineal a +5 partidas.
- **Horarios Tóxicos**: mapa de calor (7 días × 24 horas) por total de reportados o promedio por partida.
- **Matchups y Bans**: cuadrícula de campeones enfrentados por rol y bans exactos del rival de ese rol.
- **Inicio automático opcional**: en **Ajustes** puedes activar que BanNoobs se abra automáticamente cada vez que inicies el cliente de League of Legends.

## 🔒 Privacidad y sincronización por servidor

BanNoobs separa estrictamente tus datos personales de los reportes compartidos, organizados por servidor (`NA1`, `LA1`, `LA2`, `EUW1`, `BR1`):

- **100% privado y local en tu PC (`user.db`)**: tu historial de partidas, progreso de LP, horarios tóxicos, matchups/bans, jugadores no reportados y ajustes personales **nunca salen de tu computadora**.
- **Reportes compartidos opcionales en Firebase (`reports.db`)**:
  - **Sin iniciar sesión**: la app funciona **100% local/offline** y tus reportes solo se guardan en tu PC.
  - **Con cuenta autorizada (Ajustes → Sincronización en la Nube)**: tus reportes de jugadores antideportivos y las sanciones confirmadas de Riot se sincronizan con Firebase dentro del servidor correspondiente (`NA1`, `LA1`, etc.) para que todos los usuarios autorizados del grupo compartan las alertas del mismo servidor.
- **Compatible con Riot / Vanguard**: respeta el anonimato en Selección de Campeones y consulta únicamente las APIs locales oficiales del cliente (`127.0.0.1`).
