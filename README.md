# Prism

A local AI workstation: chat, code, images and video, all running on your own GPU, in one window
made of liquid glass.

| Tab | What it does |
|---|---|
| **Chat** | Talk to any Ollama model. It can search the web and read pages, run Python (charts show inline), do exact maths, remember facts about you, and drive every installed image, video and speech model. When you ask for a picture or a clip, it writes a detailed prompt and generates it; then it can edit or animate the result. Every reply has **Read aloud**. **Temporary** (on the new-chat screen) starts a chat that isn't listed, uses no memories and is deleted when you leave it. The sidebar's **Chat / Code** switch flips to Code. |
| **Code** (in Chat) | Point it at a project folder. The agent lists, reads, searches and edits files (showing a diff), runs commands and tests, and looks up docs on the web. A file tree and an editor sit beside the chat and refresh as it works. Shell commands can ask for your approval first. |
| **Image** | Create, Edit and Enhance (upscale, background removal): model, aspect-ratio presets, steps, guidance, seed, batch, with a live preview that sharpens as the image forms. Edit and Enhance appear once a model for them is installed. |
| **Video** | Text or image to video: resolution, length (slider to 20 s, type up to 60 s), turbo, steps and a start-frame drop zone. |
| **3D** | A picture of one object becomes a textured 3D model (TRELLIS.2). |
| **Speech** | Text to speech with **Breeze TTS 2** (English and Chinese, vocal events like (laugh)) or **Qwen3-TTS** (10 languages, nine built-in voices, about twice real time). Built-in described voices, "Describe a new voice…", a delivery direction, and cloned voices from a 5–20 s clip or any clip in the Gallery ("Use as voice"). |
| **Sound** | Sound effects, one-shots, instrument parts and music from a description with **Stable Audio 3.0 Small SFX** (effects) and **Stable Audio 3.0 Medium** (music), through the same ComfyUI workflow, plus **MOSS-SoundEffect v2** (OpenMOSS, Apache-2.0, 48 kHz, up to 30 s, about 20 s a take) running outside ComfyUI from `../moss-tts`; the tab picks MOSS-SoundEffect for effects and one-shots and Medium for instruments and music, until you choose a model yourself: kind of sound, length up to 300 s, and an optional step where a small Qwen model polishes a short idea into a detailed prompt. Song models (ACE-Step, YuE) appear under Music once installed. Chat can make sounds too (`generate_sound`). |
| **Gallery** | Everything you've made, searchable by prompt, laid out left to right, newest first. Videos and 3D models stay still until you point at them. Open an item to save it, copy its prompt, animate, edit or remix it, ask the chat about it, or set it as your wallpaper. |
| **Models** | One-click downloads. **Language**: the Ollama library (pick a size chip), any GGUF on Hugging Face (pick a quantisation, with a hint for whether it fits your GPU and RAM; gated repos show what to do on Hugging Face first, and qualities split into several files are marked, since Ollama can't download those) or pull by name. **Image & Video**: about 200 open models from ComfyUI's official workflows (Qwen-Image, Z-Image, FLUX.2, Krea, Wan 2.2, LTX-2, MiniMax H3, Hunyuan…), each downloaded with the exact files it needs. Also a list of model files on disk and a downloads queue with speed and ETA. |
| **Settings** | What the computer is doing (GPU and RAM meters, what's running with Stop buttons, what's holding video memory, Free all video memory), engines (start and stop Ollama and ComfyUI), appearance, default models and voice, context window, temperature, thinking, tool approvals, SearXNG, KV-cache precision, remote access and memory. The VRAM ring in the rail opens it. |

## Run it

```bash
cd Prism
uv venv .venv -p 3.11 && uv pip install --python .venv/bin/python -r requirements.txt   # first time only
.venv/bin/python run.py --open
```

Or double-click **Prism** on the desktop. It runs `launch-prism.sh`, which starts Prism in the
background (inside the `claude-desktop` distrobox when launched from the host, override with
`PRISM_BOX`) and opens it in your browser. If Prism is already running, it just opens the page. The
log is `data/logs/prism.log`. To stop it, use **Settings → Engines → Quit Prism**.

Open http://127.0.0.1:8420. Prism starts **Ollama** and **ComfyUI** in the background when it
needs them, and stops them when you close it. An engine you started yourself is left running.
Inside a distrobox/toolbox container it runs them on the host with `distrobox-host-exec`, where
the NVIDIA driver lives.

It needs:

- **Ollama**, installed on the machine (the `ollama` command).
- **ComfyUI** with its own venv. Prism looks for `../ComfyUI` (next to this folder); otherwise set
  the folder in Settings → Engines or with `PRISM_COMFY_DIR`. If the folder has a `run.sh`, Prism
  starts ComfyUI with it.

Options: `--port` / `PRISM_PORT` (default 8420), `--host` / `PRISM_HOST`, and `PRISM_DATA` for
where chats, the gallery and settings live (default `./data`).

## Use it from your phone (Tailscale)

Prism only listens on 127.0.0.1. To reach it from your phone, install Tailscale on both devices,
signed in to the same account, then turn on **Settings → Remote access → Open Prism to my
tailnet**. Prism asks Tailscale to serve it at `https://<this machine>.<tailnet>.ts.net:8420` and
shows that address with a QR code. On an iPhone, Share → Add to Home Screen installs it as an app.

- Only devices signed in as the account that owns this computer get in. Shared-in users and tagged
  devices are refused, using the identity Tailscale attaches to each request.
- Nothing is published to the internet: Prism never uses 443, 8443 or 10000, the ports Tailscale
  Funnel can make public.
- Every request is checked for the right host name (against DNS rebinding) and, if it changes
  something, for coming from Prism's own page (against cross-site requests from other tabs).
- Quit is only offered on this computer, since a phone couldn't start Prism again.
- Turning the switch off removes Prism from Tailscale's serve settings. Your other serve and Funnel
  entries are never touched.

The tailnet needs HTTPS certificates turned on (Tailscale admin console → DNS). The computer must be
on and Prism running; the desktop launcher starts it.

## How it works

```
browser (Preact + htm, no build step)
   │  REST + server-sent events
   ▼
prism/server.py ── agent.py ── tools/ (web, media, code, misc)
   │  └ remote.py (Tailscale serve, request guard)
   │                 │
   │                 └── ollama.py → Ollama  /api/chat (streaming, tools, thinking, num_ctx)
   ├── catalog.py + workflow.py → ComfyUI templates → API prompts
   ├── generate.py → comfy.py → ComfyUI  /prompt, websocket progress + previews
   └── downloads.py (Ollama pulls, 8-connection resumable HF downloads)
```

- **Context window.** The ring in the chat header shows how full the window was on the last
  reply. Click it to pick a size (2K up to the model's maximum). It also estimates the KV-cache
  memory at your cache precision. Prism starts Ollama with flash attention and a q8 KV cache, which
  halves context memory. If a conversation outgrows the window, the oldest turns are dropped, and
  you're told.
- **One GPU, two engines.** With *Smart VRAM swapping* on, Prism unloads the language model before
  it generates an image or video and frees ComfyUI's memory before the model's next turn. Each swap
  waits until the memory is actually released, so neither engine has to fit beside the other.
- **Any template becomes a form.** `workflow.py` flattens a ComfyUI editor workflow (subgraphs,
  reroutes, bypassed nodes, positional widget values) into an API prompt, using the server's
  `/object_info`. It then finds the knobs: prompt, negative prompt, size, seed, steps, CFG,
  duration, fps and input images. Widgets added or renamed since a workflow was saved fall back to
  their defaults. Your own saved workflows in `ComfyUI/user/default/workflows` appear too, as
  "(your workflow)".
- **Speech engines.** Each speech model runs as its own small server that Prism starts on the host when needed: Breeze's `breeze_infer.api` (from `../breeze-tts`, port 7861, about 7.7 GB of VRAM) or `engines/qwen3_tts_server.py` with `../qwen3-tts/.venv` (port 7862; its CustomVoice, VoiceDesign and Base models load on demand, two at a time, about 4.5 GB each). Only one runs at a time; it stops when chat, image or video work needs the card, or after 10 idle minutes. Long text is spoken in passages of about 15 s; a described voice is kept steady by cloning the first passage.
- **MOSS-SoundEffect.** `prism/sfx.py` starts `engines/moss_sfx_server.py` with `../moss-tts/moss_soundeffect_v2/.venv` (port 7863) when a sound is asked for and adds it to the catalog as one more Sound model, so jobs, progress and the Gallery work as for ComfyUI. As shipped it keeps its DiT in float32 and runs out of memory on 16 GB; the server casts the DiT weights to bf16 and turns on the pipeline's own CPU offloading (peak about 10.6 GB).
- **Liquid glass.** `web/js/glass.js` models each panel as a slab of glass with a squircle bezel,
  computes the refraction through the bezel (Snell's law, n = 1.5) and bakes it into a displacement
  map. An SVG filter applies that map to whatever is behind the panel through `backdrop-filter`.
  Chromium-based browsers get real refraction; others get frosted blur. The rim light, pointer
  sheen, liquid segmented controls and spring animations are plain CSS.

## Tests

```bash
.venv/bin/python -m pytest tests -q
```

The suite covers the downloader (multi-connection, single stream, resume) against a local server,
the template converter over every official template, file-edit tools, path containment and chat
history reconstruction.
