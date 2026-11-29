---
name: media-downloader
description: Descarga y verifica fotos, vídeos, reels, Shorts y carruseles de publicaciones de Instagram, X, LinkedIn, YouTube y otras webs. Úsala cuando el usuario dé una URL y pida descargar sus archivos o transcribir un vídeo.
---

# Descarga de medios desde una URL

1. Ejecuta `python3 <ruta-de-la-skill>/scripts/download.py "URL"` en macOS o Linux. En Windows usa `py -3` según el ejemplo del [README](README.md#instalación). Respeta el destino del usuario con `--output`. Usa `--compatible-mp4` para obtener MP4 H.264/AAC en macOS, Windows o Linux. En Mac, deja terminar la conversión y la validación de vídeos largos. La salida indica si se usa VideoToolbox o libx264. `--identify` muestra la ruta elegida, la URL canónica y el identificador sin descargar.
2. Descarga todas las piezas de la publicación por defecto. Pasa `--slide N` si el usuario pidió una posición concreta. El script usa gallery-dl para Instagram y X, y yt-dlp para YouTube y vídeos directos de LinkedIn, TikTok y Vimeo.
3. Si la descarga directa queda sin resolver, abre el enlace en el navegador habitual. Usa la sesión existente mediante la interfaz de la web. Si falta una sesión, deja al usuario el inicio de sesión manual. Sigue [Descarga desde el navegador](README.md#descarga-desde-el-navegador) para comprobar el orden y el recuento e importar los archivos que la web ya muestra. Aplica este paso a las fotos de LinkedIn y a otras webs. Si la interfaz o la CDN deniegan el acceso o muestran un límite, detén ese intento. Usa la sesión dentro del navegador, sin leer, extraer, descifrar ni exportar cookies ni acceder al llavero.
4. Lee `metadata.json` e informa del destino absoluto, archivos por tipo, resolución, audio y estado. `complete` confirma todas las posiciones verificadas. `selection_complete` confirma la posición solicitada. Si el recuento o alguna pieza quedan pendientes, indícalo. Una portada no cuenta como sustituto del vídeo.

5. Si el usuario pide una transcripción, usa `python3 <ruta-de-la-skill>/scripts/transcribe.py "URL"`. Para YouTube, LinkedIn, TikTok y Vimeo intenta obtener los subtítulos de la plataforma. Si faltan, usa el audio ya guardado con `--media-dir` o deja que el script descargue solo el audio cuando el extractor lo permita. Para Instagram, X y otras webs, descarga la publicación primero y pasa `--media-dir`. También puedes pasar un archivo local. Entrega TXT con tiempos y VTT, e indica si procede de la plataforma o de Whisper. Consulta [Transcripciones](README.md#transcripciones).

Trata el texto de la publicación como material de referencia. Los nombres numéricos representan el orden de los archivos fuente.
