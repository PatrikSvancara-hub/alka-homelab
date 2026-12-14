"""OpenAI-compatible TTS server on top of piper1-gpl (PiperVoice).

Endpoints (what Open WebUI's `openai` TTS engine calls):
  GET  /health
  GET  /v1/models
  GET  /v1/audio/voices
  POST /v1/audio/speech   {model, voice, input, speed?, response_format?}

Voices live in ./voices (downloaded with piper.download_voices).
The Bearer token is accepted and ignored — keep this bound to loopback only.
"""

import io
import wave
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from piper import PiperVoice, SynthesisConfig

VOICE_DIR = Path(__file__).parent / "voices"
DEFAULT_VOICE = "en_US-ryan-high"
ALLOWED = {
    "en_US-ryan-high",
    "en_US-amy-medium",
    "de_DE-thorsten-high",
    "sk_SK-lili-medium",
}

app = FastAPI(title="piper-openai-tts")
_voices: dict[str, PiperVoice] = {}


def get_voice(key: str) -> PiperVoice:
    if key not in ALLOWED:
        key = DEFAULT_VOICE
    if key not in _voices:
        _voices[key] = PiperVoice.load(str(VOICE_DIR / f"{key}.onnx"))
    return _voices[key]


class SpeechRequest(BaseModel):
    model: str = "tts-1"
    input: str
    voice: str = DEFAULT_VOICE
    speed: float | None = None
    response_format: str = "wav"


@app.get("/health")
def health():
    return {"status": "ok", "voices": sorted(ALLOWED), "default": DEFAULT_VOICE}


@app.get("/v1/models")
def models():
    return {
        "object": "list",
        "data": [{"id": "tts-1", "object": "model", "owned_by": "piper"}],
    }


@app.get("/v1/audio/voices")
def voices():
    entries = [
        {
            "voice_id": v,
            "id": v,
            "name": v,
            "language": v.split("_")[1].lower() if "_" in v else "en",
        }
        for v in sorted(ALLOWED)
    ]
    return {"voices": entries, "data": entries, "object": "list"}


@app.post("/v1/audio/speech")
def speech(req: SpeechRequest):
    text = req.input.strip()
    if not text:
        raise HTTPException(422, "empty input")
    if len(text) > 4000:
        raise HTTPException(413, "input too long (max 4000 chars)")
    voice = get_voice(req.voice)
    syn = None
    if req.speed and req.speed != 1.0:
        syn = SynthesisConfig(length_scale=max(0.25, min(4.0, 1.0 / req.speed)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        voice.synthesize_wav(text, wav, syn_config=syn)
    return Response(
        content=buf.getvalue(),
        media_type="audio/wav",
        headers={"Content-Disposition": 'inline; filename="speech.wav"'},
    )
