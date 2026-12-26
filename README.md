# Prism

A local AI workstation: chat, code, images and video, all running on your own GPU, in one window
made of liquid glass.

| Tab | What it does |
|---|---|
| **Chat** | Talk to any Ollama model. It can search the web and read pages, run Python (charts show inline), do exact maths, remember facts about you, and drive every installed image, video and speech model. When you ask for a picture or a clip, it writes a detailed prompt and generates it; then it can edit or animate the result. Every reply has **Read aloud**. **Temporary** (on the new-chat screen) starts a chat that isn't listed, uses no memories and is deleted when you leave it. The sidebar's **Chat / Code** switch flips to Code. |
| **Code** (in Chat) | Point it at a project folder. The agent lists, reads, searches and edits files (showing a diff), runs commands, runs the project's tests (`run_tests` finds npm, cargo, go, pytest or make), opens pages in a headless browser to check them (`check_page`: errors, console, failed requests, clicks and typing, and a screenshot a vision model can look at), and looks up docs on the web. A file tree and an editor sit beside the chat and refresh as it works. Shell commands can ask for your approval first. **`/goal <what done looks like>`** keeps it working until it can show the goal is met, then it reports what it did and how it checked (`/goal` shows the goal, `/goal clear` drops it). |
| **Image** | Create, Edit and Enhance (upscaling 2× or 4× with **Kandinsky ImageSR 2.0**, which rebuilds fine detail; background removal with **BiRefNet v2**): model (**MOSS Image** by default), aspect-ratio presets and the main settings, with the rest under **Advanced**, and a live preview that sharpens as the image forms. Models that take several pictures (first and last frame, front and back) get one labelled slot each. |
| **Video** | **Create** from text or a picture, with sound on models that make it. **Edit** changes a video you give it from a description (it offers to download a video-edit model if none is installed). **Endless** keeps going for as long as you like: each clip starts from the last frame of the one before, your story lines (or the chat model, when they run out) say what happens next, and it all joins into one growing video you can watch while it's made; Stop keeps what's done. **Enhance** upscales. |
| **3D** | A picture of one object (or several views of it) becomes a textured 3D model (**TRELLIS.2**, or **Hunyuan3D 2.0** and its **Turbo**, which take about a minute and half a minute on an RTX 4080). Hi3D 1.0 sharpens a model's shape. Refine a model, preview it, and export it as GLB, OBJ, STL or PLY. |
| **Speech** | Text to speech with **Breeze TTS 2** (English and Chinese, vocal events like (laugh)), **Qwen3-TTS** (10 languages, nine built-in voices, about twice real time) or **ZONOS3-Mini** (43 languages, 30 built-in voices, moods). Built-in described voices, "Describe a new voice…", a delivery direction, and cloned voices from a 5–20 s clip or any clip in the Gallery ("Use as voice"). |
| **Sound** | Sound effects, one-shots, instrument parts and music from a description with **Stable Audio 3.0 Small SFX** (effects) and **Stable Audio 3.0 Medium** (music), through the same ComfyUI workflow, plus **MOSS-SoundEffect v2** (OpenMOSS, Apache-2.0, 48 kHz, up to 30 s, about 20 s a take) running outside ComfyUI from `../moss-tts`; the tab picks MOSS-SoundEffect for effects and one-shots and Medium for instruments and music, until you choose a model yourself: kind of sound, length up to 300 s, and an optional step where a small Qwen model polishes a short idea into a detailed prompt. Whole songs come from song models, under **Music** once one is installed: describe the sound, add lyrics if you want singing (none makes an instrumental), and set the longest it may be. **ACE Music V1 Flash** makes a minute of music in about half a minute on an RTX 4080 (up to 10 minutes; needs ComfyUI 0.49; the upscaler needs 0.50). Chat can make sounds too (`generate_sound`). |
| **Computer** | A local vision model uses your computer with the mouse and keyboard while you watch: it clicks, types, scrolls, drags, opens apps and switches windows. While your screen is shared, **Prism's bar** sits at the top of it: an orb with a pill saying what it's doing and a stop button. Click the orb or press **Ctrl+Space** to give it a task right there (or tell it something mid-task); a glow follows its pointer and its clicks ripple. **Talk to it**: with speech recognition set up (the mic in the Computer page sets it up once: Whisper base.en, about 215 MB, on the processor), Ctrl+Space (or the mic button) keeps listening: say one thing after another, also while it works. "Open Paint", "make a house", "add a sun": what you add joins what it's doing without stopping it; "no, make it blue" stops and changes it. It turns off when you press again, say "stop listening" or after a minute and a half of nothing (or have it take one request at a time). Optionally it **speaks**: what it's doing, its questions and when it's done, in your computer's own voice (nothing to download). It can also **show instead of do**: labels, arrows, circles, boxes and numbered steps, drawn on your screen for a few seconds. **Move your mouse to take over** (it pauses; Resume carries on), or press Stop, **Meta+Shift+Esc** (Esc twice on Windows). Before anything that sends, buys, pays or deletes it asks you first, and also before Enter or text with line breaks, which can send (or before every step, or hardly ever). Settings: action speed (Deliberate, Balanced, Fast), model speed (Fastest picks your smallest model that can see), voice, what Ctrl+Space does, custom instructions it always follows, the model, picture detail and the bar itself. It does several things in one step when it can tell what will happen (a whole sum on a calculator, a form), each the moment the model has written it. It reads the screen while you talk, so it starts about a second after you finish. "Paint" opens the paint program you have, or Prism's own small one (`web/paint.html`) if there's none. **Simple things don't need the model at all**: "scroll down", "open Firefox", "next tab", "undo", "press ctrl+s", "type hello" happen at once. While it works, saying or typing "stop", "wait" or "yes"/"no" does what you'd expect. Typing a command that could wreck the computer (like `rm -rf /`) is refused, whatever the settings. The planning and safety checks are [Freefall](https://github.com/walidboulanouar/freefall)'s, run on this computer with your own model. **Practice screen** is a pretend desktop with Notes, Files, a Calculator, Mail and Paint, so you can see how a model copes without touching anything real. |
| **Gallery** | Everything you've made, searchable by prompt, laid out left to right, newest first. Videos and 3D models stay still until you point at them. Open an item to save it, copy its prompt, animate, edit or remix it, ask the chat about it, or set it as your wallpaper. |
| **Models** | One-click downloads. **Language**: the Ollama library (pick a size chip), any GGUF on Hugging Face (pick a quantisation, with a hint for whether it fits your GPU and RAM; gated repos show what to do on Hugging Face first, and qualities split into several files are marked, since Ollama can't download those) or pull by name. **Image & Video**: about 200 open models from ComfyUI's official workflows (MOSS Image, Qwen-Image, Z-Image, FLUX.2, Krea, LTX-2, MiniMax H3, Hunyuan…), each downloaded with the exact files it needs. Also a list of model files on disk and a downloads queue with speed and ETA. |
| **Settings** | What the computer is doing (GPU and RAM meters, what's running with Stop buttons, what's holding video memory, Free all video memory), engines (start and stop Ollama and ComfyUI), appearance, default models and voice, context window, temperature, thinking, tool approvals, SearXNG, KV-cache precision, remote access, the cloud GPU, updates, Claude Code and memory. **Scan my computer** suggests models for your hardware (it also runs the first time you open Prism). The VRAM ring in the rail opens it. |

## Install

Prism runs on Linux and Windows with an NVIDIA graphics card (it's developed on an RTX 4080 with
16 GB). A computer without a strong card can [borrow one](#lend-or-borrow-a-gpu) from your other
computers. On Linux you need `git`, Python 3.11 and [uv](https://docs.astral.sh/uv/), plus the two
engines below. For Windows, see [Windows](#windows).

```bash
git clone https://github.com/ScientistBear/prism.git Prism
cd Prism
uv venv .venv -p 3.11 && uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python run.py --open
```

Clone it with git, as above, so it can update itself (see [Updates](#updates)).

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
- Optional: Chromium (or Playwright's `chromium-headless-shell`) for the Code agent's `check_page`,
  and `ffmpeg` for endless video.

Options: `--port` / `PRISM_PORT` (default 8420), `--host` / `PRISM_HOST`, and `PRISM_DATA` for
where chats, the gallery and settings live (default `./data`).

### Windows

Install [Git for Windows](https://git-scm.com/download/win), then in PowerShell or a command prompt:

```bat
git clone https://github.com/ScientistBear/prism.git Prism
cd Prism
Install-Prism.bat
```

`Install-Prism.bat` installs uv (which brings its own Python 3.11), Prism's packages in `.venv`, and
a **Prism** shortcut on the desktop and in the Start menu. It offers to install **Ollama** with
winget. Say no if this computer will borrow another computer's GPU. For pictures, video and 3D on this
computer, unpack the [ComfyUI Windows portable build](https://github.com/comfyanonymous/ComfyUI/releases)
next to the Prism folder (`ComfyUI_windows_portable\ComfyUI` is found by itself) or set its folder
in Settings → Engines.

The shortcut (or `Prism.bat`) starts Prism in the background without a window and opens it in your
browser; its log is `data\logs\prism.log`. Quit it from Settings → Engines → Quit Prism. The Code
agent's shell is Git for Windows' bash when it's installed, PowerShell otherwise. ZONOS3-Mini,
Hi3D and Hunyuan3D 2.0 need Linux; the other speech, sound and 3D models run on Windows when their folders are set up.
GitHub Actions runs the tests on Windows and installs and starts Prism there on every push.

## Updates

Prism checks GitHub a few times a day and, when there's a new version, updates itself while nothing
is running: it fast-forwards to the new version, installs new Python packages if
`requirements.txt` changed (and goes back to the old version if that fails), and restarts in place.
Ollama and ComfyUI keep running, and an open page offers to reload. **Settings → Updates** shows the
version and what's new, with **Check now** and **Update and restart**; you can turn automatic
updates off there. Your chats, gallery and settings live in `data/`, which updates never touch, and
a copy with changes of its own is never overwritten.

## Use it from Claude Code or Codex (MCP)

`mcp/prism_mcp.py` is an MCP server that gives coding agents Prism's models: make and edit
pictures, video (with sound), endless video and video edits, 3D models with export, speech and
sound, local agents (Prism chats with their own model and workspace, optionally with a `/goal`),
and the computer: `use_computer` hands a task to the Computer tab's local model (you watch and
approve risky steps in Prism, as usual) and returns what it did with a picture of the end result;
`see_screen` returns a picture of the screen.
Prism has to be running. Results are saved in the gallery, and `save_to` also copies them into your
project. Set `PRISM_URL` if Prism isn't at http://127.0.0.1:8420.

- **Claude Code:** run the command shown in **Settings → Use Prism from Claude Code and Codex**:

  ```bash
  claude mcp add --scope user prism -- /path/to/Prism/.venv/bin/python /path/to/Prism/mcp/prism_mcp.py
  ```

- **Codex** (the CLI or the ChatGPT app): click **Add to Codex** in the same panel. It adds this to
  `~/.codex/config.toml` (or `$CODEX_HOME`), keeps the rest of the file as it was, and saves a copy
  of the old file as `config.toml.before-prism`:

  ```toml
  [mcp_servers.prism]
  command = "/path/to/Prism/.venv/bin/python"
  args = ["/path/to/Prism/mcp/prism_mcp.py"]
  startup_timeout_sec = 30
  tool_timeout_sec = 3600   # Codex stops waiting after 60 s by default; video and 3D jobs take minutes
  ```

  Codex runs the read-only tools (status, gallery, voices, checking a job) without asking. It asks
  before the ones that make things, and you can let it always allow them.

## Cloud GPU (RunPod)

When your card isn't enough (a model needs more memory, or you want video faster), Prism can rent
one on [RunPod](https://www.runpod.io) by the hour, with your own account and credit. In
**Settings → Cloud GPU**, paste an API key (RunPod → Settings → API Keys), pick a GPU (prices and
availability are live) and a disk size, and **Rent and start**. Then choose what runs there:
pictures, video and 3D (every ComfyUI model, its files downloaded to the pod the first time it's
used), chat models, or both.

- The pod runs ComfyUI and Ollama behind a small gate (`cloud/gate.py`, set up by `cloud/boot.sh`)
  that only answers requests carrying a long random token, over RunPod's HTTPS proxy.
- It starts by itself when a job needs it, and stops after a set time with nothing to do (20
  minutes by default) and at a hard limit (6 hours). Prism never rents a new pod by itself.
- Its disk is kept while it's stopped, so models don't download again, and RunPod bills that disk
  while it's stopped. **Delete** removes the pod and its disk.
- The key is stored in `data/settings.json` on your computer and only sent to RunPod.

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


## Lend or borrow a GPU

A weaker computer of yours (a laptop, an old PC) can use your strong computer's graphics card over
Tailscale. The weaker one keeps its own chats, gallery, projects and settings; the strong one runs
its chat models and its picture, video, 3D, speech and sound jobs.

On the computer with the GPU:

1. Turn on **Settings → Remote access** (above).
2. Turn on **Settings → Lend this GPU** and press **Copy code**.

On the weaker computer (install Prism there too; it needs no engines):

3. In **Settings → Borrow a GPU**, paste the code and press **Connect**.

Its chat model list is now the strong computer's, and so is the Models page. A job is sent there with
the pictures or clips it works on, runs in that computer's queue, and its results are copied back
into this gallery and removed there. Chat models and media can be borrowed separately, and
**Stop borrowing** switches back to this computer's own engines. **Lend this GPU** lists who has
been using it.

Only devices signed in to your own Tailscale account can connect (the same check as remote access),
and the connection code's key must match. A borrower reaches only models, jobs, uploads, results and
speech: never your chats, files, settings, the shell tools, updates or Quit. **New code** shuts out
everyone using the old one. Model downloads started from the weaker computer go onto the strong one.

## How it works

```
browser (Preact + htm, no build step)
   │  REST + server-sent events
   ▼
prism/server.py ── agent.py ── tools/ (web, media, code, misc)
   │  ├ remote.py (Tailscale serve, request guard)
   │  └ share.py / borrow.py (lend this GPU, or borrow another computer's)
   │                 │
   │                 └── ollama.py → Ollama  /api/chat (streaming, tools, thinking, num_ctx)
   ├── catalog.py + workflow.py → ComfyUI templates → API prompts
   ├── generate.py → comfy.py → ComfyUI  /prompt, websocket progress + previews
   └── downloads.py (Ollama pulls, 8-connection resumable HF downloads)
```

`system.py` holds what differs between Linux and Windows: starting and stopping process trees,
the Code agent's shell, venv paths, memory and CPU readouts, and restarting after an update.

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
- **Computer.** `prism/computer/` has one screen per kind behind the same small interface (a
  picture of the screen, pointer moves, buttons, scrolling, keys, text, windows, opening apps):
  - *Linux (Wayland, KDE)*: `engines/screen_portal.py` runs on the host with its system Python.
    It asks the desktop's RemoteDesktop and ScreenCast portals for the screen (a PipeWire stream,
    read with GStreamer) and for pointer and keyboard input. The first time, the desktop asks you
    to allow it; the answer is kept, so it doesn't ask again. A small KWin script reports where
    the pointer is (that's how a move of yours is noticed), lists windows, focuses them, and
    registers Meta+Shift+Esc.
  - *Windows*: screenshots with PIL, input with `SendInput` (text as Unicode key events), windows
    from `EnumWindows`; a watcher thread notices your mouse and Esc pressed twice.
  - *Practice*: `practice.html` in a headless Chromium, driven over the DevTools protocol.

  The bar on the screen is `web/overlay.html`, following the same event stream as the Computer
  page. On Linux, `engines/screen_overlay.py` (host Python, GTK 3 + WebKitGTK + gtk-layer-shell)
  shows it in a see-through layer above every window; the page tells it which parts take clicks
  and the rest let clicks through, and it registers Ctrl+Space with KWin. On Windows,
  `prism/computer/overlay_win.py` draws the same thing with tkinter in two always-on-top windows,
  one click-through (`WS_EX_TRANSPARENT`) for the drawings. On the practice screen the page sits in
  an iframe. The model's drawings are part of its screenshots; they are kept per screen (`GET /api/computer/marks`, `POST /api/computer/marks/clear`).

  The planning is [Freefall](https://github.com/walidboulanouar/freefall)'s (MIT), whose engine is in
  `vendor/freefall` with a few changes listed in [vendor/README.md](vendor/README.md). `engine.py` starts
  it on this computer only, with a one-time token and none of your keys, and passes its model requests to
  Ollama, so it uses the model, context size and (borrowed) GPU you picked in Prism.

  Speed: a model that's partly outside the graphics card spends most of a step reading the picture, so the
  Computer tab loads it with a bigger batch (`num_batch` 1312; every other request for that model asks for the same,
  or Ollama would reload it), and while you talk, type or have just finished a task it reads the instructions and the
  screen ahead (`Pilot.attend`): only your words are left when you ask.

  Video: Qwen models watch the screen (`prism/computer/video.py`; Settings → How it sees). Ollama takes no video files,
  so Prism plays the screen to the model the way Qwen was taught video: a message for each frame, with its time and what
  the model itself had just done. Frames go after the ones it has seen, so only the newest is ever read: small ones
  (about 0.7 s) while things move, a full one (1.3 s) once the screen is still. Every frame is stretched to a square:
  models measured both ways by the longer side, which put every click on a very wide screen in the wrong place. It watches while you talk, during a `wait`, and
  while it's paused or asking you something; during its own actions it sees the result of each reply, not every moment
  in between. The video starts over when it would fill the context or when a chat used the model in between.
  Other models, and "Pictures", get one screenshot a step: for a task's first step as a message of its own, later
  together with the words, which they follow better.

  Requests that come mid-task go into the
  running task (`input.text.add` in Freefall) and are picked up at its next look at the screen.

  Speech: `prism/voice.py` adds faster-whisper and its model the first time you turn it on
  (`POST /api/voice/install`) and turns recordings into text on the processor
  (`POST /api/voice/transcribe`, about 0.3 s for a sentence), so the graphics card stays with the model
  using the computer. The bars record the microphone themselves (GStreamer on Linux, `waveIn` on
  Windows; the page uses the browser's) and send when you've been quiet for a second.
  `prism/computer/speak.py` is its voice: speech-dispatcher or espeak-ng on Linux, System.Speech on
  Windows; each line cuts the last one short and it goes quiet when you talk.

  `pilot.py` is Freefall's client. While a task runs it keeps sending the screen (1280 px wide, or 1600
  for Sharp). Freefall's planner answers with one command per line (`click "Save button" 640 300`,
  `type "..."`, `press ctrl+s`, `open "Notes"`, `drag`, `scroll`, `box`, `arrow`, `answer`, `done`…), and each
  is checked and run as soon as its line is complete. Simple requests ("scroll down", "open Firefox") run
  without the model. Coordinates are 0–1000 across and down, which vision models place more accurately
  than pixels. Freefall checks every action: risky ones (sending, buying, deleting, Return where it may
  send, text with line breaks) wait for your yes, and commands that wreck a computer are refused whatever
  you set. If a target changed since the model saw it, the click isn't made. Moving the mouse pauses it;
  Resume carries on from what the screen shows. The pointer glides to its target (the speed is a
  setting). The live view is an MJPEG stream drawn on a canvas (with the bar in it, so the page draws no
  rings of its own). With Smart VRAM swapping, a task frees ComfyUI's memory first, so the model runs
  fully on the GPU (a short email takes about 10 s with a 35B-A3B model at IQ3 on 16 GB).
- **Liquid glass.** `web/js/glass.js` models each panel as a slab of glass with a squircle bezel,
  computes the refraction through the bezel (Snell's law, n = 1.5) and bakes it into a displacement
  map. An SVG filter applies that map to whatever is behind the panel through `backdrop-filter`.
  Chromium-based browsers get real refraction; others get frosted blur. The rim light, pointer
  sheen, liquid segmented controls and spring animations are plain CSS.
- **Slower computers.** Settings → Appearance → Effects is kept per device (`web/js/effects.js`).
  Light drops the see-through blur and refraction. Auto, the default, starts light on a device
  with no graphics acceleration or very few cores, and otherwise goes light by itself if scrolling
  runs under about 25 frames a second. Gallery tiles show a still of each 3D model (taken by the
  browser the first time, kept in `data/cache/posters`) and run the live 3D view only while
  pointed at. On Windows, engine checks look in the system's table of listening ports first,
  because a connection to a closed port there is retried for about 2 seconds.

## Tests

```bash
.venv/bin/python -m pytest tests -q
```

The suite covers the downloader (multi-connection, single stream, resume) against a local server,
the template converter over every official template, file-edit tools, path containment, chat
history reconstruction, the test and browser tools, the RunPod client (against a fake RunPod),
self-updating (against a throwaway git remote), what a borrowing computer can and can't reach,
and the Computer tab with Freefall's engine running for real: where it clicks, asking before risky steps, taking over,
stopping, and real clicks and typing on the practice screen (on Windows, also on a real window).
`tests/smoke.py <address>` tries a running Prism's main pages and Quit; GitHub Actions runs
all of it on Linux and Windows.
