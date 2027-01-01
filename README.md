# Text vorlesen

A quiet German text-to-audio reader backed by a self-hosted Qwen3-TTS Base
inference API. Paste text, choose a voice, create audio, listen or download.
FastAPI, plain HTML/CSS/JavaScript, one worker, no database.

## Local use

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/), FFmpeg with libmp3lame,
libsndfile, private reference recordings and access to the inference API.

```sh
uv sync --frozen
cp .env.example .env
```

Set `PASSWORD`, `INFERENCE_API_KEY` and an independent random `SESSION_SECRET`
(at least 32 characters). Generate the latter with
`python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`.
Keep `.env` private. `APP_ORIGIN` must match the URL used in the browser.

```sh
uv run uvicorn app.server:app --host 127.0.0.1 --port 8765 --workers 1
```

Open <http://127.0.0.1:8765/> and sign in. Text and the chosen voice save in the
browser. Refresh reconnects to a running job without submitting it again.
Selecting text changes the main action to **Auswahl erstellen**. The previous
recording remains usable while another runs. Playback never starts automatically.

## Private voice bundle

Voice data is **not distributed with this repository or its container image**.
Supply your own appropriately authorized references in the ignored `assets/`
directory, or mount it at `/app/assets` in the container. There are no external
voice lookups or ElevenLabs runtime calls.

`assets/voices.json` is an array of records with this shape; the matching
`<id>.wav` is mono audio between 1 and 30 seconds with an exact transcript:

```json
[
  {
    "id": "my_narrator",
    "name": "My narrator",
    "active": true,
    "transcript": "Exact words spoken in the reference recording.",
    "source_name": "My recording",
    "source_url": "https://example.org/recording-provenance"
  }
]
```

Keep acquisition details, hashes, permissions and attribution with the private
bundle. Its recordings and transcripts are not covered by the application's
license. Inactive records can remain recoverable with `"active": false`.

## API and behavior

All application routes require the signed login cookie. Modifying requests,
including login/logout, also require an `Origin` header matching `APP_ORIGIN`.
Unauthenticated API requests return JSON `401`; browser pages redirect to login.
Sessions expire after seven days of inactivity. Changing the password invalidates
sessions. Login attempts are rate limited in memory.

- `GET /api/voices` and `GET /api/voices/{id}/preview`: catalog and reference WAV.
- `GET /api/speech-capabilities`: supported text controls.
- `POST /api/syntheses`: create a job; returns `202` with ID and status URL.
- `GET /api/syntheses/{id}`: state, progress, error and completed audio URL.
- `GET /api/syntheses/{id}/audio`: complete file; `409` until ready, `404` on expiry.
- `DELETE /api/syntheses/{id}`: cancel waiting/active work.
- `POST /api/synthesize`: synchronous complete-file interface.

Example JSON: `{"text":"Hallo. Wir haben Zeit.","voice_id":"my_narrator","format":"mp3"}`.
Text must contain 1–20,000 characters and a valid catalog voice ID. Optional
`speed` is 0.5–2.0; optional `seed` is an integer 0–4294967295. The UI uses normal
speed and automatic randomness. Selections use both `selection_start` and
`selection_end`: Unicode code-point offsets into the full original text, end
exclusive. Formats: MP3, WAV, Opus, AAC, FLAC and raw signed 16-bit little-endian
mono 24-kHz PCM.

Qwen Base supplies ordinary cloned narration. Whispering, laughter and emotion
tags are unsupported. Explicit `[pause:800ms]` pauses remain supported in text
(1–3,000 ms); `\[` and `\]` escape literal brackets. Unknown/malformed annotations
fail with a text position before inference. Paragraphs and sentence endings drive
natural pauses; breaths and endings are not trimmed.

One worker accepts eight waiting jobs, with a 20-minute deadline and bounded
transient retries. Results expire after one hour. **Jobs and recordings do not
survive an app restart.** Failed/cancelled jobs expose no partial download. Download
recordings to keep them. The two latest results remain available in the browser.

## Deployment

The `deploy/` Helm chart targets the existing Cilium Gateway and TLS listener for
`tts-ui.blizzard.busykoala.io`. Use one replica and worker; `Recreate` prevents two
processes from serving incompatible in-memory job states. Voice data persists on
an externally managed `tts-ui-voices` PVC (1 GiB, `local-data`); generated audio
uses temporary storage. Neither the PVC nor secrets belong to the Helm release.

Bootstrap namespace `tts-ui`, copy and verify the private bundle into that PVC,
and create `tts-ui-session` with an independent `SESSION_SECRET`. The shared
Gateway's `https-6` listener, certificate and DDNS entry are maintained in the
platform repository. No inference-server changes are required.

GitHub Actions checks, builds and publishes `ghcr.io/busykoala/tts-ui`, then
deploys the immutable digest for the current `main` commit. Configure repository
secrets `PASSWORD`, `INFERENCE_API_KEY` and raw `KUBECONFIG` content. It manages
`tts-ui-app` separately from the persistent signing secret. The pod uses the
internal inference service and runs as a non-root user with a read-only root
filesystem. A rollout discards active jobs and temporary recordings.

**First publication:** GHCR initially creates a private package. Make the package
public in its GitHub package settings, then rerun the workflow. Deployment checks
anonymous access and never creates an image pull secret. Pull requests only run
checks and the isolated image smoke test; they do not publish or deploy.

Public `/healthz` and `/readyz` return generic status only. Readiness requires the
worker, inference credentials and a valid private voice catalog, without invoking
the GPU. The login page, its stylesheet/fonts and `/source` are also public.
Other application routes, docs, previews and audio are protected. Use HTTPS in
production: cookie security follows `APP_ORIGIN`. The internal-only service trusts
proxy headers from the cluster Gateway; do not expose its container port directly.

With `OTEL_EXPORTER_OTLP_ENDPOINT` set the app sends traces over OTLP/HTTP and logs
JSON lines; `app/telemetry.py` lists what may leave, never a text, a voice or a query
string.

Run `uv run ruff check app tests`, `uv run ruff format --check app tests`,
`uv run python -m unittest discover -s tests` and `node --check app/static/app.js`
for basic checks. Manual/browser verification and audio checks use temporary scripts
outside this repository; the only test file guards what leaves with the telemetry.
CI additionally smoke-tests authentication and image isolation.

## License

Application code: **AGPL-3.0-or-later**, see [LICENSE](LICENSE). The **Quellcode**
link offers the source corresponding to the deployed commit. Locally hosted IBM
Plex Sans and Source Serif 4 retain their SIL Open Font License notices alongside
the fonts. Private voice assets have their own provenance and reuse terms.
