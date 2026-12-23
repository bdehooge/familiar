# Familiar

A desktop companion for **Claude Code and Codex CLI**. It sits on your desktop, shows what your agent is doing in your persona's voice, and keeps an eye on your plan limits and your machine.

![Orion, the bundled persona, going through all 9 moods and a Claude Code prompt](docs/demo.gif)

- **Live agent state** through Claude Code and Codex hooks: thinking, reading, running commands, editing, waiting on you (permission prompts, questions and plan approval), done. Each activity gets its own mood animation and phrase ("Following the scent…", "Burrowing…").
- **Status footer:** CPU / GPU / RAM load, temperature and power in one table, then your Claude 5-hour and weekly usage (and Codex, if you use it) as plain percentages with reset times, and tokens used today.
- **Persona packs:** your character, 9 moods × 10 frames, plus the phrases they say. Generate the art with the image provider you choose.
- **Plugins** for anything else you want it to watch (an alert file from your own tooling, for example).

Windows only for now (layered Win32 window). macOS/Linux is on the roadmap below.

## Install

```powershell
git clone https://github.com/bdehooge/familiar; cd familiar
pip install -e .
python -m familiar.install      # adds Claude Code and Codex hooks, backing up existing files first
pythonw -m familiar             # start it (uses the bundled Orion until you set your own persona)
```

The installer updates `settings.json` in your normal Claude Code folder and every account in Familiar's [config](#config-familiarconfigjson), so run it again after adding one. Claude Code needs a recent version for `onFailure` (2.1.295) and `Interrupt` (2.1.335).

If your Codex folder exists (`$env:CODEX_HOME` or `~/.codex`), the installer also updates its `hooks.json`. **Open Codex, type `/hooks` and trust Familiar's hooks** after installing or changing them. Codex checks the event, list position and contents. Running the installer again leaves correct Codex hooks in place.

`--dir PATH` limits installation or removal to that one Claude Code folder. Otherwise, `--remove` removes only Familiar's hooks from both tools, even with Codex disabled.

## The moods

| Mood | When |
|---|---|
| idle | nothing happening |
| think | the agent is thinking, reading or searching |
| work | the agent is running commands or editing files |
| wait | the agent needs your input or permission |
| happy | a task just finished, or you booped it |
| alert | a plugin raised a real problem, or the GPU is hot |
| sad | your Claude 5-hour window is 95%+ used (on every tracked account) |
| gpu | the GPU is busy (games, renders, local models) |
| sleep | you've been away 10 minutes (2 after 11 PM) |

## Included personas

Free, in `personas/`. Right-click your pet > **Personas** to switch; it happens right away and is remembered. Your own personas show up there too when their folders are in `~/.familiar/personas/`.

- **Orion** (`personas/orion9`): a white spirit fox with circuit markings. The default.
- **Ducky** (`personas/ducky`): a rubber duck in tiny glasses and a teal bow tie, for rubber duck debugging.

## Make your own persona

A persona is a folder: `persona.json` + `frames/<mood>_<n>.png`. Frame 0 is the base pose, 1–9 loop.

1. Copy `personas/orion/persona.json` to `personas/<you>/persona.json`. Set `name`, a one-sentence visual `description` of your character, the phrases, and optionally `poses` / `motions` per mood.
2. Put a reference image of your character in the folder and set `"reference"` to its file name.
   If your character has green in it, add `"key": "magenta"` so a magenta background is used instead of green.
