set -euo pipefail
if curl -sf --max-time 3 http://127.0.0.1:50061/health >/dev/null 2>&1; then
  echo "large-v3 server uz bezi na 127.0.0.1:50061"
  exit 0
fi
launchctl submit -l wk.full -- /opt/homebrew/bin/whisperkit-cli serve \
  --model-path "$HOME/WhisperKit-models/openai_whisper-large-v3_947MB" \
  --host 127.0.0.1 --port 50061
echo "startovane (launchd label wk.full), model sa nabita ~60-90s"
for i in $(seq 1 24); do
  sleep 5
  if curl -sf --max-time 3 http://127.0.0.1:50061/health >/dev/null 2>&1; then
    echo "ready: http://127.0.0.1:50061/v1/audio/transcriptions"
    exit 0
  fi
done
echo "POZOR: do 120s sa nespustil; log: ~/Library/Logs/alka-homelab/whisperkit-server.log"
exit 1
