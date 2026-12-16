# BanNoobs — Detector Local de Reincidentes para League of Legends

Aplicación de escritorio **100% local** para Windows que te ayuda a detectar cuando te vuelve a tocar un jugador que ya arruinó una de tus partidas de League of Legends, llevar estadísticas de horarios tóxicos y matchups por rol, y generar expedientes para Soporte de Riot.

## Instalación en cualquier PC (sin instalar Python)

1. Ve a la sección [**Releases**](https://github.com/fborozco/BanNoobs/releases/latest) y descarga **`BanNoobs_Windows.zip`**.
2. Descomprime el archivo y haz doble clic en **`Instalar_BanNoobs.bat`**.
3. ¡Listo! Se instalará en `%LOCALAPPDATA%\BanNoobs\` y creará el acceso directo **BanNoobs** en tu Escritorio.

Cuando publiques una nueva versión en GitHub Releases, BanNoobs detectará automáticamente la actualización y podrás instalarla en 1 clic sin perder tu historial (`data/bannoobs.db`).

## Funcionalidades principales

- **Inicio (Home)**: tus 5 reportados más recientes, buscador global (incluye jugadores de partidas pasadas no reportados), gráfico SVG de motivos, contraste *Sancionados por Riot vs. Reportados*, panel de **Reincidentes**, exportación de expediente `.txt` para Soporte de Riot y escalamiento automático a partir de 3+ reportes sin sanción.
- **Partida Actual / Post-Partida**:
  - *Selección y Baneo*: cuadrícula con retratos oficiales de tus matchups en tu rol + bans del rival de tu rol.
  - *Pantalla de Carga / En Partida*: alerta sonora y visual solo si detecta jugadores reportados anteriormente (con rastreo por `PUUID` anti-cambio de nombre).
  - *Fin de Partida*: lista de ambos equipos con marcado de reportes en 1 clic.
- **Horarios Tóxicos**: mapa de calor (7 días × 24 horas) por total de reportados o promedio por partida.
- **Matchups y Bans**: cuadrícula de campeones enfrentados por rol y bans exactos del rival de ese rol.
- **Privacidad**: todos tus datos y partidas se guardan únicamente en tu PC (`data/bannoobs.db`).
