"""Prism's voice while it uses the computer: it says what it's doing, asks its questions out loud and says
when it's done (the Computer page's "Voice" setting).

"system" speaks with the computer's own voices, so there's nothing to download: on Windows the built-in
voices (System.Speech, in one PowerShell that stays open), on Linux speech-dispatcher (spd-say) or
espeak-ng, run on the host so the sound comes out of your speakers. Each new line cuts the last one
short, so it never falls behind what it's doing, and it goes quiet when you start talking.
"""

from __future__ import annotations

import base64
import logging
import re
import subprocess
import threading
import time

from .. import config, procs, system

log = logging.getLogger("prism.computer")

_lock = threading.Lock()
_ps: subprocess.Popen | None = None      # Windows: the PowerShell that speaks
_espeak: subprocess.Popen | None = None  # Linux without speech-dispatcher: the line being spoken
_linux_tool: str | None = None
_last = ("", 0.0)
spoken_at: list[tuple[float, str]] = []
spoken: list[str] = []  # what it said (the tests read this)

WORDS = {"×": " times ", "÷": " divided by ", "−": " minus ", "=": " equals ", "→": " to ", "&": " and ", "%": " percent",
         "+": " plus ", "…": ".", "“": "", "”": "", "\"": ""}
PS_SCRIPT = r"""Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.Rate = 1
while ($true) {
  $l = [Console]::In.ReadLine()
  if ($l -eq $null) { break }
  $s.SpeakAsyncCancelAll()
  $t = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($l.Trim()))
  if ($t.Trim()) { [void]$s.SpeakAsync($t) }
}"""


def enabled() -> bool:
    return (config.get("computer_voice") or "off") != "off"


def tidy(text: str, limit: int = 220) -> str:
    """Something worth saying out loud: plain words, the first sentence or two."""
    t = re.sub(r"`+|\*\*|__|#+ |\[(.*?)\]\(.*?\)", r"\1", str(text or ""))
    t = re.sub(r"https?://(\S+?)(/\S*)?(?=\s|$)", r"\1", t)
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    for k, v in WORDS.items():
        t = t.replace(k, v)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = [m.end() for m in re.finditer(r"[.!?](\s|$)", t[:limit])]
        t = t[:cut[-1]] if cut else t[:limit].rsplit(" ", 1)[0] + "."
    return t.strip()


def say(text: str, force: bool = False):
    global _last
    if not (force or enabled()):
        return
    t = tidy(text)
    if not t or not re.search(r"[A-Za-z0-9]", t):
        return
    if t == _last[0] and time.time() - _last[1] < 6:
        return
    _last = (t, time.time())
    spoken.append(t)
    spoken_at.append((time.time(), t))
    del spoken_at[:-6]
    del spoken[:-50]
    threading.Thread(target=_speak, args=(t,), daemon=True).start()  # starting a program shouldn't hold up the loop


def own_words(text: str) -> bool:
    """Whether this is (part of) something it just said itself, picked up by an open microphone. Two words
    or fewer count as yours: "yes" is an answer, whatever the question was."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    if len(words) < 3:
        return False
    for at, said in spoken_at:
        theirs = set(re.findall(r"[a-z0-9']+", said.lower()))
        if time.time() - at < 5 + len(said) / 12 and sum(w in theirs for w in words) >= 0.8 * len(words):
            return True
    return False


def quiet():
    global _last
    _last = ("", 0.0)
    if _ps or _espeak or _linux_tool == "spd-say":
        threading.Thread(target=_speak, args=("",), daemon=True).start()


def on_event(ev: dict):
    """The pilot's events, as speech."""
    if not enabled():
        return
    t = ev.get("type")
    if t == "step" and ev.get("phase") == "acting" and ev.get("say"):
        say(ev["say"])
    elif t == "ask":
        q = str(ev.get("text") or "")
        say(f"Okay to {q[0].lower() + q[1:]}?" if ev.get("kind") == "confirm" and q else q)
    elif t == "end" and not ev.get("instant"):  # you saw it happen
        o, summary = ev.get("outcome"), str(ev.get("summary") or "")
        say({"done": f"Done. {summary}", "stopped": "Stopped.", "limit": "I stopped at the step limit."}.get(
            o, f"I couldn't finish. {summary}"))


# ---------------------------------------------------------------- the voices

def _speak(text: str):
    with _lock:
        try:
            _windows(text) if system.WINDOWS else _linux(text)
        except Exception as e:  # noqa: BLE001
            log.info("speaking: %s", e)


def _windows(text: str):
    global _ps
    if _ps is None or _ps.poll() is not None:
        if not text:
            return
        _ps = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_SCRIPT], stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _ps.stdin.write(base64.b64encode(text.encode("utf-8")).decode() + "\n")  # any language, one line
    _ps.stdin.flush()


def _which_linux() -> str:
    global _linux_tool
    if _linux_tool is None:
        try:
            r = subprocess.run(procs.host_cmd(["sh", "-c", "command -v spd-say || command -v espeak-ng || command -v espeak"]),
                               capture_output=True, text=True, timeout=10)
            path = (r.stdout.strip().splitlines() or [""])[0]
            _linux_tool = "spd-say" if path.endswith("spd-say") else ("espeak-ng" if "espeak" in path else "")
            if path.endswith("/espeak"):
                _linux_tool = "espeak"
        except (OSError, subprocess.TimeoutExpired):
            _linux_tool = ""
        log.info("computer voice: %s", _linux_tool or "none found (install speech-dispatcher or espeak-ng)")
    return _linux_tool


def _linux(text: str):
    global _espeak
    tool = _which_linux()
    if tool == "spd-say":
        subprocess.run(procs.host_cmd(["spd-say", "-C"]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        if text:  # it hands the line to speech-dispatcher and returns
            subprocess.run(procs.host_cmd(["spd-say", "-r", "12", "--", text]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10)
    elif tool:
        if _espeak and _espeak.poll() is None:
            _espeak.terminate()
        if text:
            _espeak = subprocess.Popen(procs.host_cmd([tool, "-s", "175", text]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
