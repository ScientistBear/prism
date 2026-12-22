# Other people's code that Prism runs

## freefall/

The engine of [Freefall](https://github.com/walidboulanouar/freefall) 0.3.0 (`src/freefall` at commit
`67d375713405aab12cea4bc5eadab121d822af71`), MIT licensed: see [freefall/LICENSE](freefall/LICENSE). It plans each step with the
model, reads the model's command lines as they're written, checks each one for safety and handles
instant commands. Prism is its client (`prism/computer/pilot.py`): it sends the screen, moves the
mouse, types, and shows the confirmations.

Prism's changes, marked `Prism:` in the code:

- `brain/prompt.py`: the planner is told about `open "Name"` on Linux and Windows too (Freefall's own
  clients only run it on macOS).
- `commands.py`, `brain/loop.py`, `brain/prompt.py`: a click can name its target first
  (`click "Send button" 640 300`). Local models aim much better that way, and the safety check judges the
  name, as Freefall does with accessibility names where it has them. A target called a field takes the
  keyboard, so typing words there doesn't ask (line breaks still do). The planner is also told to write
  known clicks together (up to 20 commands a turn, not 6) and not to repeat finished work,
  and is shown its last 24 commands, not 12.
- `server/dispatch.py`, `server/session.py`: Prism's pictures show the mouse pointer. The check that a target
  hasn't changed since the model saw it leaves out the pixels under the pointer and, right there, a control
  lighting up. Otherwise clicking the same key twice was refused.
- `safety/gate.py`: with the offline checker, a click whose target has a name, an `open` and a plain line
  of typing are judged by themselves. Otherwise every step of any task that mentions sending asked first.
  Return, unnamed clicks and everything else still go by the whole task.
- `brain/prompt.py`, `server/session.py`: with 0-1000 coordinates the screenshot's size in pixels and the pointer's
  position in pixels are left out, and the 0-1000 rule is repeated: local models mixed the two.
- `server/session.py`, `brain/loop.py`: `input.text.add` adds a request to the task that's running, without stopping it;
  a task that finishes with one waiting goes on with it.
- `commands.py`, `brain/prompt.py`: 40 strokes a turn, not 6, and advice on drawing in one go (shape tools, colours, no
  planning first). The planner may write `done` in the same turn when it needs nothing from the next screenshot.
- `server/dispatch.py`: during a drawing (two strokes or more in a reply) its own strokes and the tools that light up don't
  count as the target having changed; something covering the spot still does.
- `commands.py`: a click whose name has no quotes (`click inside the door 500 750`) is accepted, and a sentence starting
  with "Wait," is prose, not a bad command that drops the lines after it.

To update it, copy `src/freefall` and `LICENSE` from a newer release and make those changes again.