3. Generate, with the provider you choose:
   ```powershell
   pip install -e ".[art]"                                       # once: extra tools for cutting the art
   python tools/generate.py personas/<you> --provider gemini   # GEMINI_API_KEY
   python tools/generate.py personas/<you> --provider openai   # OPENAI_API_KEY
   python tools/generate.py personas/<you> --provider manual   # any chat app: it writes the prompts, you paste
   ```
   This makes 10 images: one 3×3 sheet with all 9 base poses (from your reference), then one 3×3 animation sheet per mood (from that mood's base pose, so the character stays on-model). Each sheet is keyed, cut and aligned automatically; reruns skip finished moods and never replace frames you fixed by hand.
4. Check `frames/_strips.png` (every animation) and `frames/_onion.png` (all frames averaged: sharp body = stable, blur = jitter). Regenerate a bad mood with `--only <mood>` after deleting `gen/<mood>.png`.
5. Right-click > Personas to pick it, or set `"persona": "C:/path/to/personas/<you>"` in `~/.familiar/config.json`.

Tips: image models drift, so expect to rerun one or two moods. Some return a different grid (a 2×3 or a repeated cell); `tools/frames.py anim <sheet> <mood> --out personas/<you>/frames --grid 2x3` handles other grids.

## Config (`~/.familiar/config.json`)

```json
{
  "persona": "C:/Users/you/familiar/personas/orion9",
  "stats": true,
  "hardware": "auto",
  "size": 1.5,
  "claude_accounts": [
    {"label": "Personal", "dir": "~/.claude", "renew": true},
    {"label": "Work", "dir": "~/.claude-work", "renew": true}
  ],
  "plugins": {
    "alert_file": {"path": "C:/path/to/ALERT.txt", "meanings": {"disk": {"text": "Disk almost full ({msg})", "alarm": true}}}
  }
}
```

**Size:** right-click > Size, or hold Ctrl and scroll the mouse wheel over your pet (50% to 300%). Windows' display scale is applied on top.

**Codex:** set `"codex": false` to skip Codex hook installation and stop Familiar reading your Codex login, usage and session logs. To clear existing Codex hooks, run the installer with `--remove`, then run it again with Codex disabled to restore Claude Code hooks.

**Several Claude accounts:** each entry in `claude_accounts` gets its own usage row. `dir` is a Claude Code config folder; sign in to a second one with `$env:CLAUDE_CONFIG_DIR="$HOME\.claude-work"; claude auth login`. Leave the setting out to track just your normal login. Logins expire after about 8 hours unless Claude Code runs; `"renew": true` lets Familiar run Claude Code to renew an expired one, which may send a one-word Haiku prompt on that plan. Familiar removes API keys and provider settings from the environment first, and runs that prompt without your Claude Code settings, hooks or tools. Without renewal, the last known numbers stay up, greyed out.

## Data sources

| Footer cell | Source |
|---|---|
| CPU / RAM load, RAM free | `psutil` |
| GPU load, temp, power | the NVIDIA driver (NVML, or `nvidia-smi`), else MSI Afterburner (any GPU) |
| CPU temp and power | [MSI Afterburner](https://www.msi.com/Landing/afterburner/graphics-cards) running (works with any brand of GPU; read from its hardware-monitor shared memory, no admin needed), or [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) with Options > Remote Web Server on (port 8085). Windows exposes neither without admin rights |
| Claude 5h / week | the plan-usage endpoint behind Claude Code's `/usage`, read with the OAuth token Claude Code already stores locally. Read-only, polled every 5 min. This endpoint is not a documented public API and may change |
| Codex window % | the rate-limit endpoint behind the Codex CLI's `/status`, read with the token the Codex CLI stores in `~/.codex/auth.json`. Row is hidden when Codex isn't signed in. Also undocumented |
| TODAY | Tokens used since local midnight, including cached tokens. Familiar sums Claude Code transcripts (your normal `~/.claude` and tracked accounts, including subagents) and saved Codex sessions under `$env:CODEX_HOME/sessions` or `~/.codex/sessions`. Codex runs started with `--ephemeral` don't count because Codex saves no session log for them. If you use OpenClaw, its own model calls are added from its session databases (`~/.openclaw`, opened read-only); calls it makes through another command-line tool are left out so Claude Code's aren't counted twice. Set `"openclaw": false` to skip it. |

The CPU / GPU / RAM table is optional. By default (`"hardware": "auto"`) it appears once Afterburner or LibreHardwareMonitor is found; right-click > Hardware table pins it on or off. The Claude / Codex rows always show with the footer.

Nothing leaves your machine except those usage requests (Anthropic, and OpenAI if Codex is signed in), the optional login renewal (`"renew": true`), and image requests to the provider you pick when generating art.

## Roadmap

Ideas from a [review by three AI models](docs/REVIEW-2026-12-22.md) (Claude Opus 5.6, GPT-6.3 Astra, Gemini 4 Neon). The bugs it found are fixed.

**Next: features**
- Tray icon (show, hide, reset position, quit), start with Windows
- Session list with a waiting count
- Opt-in `claude --settings familiar-hooks.json` mode for people who launch Claude Code from a wrapper, so settings.json is never touched
- `python -m familiar.doctor` to check an install
- Optional sound or notification when Claude is waiting or done, and usage warnings
- A tiny OpenClaw bridge plugin, so OpenClaw sessions drive the same moods

**Later**
- AMD / Intel GPU stats without Afterburner
- Cross-platform window (Tauri or Qt) so macOS and Linux work
- Persona gallery, once packs can be checked automatically
- Hookless fallback that reads Claude Code's terminal title

## Layout

```
familiar/app.py        window, mood state machine, menu
familiar/render.py     sprite + bubble + footer drawing (headless-testable)
familiar/sources.py    system stats, Claude and Codex usage, tokens today, agent state
familiar/hook.py       Claude Code and Codex hook handler (one state file per session in ~/.familiar/sessions)
familiar/install.py    adds/removes the hooks
familiar/files.py      safe reading and writing of JSON files
familiar/plugins/      optional watchers
tools/generate.py      art generation (gemini | openai | manual)
tools/frames.py        key, cut, scale and align sheets into frames; previews
personas/orion9/       Orion, the default persona, all 9 moods
personas/ducky/        Ducky, a rubber duck for rubber duck debugging, all 9 moods
personas/orion/        older 6-mood set
docs/                  demo and review notes
```

## Tip jar

Familiar is free and MIT-licensed. If it made your desk a little friendlier and you'd like to say thanks:

- SOL: `DETQrWCKbFPqnM25W8DSoDg62ZsgTumTbn2hzrxZCA2e`
- BTC: `bc1pffe6appnq6w8g68q8rcdzw9fmyxk2hcl3j87w2f8jcy5ucgsw0wqn3wxtc`
- ETH: `0x88AD23C103A25A4F1a730212CC290B55Afb0404A`
