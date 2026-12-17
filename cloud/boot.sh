#!/bin/bash
# Prism's cloud engine, run when a RunPod pod starts: ComfyUI and Ollama behind a token gate on port 8000.
# Everything lives in /workspace (the pod's own disk, kept while it's stopped), so later starts are quick.
set -u
W=/workspace
P=$W/prism
mkdir -p "$P"
exec > >(tee -a "$P/boot.log") 2>&1
state() { echo "$1" > "$P/state"; echo "== $1 ($(date -u +%H:%M:%S))"; }
echo "== boot $(date -u)"

# the gate first, so Prism can watch the setup
state "Setting up"
echo "$PRISM_GATE" | base64 -d > "$P/gate.py"
if [ ! -x "$W/venv/bin/python" ]; then
  python3 -m venv --system-site-packages "$W/venv" || { state "Failed: no python venv"; sleep infinity; }
fi
. "$W/venv/bin/activate"
python -c "import aiohttp" 2>/dev/null || pip install -q aiohttp
nohup python "$P/gate.py" > "$P/gate.log" 2>&1 &

state "Installing ComfyUI"
if [ ! -d "$W/ComfyUI/.git" ]; then
  git clone --depth 1 https://github.com/comfyanonymous/ComfyUI "$W/ComfyUI" || { state "Failed: couldn't download ComfyUI"; sleep infinity; }
else
  git -C "$W/ComfyUI" pull --ff-only || true
fi
pip install -q -r "$W/ComfyUI/requirements.txt" || state "Warning: some ComfyUI requirements failed"

state "Installing Ollama"
OLLAMA="$W/ollama/bin/ollama"
if [ ! -x "$OLLAMA" ]; then
  mkdir -p "$W/ollama"
  curl -fsSL https://ollama.com/download/ollama-linux-amd64.tgz | tar -xz -C "$W/ollama" \
    || (curl -fsSL https://ollama.com/install.sh | sh && OLLAMA=$(command -v ollama))
fi
[ -x "$OLLAMA" ] || OLLAMA=$(command -v ollama || echo "")

state "Starting"
if [ -n "$OLLAMA" ]; then
  OLLAMA_MODELS="$W/ollama/models" OLLAMA_HOST=127.0.0.1:11434 OLLAMA_KEEP_ALIVE=30m OLLAMA_FLASH_ATTENTION=1 \
    nohup "$OLLAMA" serve > "$P/ollama.log" 2>&1 &
fi
cd "$W/ComfyUI"
nohup python main.py --listen 127.0.0.1 --port 8188 --preview-method auto --disable-auto-launch > "$P/comfy.log" 2>&1 &
for _ in $(seq 1 180); do
  curl -fs -m 2 http://127.0.0.1:8188/system_stats >/dev/null && break
  sleep 2
done
state "Ready"
wait
sleep infinity
