"""Things you can ask for that don't need a model: "scroll down", "open Firefox", "next tab", "undo", "stop".

They run at once, through the same checks as anything the model does. Only a whole request that is exactly
one of these counts: "open the settings and turn on dark mode" or "type a reply to Anna" goes to the model
as before, and so does "open Foo" when there's no app called Foo.

The idea, and the shape of this small grammar, come from Freefall (https://github.com/walidboulanouar/freefall,
MIT, Copyright (c) 2026 Freefall contributors), whose instant commands do the same on a Mac.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import parse_keys

REPEAT_S = 15.0  # "again" and "a little more" follow a scroll this recent
PAGE = 8         # mouse-wheel notches in about a page

STOP = {"stop", "stop it", "stop that", "stop now", "stop please", "please stop", "cancel", "cancel that", "abort", "halt",
        "never mind", "nevermind", "enough", "quit it"}
PAUSE = {"pause", "wait", "hold on", "hang on", "one moment", "just a moment"}
RESUME = {"resume", "continue", "carry on", "go on", "keep going"}
YES = {"yes", "yeah", "yep", "yes please", "yes do it", "do it", "go ahead", "ok", "okay", "sure", "confirm"}
NO = {"no", "nope", "no thanks", "no don't", "don't", "don't do it", "do not", "cancel", "stop"}

# words that make a request a task to think about rather than one thing to do
_TASKY = re.compile(r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?\n]", re.I)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_POLITE = re.compile(r"^(?:(?:please|hey prism|ok prism|okay prism|prism|can you|could you|now)[,\s]+)+", re.I)
_APP = re.compile(r"^[\w .'&+-]{1,60}$")
_SITE = re.compile(r"^(?:https?://\S+|(?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|gov|edu|co|uk|de|fr|ca|au|tv|me|app|ai|gg|info)(?:/\S*)?)$", re.I)
_SCROLL = re.compile(r"^(?:scroll|go) (up|down|left|right)(?: (?:by )?(?:(\d{1,2})(?: (?:times|notches|lines))?|(a (?:little )?bit|a little|a lot|more)|"
                     r"(half a|a|one|two|three|four|five) (?:page|screen)s?))?$", re.I)
_WORDS = {"half a": .5, "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_CLICK = re.compile(r"^(?:(double|right)[ -]?)?click(?: (?:here|there|it|this|that))?$", re.I)

_KEYS = {  # phrases -> (keys, what it says it's doing)
    r"(?:go to |switch to )?(?:the )?next tab": ("ctrl+tab", "Next tab"),
    r"(?:go to |switch to )?(?:the )?(?:previous|last) tab": ("ctrl+shift+tab", "Previous tab"),
    r"zoom in": ("ctrl+plus", "Zooming in"),
    r"zoom out": ("ctrl+minus", "Zooming out"),
    r"undo(?: (?:that|it|this))?": ("ctrl+z", "Undoing"),
    r"select (?:all|everything)": ("ctrl+a", "Selecting everything"),
}
# these keys mean something else outside a browser, so elsewhere the model handles them
_BROWSER_KEYS = {
    r"(?:open )?(?:a )?new tab": ("ctrl+t", "New tab"),
    r"go back(?: a page)?|back": ("alt+left", "Going back"),
    r"go forward": ("alt+right", "Going forward"),
    r"(?:reload|refresh)(?: (?:the|this) page)?": ("ctrl+r", "Reloading"),
    r"find on (?:the|this) page": ("ctrl+f", "Opening find"),
}
_BROWSER = re.compile(r"\b(firefox|chrome|chromium|brave|edge|opera|vivaldi|librewolf|zen browser|waterfox|falkon|epiphany|safari)\b", re.I)


@dataclass
class Instant:
    name: str                                  # one of the pilot's actions
    args: dict = field(default_factory=dict)
    say: str = ""
    browser: bool = False                      # only when a web browser is in front
    at_pointer: bool = False                   # happens where your pointer is
    uses_front: bool = True                    # goes to the window in front


def plain(text: str) -> str:
    """Lower case, without the politeness and the full stop dictation adds."""
    t = " ".join(str(text or "").replace("’", "'").split())
    t = _POLITE.sub("", t)
    t = re.sub(r"[,\s]+please[.!]*$", "", t, flags=re.I)
    return t.rstrip(" .!").strip().lower().replace(",", "")


def is_browser(title: str) -> bool:
    return bool(_BROWSER.search(title or ""))


def _quoted(s: str) -> str | None:
    s = s.strip()
    return s[1:-1] if len(s) >= 2 and (s[0], s[-1]) in (('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’")) else None


def match(text: str, last_scroll: tuple[float, str, int] | None = None, now: float = 0.0) -> Instant | None:
    """The one thing `text` asks for, or None when it needs the model. last_scroll is (time, direction, notches)."""
    raw = _POLITE.sub("", " ".join(str(text or "").split()))
    raw = re.sub(r"[,\s]+please[.!]*$", "", raw, flags=re.I)
    low = plain(text)
    if not low or len(raw) > 400:
        return None

    for table, browser in ((_KEYS, False), (_BROWSER_KEYS, True)):
        for pattern, (keys, say) in table.items():
            if re.fullmatch(pattern, low):
                return Instant("press_keys", {"keys": keys}, say, browser=browser)

    m = _SCROLL.match(low)
    if m and (low.startswith("scroll") or m.group(2, 3, 4) != (None, None, None)):
        n = 5
        if m.group(2):
            n = int(m.group(2))
        elif m.group(3):
            n = 15 if "lot" in m.group(3) else 5 if m.group(3) == "more" else 2
        elif m.group(4):
            n = round(_WORDS[m.group(4)] * PAGE)
        return Instant("scroll", {"direction": m.group(1), "amount": max(1, min(n, 30))}, f"Scrolling {m.group(1)}", at_pointer=True)
    if low in ("page down", "page up"):
        return Instant("scroll", {"direction": low[5:], "amount": PAGE}, f"Scrolling {low[5:]}", at_pointer=True)
    if low in ("again", "more", "once more", "a little more", "a bit more", "keep scrolling") and last_scroll and now - last_scroll[0] < REPEAT_S:
        n = max(1, last_scroll[2] // 2) if low.startswith("a ") else last_scroll[2]
        return Instant("scroll", {"direction": last_scroll[1], "amount": n}, f"Scrolling {last_scroll[1]}", at_pointer=True)

    m = _CLICK.match(low)
    if m:
        args = {"target": "where you're pointing", **({"clicks": 2} if m.group(1) == "double" else {"button": "right"} if m.group(1) else {})}
        return Instant("click", args, "Clicking", at_pointer=True)

    if low in ("clear the screen", "clear your notes", "clear the notes", "clear the marks", "clear the drawings"):
        return Instant("clear_marks", {}, "Clearing my notes", uses_front=False)

    verb, _, rest = raw.partition(" ")
    verb, rest = verb.lower(), rest.strip()
    if verb == "press" and rest:
        chord = re.sub(r"^the | keys?$", "", rest.rstrip(" .!"), flags=re.I).strip().lower()
        words = chord.replace("+", " ").split()
        try:
            keys = parse_keys("+".join(words)) if 0 < len(words) <= 4 else []
        except ValueError:
            return None
        return Instant("press_keys", {"keys": "+".join(keys)}, f"Pressing {'+'.join(keys)}") if keys else None
    if verb == "type" and rest:
        body = _quoted(rest)
        if body is None:  # without quotes only words that can't be a description of what to write
            body = rest.rstrip(".") if not (_ARTICLE.match(rest) or _TASKY.search(rest)) else None
        return Instant("type_text", {"text": body}, "Typing") if body else None
    if verb in ("open", "launch", "start") and rest:
        site = rest.rstrip(".")
        if _SITE.match(site):
            return Instant("open_app", {"name": site if "://" in site else "https://" + site}, f"Opening {site}", uses_front=False)
        name = re.sub(r"^(the|my) | (app|application)$", "", rest.rstrip(" .!"), flags=re.I).strip()
        if (not name or not _APP.match(name) or len(name.split()) > 4 or _ARTICLE.match(name) or _TASKY.search(name)
                or name.lower() in ("tab", "window", "it", "up", "file", "link", "menu")):
            return None
        return Instant("open_app", {"name": name}, f"Opening {name}", uses_front=False)
    m = re.match(r"^(?:switch|go) to (?:the )?(.{2,60})$", low)
    if m and low.startswith("switch") and not _TASKY.search(m.group(1)):
        return Instant("switch_window", {"title": re.sub(r" (window|app)$", "", m.group(1))}, f"Switching to {m.group(1)}", uses_front=False)
    return None
