# Voice assistant for Open WebUI

Open WebUI uses **WhisperKit** for speech-to-text (STT) and **Piper** for
text-to-speech (TTS). Both run as native services on an Apple Silicon Mac.
The main Open WebUI stack runs on WSL2 and reaches the Mac over the LAN.
The language model handles the conversation separately from transcription
and speech synthesis.

## Architecture

| Function | Open WebUI API base URL | Mac loopback service |
|---|---|---|
| Speech-to-text | `http://<LAN_HOSTNAME>/stt/v1` | WhisperKit on `127.0.0.1:50060` |
| Text-to-speech | `http://<LAN_HOSTNAME>/tts/v1` | Piper adapter on `127.0.0.1:50062` |

`LAN_HOSTNAME` is the Mac gateway hostname; its Compose default is
`alka-homelab.local`. `STACK_HOSTNAME` is the separate Open WebUI and MCP
hostname. Make sure the Mac hostname resolves and is reachable from the
Open WebUI container, not just from your browser or the WSL2 shell.

The Mac `caddy-mlx` service in [`docker-compose.ai.yml`](../docker-compose.ai.yml)
uses [`caddy/Caddyfile.ai`](../caddy/Caddyfile.ai) to remove `/stt` or `/tts`
and forward the remaining `/v1/...` path. These routes are LAN-only and
neither audio service goes through the MLX gateway. The browser sends
audio to Open WebUI; Open WebUI calls the voice backends.

## Set up the Mac services

1. Install `whisperkit-cli` and download the Core ML
   `openai_whisper-large-v3_turbo_954MB` model. The checked-in template
   expects the model directory under `~/WhisperKit-models/`.
2. Set up `~/PiperTTS/` with a Python virtual environment containing
   `piper1-gpl`, `fastapi`, and `uvicorn`. Copy
   [`piper_openai_server.py`](../piper/piper_openai_server.py) into that
   directory. Put each configured voice's `.onnx` file and matching
   `.onnx.json` metadata in `~/PiperTTS/voices/`.
3. Use the included LaunchAgent templates:
   [WhisperKit](../whisperkit/net.alkahomelab.whisperkit-stt.plist)
   and [Piper](../piper/net.alkahomelab.piper-tts.plist).
   Install copies under `~/Library/LaunchAgents/`. Replace
   `/Users/[operator]` with the actual absolute home path and check the
   executable, model, and working-directory paths. Create
   `~/Library/Logs/alka-homelab/` before loading the agents.
4. Validate and load each installed agent as the Mac user who will run it.
   The example below shows WhisperKit; use `net.alkahomelab.piper-tts`
   for Piper.

   ```bash
   label=net.alkahomelab.whisperkit-stt
   agent="$HOME/Library/LaunchAgents/$label.plist"
   plutil -lint "$agent"
   launchctl bootstrap "gui/$(id -u)" "$agent"
   launchctl print "gui/$(id -u)/$label"
   ```

The agents start on user login and restart after an unsuccessful exit.
They bind to loopback. The Piper adapter does not validate Bearer tokens,
so keep its port unexposed and use the LAN gateway for client access.

## Configure Open WebUI

In the admin audio settings, use the **OpenAI** engine for both services
and enter the settings below. Compare an existing instance with the
`AUDIO_STT_*` and `AUDIO_TTS_*` values in
[`docker-compose.yml`](../docker-compose.yml); saved settings take
precedence over Compose defaults.

| Setting | STT | TTS |
|---|---|---|
| Engine | `openai` | `openai` |
| API base URL | `http://<LAN_HOSTNAME>/stt/v1` | `http://<LAN_HOSTNAME>/tts/v1` |
| Model | `whisper-large-v3-turbo` | `tts-1` |
| API key setting | `WHISPERKIT_API_KEY` | `PIPER_TTS_API_KEY` |
| Default voice | — | `en_US-ryan-high` |

To try it, open a chat, grant microphone access, record a message, and
play the reply. Browser microphone capture requires a secure context,
such as HTTPS or `localhost`; plain HTTP on a LAN hostname may not offer
microphone access. The [stack Caddy configuration](../caddy/Caddyfile.stack)
permits the microphone for its own origin via `microphone=(self)`.

WhisperKit can detect the spoken language. Piper selects a voice from
Open WebUI's `voice` field; it does not detect the reply language.
Where a model's Open WebUI settings expose a voice override, set it for
conversations in that language:

| Language | Installed voice ID |
|---|---|
| English (US) | `en_US-ryan-high` (default), `en_US-amy-medium` |
| German | `de_DE-thorsten-high` |
| Slovak | `sk_SK-lili-medium` |

A tutor can use an available chat model with a suitable system prompt;
the historical `Gemma_4_Tutor` entry and its downloader are no longer part of
this checkout. See the [MLX guide](../mlx/README.md) for available models.

## Verify and troubleshoot

On the Mac, check both loopback services before testing through Caddy:

```bash
curl -fsS http://127.0.0.1:50060/health
curl -fsS http://127.0.0.1:50062/health
```

On the LAN, set `LAN_HOSTNAME` in your shell and test the gateway with a
local WAV sample and a short sentence:

```bash
: "${LAN_HOSTNAME:?Set the Mac gateway hostname}"
curl -fsS "http://${LAN_HOSTNAME}/stt/v1/audio/transcriptions" \
  -F 'file=@sample.wav' -F 'model=whisper-large-v3-turbo'

curl -fsS "http://${LAN_HOSTNAME}/tts/v1/audio/speech" \
  -H 'Content-Type: application/json' \
  --data '{"model":"tts-1","voice":"en_US-ryan-high","input":"Voice check."}' \
  -o voice-check.wav
```

- **Loopback fails:** Check `launchctl print` for the relevant label and
  `~/Library/Logs/alka-homelab/whisperkit-server.log` or
  `~/Library/Logs/alka-homelab/piper-tts.log`. To restart a loaded agent,
  run `launchctl kickstart -k "gui/$(id -u)/$label"`.
- **Loopback works but the LAN probe fails:** Check the Mac Caddy service
  and whether `LAN_HOSTNAME` is reachable from the Open WebUI container.
  The public Cloudflare hostname does not serve the Mac voice routes.
- **LAN probes work but the chat fails:** Check the saved Open WebUI audio
  settings. A missing microphone control may be a browser permission or
  secure-context issue. An unexpected English voice can mean Piper received
  an unknown voice ID and fell back to `en_US-ryan-high`.
- **Transcription quality is poor:** Compare against the full `large-v3`
  model with the same real recording. On the Mac, after installing the
  full model where the script expects it, run
  `bash whisperkit/start-full-model.sh` to start the comparison instance
  on `127.0.0.1:50061`. Test it directly on the Mac; the standard Caddy
  STT route still targets the turbo service on port `50060`.

The Piper adapter returns WAV audio and accepts up to 4,000 characters
per synthesis request. Voice Mode is turn-based; it does not provide
full-duplex conversation or streaming partial transcripts.
