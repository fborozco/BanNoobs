# BanNoobs — Detector Local de Reincidentes para League of Legends

Aplicación de escritorio para Windows que te ayuda a detectar cuando te vuelve a tocar un jugador que ya arruinó una de tus partidas de League of Legends, ver el perfil de desempeño de jugadores conocidos, llevar estadísticas de LP, horarios tóxicos y matchups por rol, y generar expedientes para Soporte de Riot.

## ⬇️ Descargar e instalar en Windows (sin instalar Python)

> **No descargues el botón verde `Code → Download ZIP`** (eso es solo el código fuente).

1. Descarga el instalador oficial desde [**Releases (última versión)**](https://github.com/fborozco/BanNoobs/releases/latest): haz clic en **`BanNoobs_Setup_v1.2.0.exe`**.
2. Ejecuta el instalador (*Siguiente → Instalar*).
3. ¡Listo! Se instalará en `%LOCALAPPDATA%\BanNoobs\`, creará el acceso directo **BanNoobs** en tu Escritorio y Menú Inicio, e incluirá desinstalador oficial en Windows.

Cuando haya una nueva versión en GitHub Releases, BanNoobs detectará automáticamente la actualización y podrás actualizarla en 1 clic sin perder tus datos (`data/`).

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
- **Multi-servidor y privacidad**: bases separadas (`reports.db` y `user.db`) por servidor (`NA1`, `LA1`, `LA2`, `EUW1`, `BR1`), inicio automático opcional al abrir LoL y sincronización opcional en la nube.
