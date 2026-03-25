import asyncio
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path as FPath
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

from .voices import list_voices, Voice
from .synthesize import get_model, render
from .refs import download_refs

STATIC = Path(__file__).parent / "static"
ASSETS = Path("assets")


async def _startup_tasks() -> None:
    """Download fresh refs then pre-load model — runs in the background."""
    try:
        await asyncio.to_thread(download_refs)
    except Exception as exc:
        print(f"Warning: ref download failed — {exc}")
    try:
        await asyncio.to_thread(get_model)
        print("TTS model ready (main process).")
    except Exception as exc:
        print(f"Warning: model pre-load failed — {exc}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Kick off startup tasks in the background so the server is immediately available."""
    asyncio.create_task(_startup_tasks())
    yield


app = FastAPI(title="German TTS", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ── UI ──────────────────────────────────────────────────────────────────────

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


# ── Voices ──────────────────────────────────────────────────────────────────

@app.get("/api/voices", response_model=list[Voice])
def get_voices():
    return list_voices()


@app.get("/api/voices/{voice_id}/preview")
def preview_voice(voice_id: Annotated[str, FPath(pattern=r"^ref_\d+$")]):
    wav = ASSETS / f"{voice_id}.wav"
    if not wav.exists():
        raise HTTPException(status_code=404, detail="Voice not found")
    return FileResponse(str(wav), media_type="audio/wav")


# ── Synthesis ────────────────────────────────────────────────────────────────

class SynthRequest(BaseModel):
    text: str
    voice_id: str

    @field_validator("voice_id")
    @classmethod
    def valid_voice(cls, v: str) -> str:
        if not re.match(r"^ref_\d+$", v):
            raise ValueError("invalid voice_id format")
        return v


@app.post("/api/synthesize")
async def synthesize(req: SynthRequest) -> Response:
    if not (ASSETS / f"{req.voice_id}.wav").exists():
        raise HTTPException(status_code=404, detail="Voice not found")
    audio_bytes = await asyncio.to_thread(render, req.text, req.voice_id)
    return Response(content=audio_bytes, media_type="audio/wav")


# ── Entry point ──────────────────────────────────────────────────────────────

def run() -> None:
    import uvicorn
    uvicorn.run("app.server:app", host="0.0.0.0", port=8000)
