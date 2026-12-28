
import os
import re
import secrets
import subprocess
import uuid
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import (
    HTMLResponse, JSONResponse, FileResponse
)
from starlette.routing import Route

BASE = Path("/tmp/ffmpeg")
INPUT = BASE / "input"
OUTPUT = BASE / "output"

INPUT.mkdir(parents=True, exist_ok=True)
OUTPUT.mkdir(parents=True, exist_ok=True)

mcp = FastMCP("Claude FFmpeg Video Editor")


def safe_name(name):
    name = Path(name).name
    if not re.fullmatch(r"[\w.-]+", name):
        raise ValueError("Nama file tidak valid")
    return name


@mcp.tool()
def list_videos() -> str:
    """Melihat daftar video yang tersedia untuk diedit."""
    files = [
        p.name for p in INPUT.iterdir()
        if p.is_file()
    ]
    return str(files)


@mcp.tool()
def video_info(filename: str) -> str:
    """Membaca durasi dan resolusi video."""
    name = safe_name(filename)
    path = INPUT / name

    if not path.is_file():
        return "Video tidak ditemukan."

    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries",
            "format=duration:stream=width,height",
            "-of", "json", str(path)
        ],
        capture_output=True,
        text=True,
        timeout=30
    )

    if result.returncode != 0:
        return "Gagal membaca informasi video."

    return result.stdout


@mcp.tool()
def make_vertical_short(
    filename: str,
    fit: str = "crop"
) -> str:
    """Mengubah video menjadi MP4 vertikal 9:16."""

    name = safe_name(filename)
    source = INPUT / name

    if not source.is_file():
        return "Video input tidak ditemukan."

    if source.suffix.lower() not in (
        ".mp4", ".mov", ".mkv", ".webm"
    ):
        return "Format video tidak didukung."

    if fit == "crop":
        vf = (
            "scale=1080:1920:"
            "force_original_aspect_ratio=increase,"
            "crop=1080:1920,"
            "setsar=1"
        )
    elif fit == "pad":
        vf = (
            "scale=1080:1920:"
            "force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,"
            "setsar=1"
        )
    else:
        return "Pilih crop atau pad."

    output_name = (
        Path(name).stem + "_" +
        uuid.uuid4().hex[:8] + ".mp4"
    )
    destination = OUTPUT / output_name

    command = [
        "ffmpeg", "-y",
        "-i", str(source),
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(destination)
    ]

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=300
        )
    except subprocess.TimeoutExpired:
        return "Proses melebihi batas waktu 300 detik."

    if result.returncode != 0:
        return "FFmpeg gagal memproses video: " + result.stderr[-1500:]

    return (
        "Video berhasil dibuat: " + output_name +
        ". Buka dashboard server untuk mengunduhnya."
    )


class TokenMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path == "/":
            return await call_next(request)

        if request.url.path == "/health":
            return JSONResponse({"status": "online"})

        expected = os.environ.get("MCP_API_KEY", "")
        received = request.headers.get("authorization", "")

        if not expected or not secrets.compare_digest(
            received, "Bearer " + expected
        ):
            return JSONResponse(
                {"error": "Unauthorized"},
                status_code=401
            )

        return await call_next(request)


async def home(request):
    return HTMLResponse("""
    <!doctype html>
    <html>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Claude FFmpeg</title>
    <body style="font-family:Arial;padding:20px">
    <h2>Claude FFmpeg Video Editor</h2>
    <p>Masukkan API key server:</p>
    <input id="key" type="password" placeholder="MCP API KEY"
      style="width:100%;padding:12px">
    <h3>Upload video</h3>
    <input id="file" type="file" accept="video/*">
    <button onclick="upload()">Upload</button>
    <p id="status"></p>
    <h3>Daftar file</h3>
    <button onclick="refresh()">Refresh</button>
    <div id="files"></div>

    <script>
    async function upload() {
      const key = document.getElementById('key').value;
      const file = document.getElementById('file').files[0];
      if (!key || !file) return alert('Isi API key dan pilih video');

      const data = new FormData();
      data.append('file', file);

      const r = await fetch('/upload', {
        method: 'POST',
        headers: {'Authorization': 'Bearer ' + key},
        body: data
      });
      document.getElementById('status').textContent =
        await r.text();
      refresh();
    }

    async function refresh() {
      const key = document.getElementById('key').value;
      const r = await fetch('/files', {
        headers: {'Authorization': 'Bearer ' + key}
      });
      if (!r.ok) return alert('Gagal mengambil daftar file');

      const data = await r.json();
      const box = document.getElementById('files');
      box.replaceChildren();

      for (const name of data.files) {
        const button = document.createElement('button');
        button.textContent = 'Download ' + name;
        button.onclick = async () => {
          const res = await fetch('/download/' +
            encodeURIComponent(name), {
              headers: {'Authorization': 'Bearer ' + key}
            });
          if (!res.ok) return alert('Download gagal');
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          const a = document.createElement('a');
          a.href = url;
          a.download = name;
          a.click();
          URL.revokeObjectURL(url);
        };
        box.appendChild(button);
        box.appendChild(document.createElement('br'));
      }
    }
    </script>
    </body>
    </html>
    """)


async def upload(request):
    form = await request.form()
    file = form.get("file")

    if file is None or not getattr(file, "filename", None):
        return JSONResponse({"error": "Pilih video"}, status_code=400)

    name = safe_name(file.filename)

    if Path(name).suffix.lower() not in (
        ".mp4", ".mov", ".mkv", ".webm"
    ):
        return JSONResponse({"error": "Format tidak didukung"}, status_code=400)

    destination = INPUT / name
    total = 0

    try:
        with destination.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > 100 * 1024 * 1024:
                    raise ValueError("Ukuran maksimal 100 MB")
                out.write(chunk)
    except Exception as exc:
        destination.unlink(missing_ok=True)
        return JSONResponse({"error": str(exc)}, status_code=400)

    return JSONResponse({"uploaded": name, "bytes": total})


async def files(request):
    names = [
        p.name for folder in (INPUT, OUTPUT)
        for p in folder.iterdir() if p.is_file()
    ]
    return JSONResponse({"files": names})


async def download(request):
    name = safe_name(request.path_params["filename"])

    for folder in (OUTPUT, INPUT):
        path = folder / name
        if path.is_file():
            return FileResponse(path, filename=name)

    return JSONResponse({"error": "File tidak ditemukan"}, status_code=404)


app = mcp.streamable_http_app()

app.router.routes.extend([
    Route("/", home),
    Route("/health", lambda request: JSONResponse({"status": "online"})),
    Route("/upload", upload, methods=["POST"]),
    Route("/files", files),
    Route("/download/{filename}", download)
])

app.add_middleware(TokenMiddleware)
