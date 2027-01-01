"""Speech editor HTTP routes and application lifecycle."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import telemetry
from .auth import AccessMiddleware, AuthConfig, LoginLimiter, login, login_page
from .jobs import JobManager
from .speech import MEDIA_TYPES, SpeechError, SpeechService, SynthRequest
from .voices import ASSETS, ROOT, Voice, list_voices, voice_catalog

load_dotenv(ROOT / ".env")
telemetry.start()
STATIC = Path(__file__).resolve().parent / "static"
AUTH = AuthConfig.from_env()
LOGIN_TEMPLATE = (STATIC / "login.html").read_text(encoding="utf-8")
LOGIN_LIMITER = LoginLimiter()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    async with httpx.AsyncClient() as client:
        app.state.speech = SpeechService(
            client,
            os.getenv(
                "INFERENCE_API_BASE", "https://inference.blizzard.busykoala.io/v1"
            ),
            os.getenv("INFERENCE_API_KEY", ""),
            os.getenv("INFERENCE_MODEL", "speech"),
        )
        app.state.jobs = JobManager(app.state.speech)
        app.state.jobs.start()
        try:
            yield
        finally:
            await app.state.jobs.close()
            telemetry.flush()


app = FastAPI(
    title="Text vorlesen", lifespan=lifespan, telemetry=telemetry.fastapi_settings()
)
app.add_middleware(AccessMiddleware, config=AUTH)
app.add_middleware(
    SessionMiddleware,
    secret_key=AUTH.signing_key,
    session_cookie="tts_session",
    max_age=7 * 24 * 3600,
    same_site="lax",
    https_only=AUTH.secure,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/healthz", include_in_schema=False)
def health():
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
def ready(request: Request):
    try:
        worker = request.app.state.jobs.worker
        available = bool(os.getenv("INFERENCE_API_KEY")) and bool(voice_catalog())
        available = available and worker is not None and not worker.done()
    except (OSError, ValueError, KeyError):
        available = False
    return JSONResponse(
        {"status": "ready" if available else "unavailable"}, 200 if available else 503
    )


@app.get("/login", include_in_schema=False)
def login_form(request: Request):
    return (
        RedirectResponse("/", status_code=303)
        if request.session.get("authenticated")
        else login_page(LOGIN_TEMPLATE)
    )


@app.post("/login", include_in_schema=False)
async def sign_in(request: Request):
    return await login(request, AUTH, LOGIN_LIMITER, LOGIN_TEMPLATE)


@app.post("/logout", include_in_schema=False)
def sign_out(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/source", include_in_schema=False)
def source():
    return RedirectResponse(AUTH.source_url, status_code=303)


@app.exception_handler(SpeechError)
async def speech_error(_request: Request, exc: SpeechError):
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/speech-capabilities")
def speech_capabilities(request: Request):
    return JSONResponse(
        request.app.state.speech.capabilities(), headers={"Cache-Control": "no-store"}
    )


@app.get("/api/voices", response_model=list[Voice])
def get_voices():
    return list_voices()


@app.get("/api/voices/{voice_id}/preview")
def preview_voice(voice_id: str):
    if voice_id not in voice_catalog():
        raise HTTPException(404, "Diese Stimme ist nicht verfügbar.")
    return FileResponse(ASSETS / f"{voice_id}.wav", media_type="audio/wav")


@app.post("/api/synthesize")
async def synthesize(body: SynthRequest, request: Request):
    audio = await request.app.state.speech.synthesize(body)
    return Response(
        audio,
        media_type=MEDIA_TYPES[body.format],
        headers={"Content-Disposition": f'inline; filename="aufnahme.{body.format}"'},
    )


@app.post("/api/syntheses", status_code=202)
async def create_synthesis(body: SynthRequest, request: Request):
    job = request.app.state.jobs.submit(body)
    return JSONResponse(
        job.status(), status_code=202, headers={"Location": f"/api/syntheses/{job.id}"}
    )


def get_job(request: Request, job_id: str):
    job = request.app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(
            404, "Diese Aufnahme ist abgelaufen oder der Server wurde neu gestartet."
        )
    return job


@app.get("/api/syntheses/{job_id}")
async def synthesis_status(job_id: str, request: Request):
    return JSONResponse(
        get_job(request, job_id).status(), headers={"Cache-Control": "no-store"}
    )


@app.delete("/api/syntheses/{job_id}")
async def cancel_synthesis(job_id: str, request: Request):
    job = get_job(request, job_id)
    await request.app.state.jobs.cancel(job)
    return job.status()


@app.get("/api/syntheses/{job_id}/audio")
async def synthesis_audio(job_id: str, request: Request):
    job = get_job(request, job_id)
    if job.state != "completed":
        raise HTTPException(409, job.error or "Die Aufnahme ist noch nicht fertig.")
    return FileResponse(
        job.path,
        media_type=MEDIA_TYPES[job.format],
        filename=f"aufnahme.{job.format}",
        content_disposition_type="inline",
        headers={"Cache-Control": "no-store"},
    )
