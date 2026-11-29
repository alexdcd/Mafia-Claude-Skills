# Media Downloader

Descarga los medios de una publicación como archivos individuales y genera un `metadata.json` con su orden, autor, texto, fecha cuando esté disponible y el resultado de la verificación.

| Fuente | Ruta |
| --- | --- |
| Instagram | Publicaciones, reels y carruseles de fotos y vídeos con gallery-dl. Si exige sesión, continúa desde el navegador. |
| X / Twitter | Fotos y vídeos adjuntos al post con gallery-dl. La publicación citada y la vista previa de enlaces quedan fuera. |
| YouTube | Vídeos individuales y Shorts con yt-dlp. Un enlace a un vídeo dentro de una lista descarga ese vídeo. |
| LinkedIn | yt-dlp intenta recuperar el vídeo de un post. Comprueba los adjuntos y su orden en la interfaz para verificar el post completo o importar sus fotos. |
| TikTok y Vimeo | Intenta recuperar vídeos públicos individuales con yt-dlp. Abre los enlaces cortos de TikTok para obtener el enlace al vídeo. |
| Otras webs | Importa fotos y vídeos obtenidos desde la publicación en el navegador. La disponibilidad depende del sitio. |

## Instalación

Copia la carpeta completa en `~/.agents/skills/media-downloader/`. Usa Python 3.11 o posterior en macOS, Windows o Linux. Ten disponibles FFmpeg y FFprobe en el PATH. Instala gallery-dl y yt-dlp según las redes que uses. Para YouTube, prepara un entorno JavaScript compatible y los componentes EJS que requiera tu distribución de yt-dlp. [Guía oficial de EJS](https://github.com/yt-dlp/yt-dlp/wiki/EJS)

**macOS**

```bash
brew install ffmpeg gallery-dl yt-dlp deno
```

**Windows**

Instala Python 3.11 o posterior y una compilación de FFmpeg que incluya
`ffprobe` y el codificador `libx264`. Añade los ejecutables al PATH y abre una
nueva ventana de PowerShell. [Descargas de FFmpeg](https://ffmpeg.org/download.html)

```powershell
py -3 -m pip install --user gallery-dl "yt-dlp[default]"
Get-Command ffmpeg, ffprobe, gallery-dl, yt-dlp
py -3 "$HOME/.agents/skills/media-downloader/scripts/download.py" "URL" --compatible-mp4
```

Si PowerShell no encuentra los motores instalados con pip, añade el directorio
`Scripts` de esa instalación de Python al PATH. Para YouTube instala Deno o un
entorno JavaScript compatible según la guía de EJS.

## Uso

```bash
python3 ~/.agents/skills/media-downloader/scripts/download.py 'URL'
python3 ~/.agents/skills/media-downloader/scripts/download.py 'URL' --output ./fuentes --compatible-mp4
python3 ~/.agents/skills/media-downloader/scripts/download.py 'URL' --identify
```

La ruta por defecto es `~/Downloads/PLATAFORMA/ID/`. `--slide N` selecciona una pieza y usa una subcarpeta por defecto. `--expected-count N` registra un recuento comprobado en la publicación. El script transmite esa cantidad a la validación, por lo que no debe estimarse.

Las imágenes conservan el archivo servido. El vídeo y el audio se descargan
juntos o se unen por copia de pistas.

### MP4 compatible

`--compatible-mp4` prepara un MP4 H.264 de 8 bits (`yuv420p`) con
`faststart` y audio AAC si el vídeo tiene audio. `--mac` sigue funcionando
como alias. Las pistas compatibles se copian y el material procesado se
conserva en `.originales/`.

- En **macOS**, usa VideoToolbox si hay que recodificar el vídeo y el entorno
  permite acceder al codificador de Apple. Si el codificador falla o no
  está disponible, usa libx264 automáticamente.
- En **Windows y Linux**, el mismo comando usa libx264 por software.
  Solo lo necesita cuando el vídeo original requiere recodificación.

La salida indica el codificador. En vídeos largos o 4K, deja el proceso en
segundo plano hasta que termine la comprobación con FFmpeg.

Los resultados completos se reutilizan si coincide su hash. Un resultado incompleto de gallery-dl conserva los archivos válidos para poder reintentar. El código de salida es 0 para completo, 2 para bloqueado, incompleto o sin recuento verificado y 1 para errores locales.

## Transcripciones

Si ya hay subtítulos en la plataforma, la skill los descarga sin bajar el vídeo.
Prioriza la pista publicada por el autor en el idioma del vídeo, seguida por la
automática original. Si no hay pista utilizable, transcribe el audio en el equipo
con Whisper. Si ya descargaste un carrusel o una publicación con varios vídeos,
pasa su carpeta para recuperar el audio de cada vídeo y conservar su posición.

```bash
python3 ~/.agents/skills/media-downloader/scripts/transcribe.py 'https://youtu.be/ID_DEL_VIDEO'
python3 ~/.agents/skills/media-downloader/scripts/transcribe.py 'URL' --media-dir ./fuentes --lang es
python3 ~/.agents/skills/media-downloader/scripts/transcribe.py ./clip.mp4
```

- Las salidas son un `TXT` con marcas de tiempo, un `VTT` y un `transcript.json`.
  El JSON indica el origen por vídeo: pista publicada, pista automática, pista
  importada o Whisper local. Si no hay audio o faltan piezas, el resultado lo indica.
- Usa `--lang` para pedir una pista en un idioma o indicar el idioma del audio local.
  Si falta la pista y el audio está en otra lengua, la skill no traduce el vídeo.
- `--local` usa únicamente archivos guardados. Si ya obtuviste una pista VTT o SRT
  desde el navegador, pásala con `--captions archivo.vtt`. Si YouTube muestra
  una transcripción en la interfaz y solo puedes exportar el texto, guarda ese
  texto con las marcas disponibles.
- Para Whisper local instala `whisper-cpp` y FFmpeg. Si ya tienes un modelo
  multilingüe en la caché de whisper.cpp o HyperFrames, se puede reutilizar.
  También puedes indicar `--model /ruta/ggml-small.bin` o `MEDIA_WHISPER_MODEL`.
  El script no instala paquetes ni descarga modelos durante la transcripción.
  En Windows, usa `py -3` y añade `whisper-cli.exe` al PATH si vas a
  transcribir audio local. Las pistas de la plataforma solo requieren yt-dlp.
  [Modelos oficiales de whisper.cpp](https://github.com/ggml-org/whisper.cpp/tree/master/models)

## Descarga desde el navegador

1. Abre la publicación en la sesión ya iniciada. Registra el texto, autor y fecha cuando estén visibles. Para un carrusel, verifica todas las posiciones con los controles de la publicación y confirma dónde termina. Usa `--identify` para obtener el campo `code` que va en el manifiesto.
2. Guarda los archivos de las piezas activas y sus variantes de mayor resolución visibles. Si tu navegador conectado ofrece `pageAssets`, identifica la imagen por su `currentSrc` y usa `bundle` con su ID. Si el inventario omite la imagen y el navegador permite descargar el elemento visible, guarda el archivo directamente desde ese elemento. Comprueba cuál de las piezas precargadas está activa y descarta avatares, miniaturas y vistas previas.
3. En vídeo, deja que se cargue el clip. Si usa un reproductor `blob:` con DASH, identifica las pistas de la misma pieza usando duración, dimensiones y peticiones observadas. Si el navegador no exporta las pistas, usa únicamente los archivos ya servidos por la CDN oficial del sitio, con una petición directa sin sesión. Si son peticiones por intervalo con `bytestart` y `byteend`, puedes solicitar el recurso sin esos parámetros para intentar obtener el archivo completo. Conserva las URLs temporales fuera de los archivos entregados. Ante una denegación, un límite o pistas ambiguas, conserva el resultado parcial.
4. Escribe un manifiesto temporal con las rutas locales. Usa `expected_count` solo cuando esté verificado. Si el vídeo tiene pistas separadas, aporta `audio_path` para unirlas por copia. Con `duration` y `source_audio_expected` puedes validar que se ha recuperado toda la duración y que la pista de audio está presente.

```json
{
  "shortcode": "IDENTIFICADOR_DE_IDENTIFY",
  "expected_count": 2,
  "author": "cuenta.ejemplo",
  "published_at": "2026-01-15T12:00:00Z",
  "caption": "Texto de la publicación",
  "items": [
    {"index": 1, "kind": "image", "path": "/ruta/local/portada.jpg"},
    {"index": 2, "kind": "video", "path": "/ruta/local/video.mp4",
     "audio_path": "/ruta/local/audio.m4a", "duration": 20.78, "source_audio_expected": true}
  ]
}
```

```bash
python3 ~/.agents/skills/media-downloader/scripts/download.py 'URL' --browser-bundle /ruta/local/manifiesto.json
```

Si el sitio ofrece un adjunto original fuera de los formatos de la skill, como un PDF de LinkedIn, guarda ese adjunto desde su opción de descarga cuando proceda e informa de él por separado. Las páginas con restricciones de acceso, los directos en curso y las colecciones de varias publicaciones requieren otro flujo.

## Motores

- [gallery-dl y sus sitios admitidos](https://github.com/mikf/gallery-dl/blob/master/docs/supportedsites.md)
- [yt-dlp y sus sitios admitidos](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md)
