<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/ab-logo-white.png">
    <img src="assets/ab-logo-dark.png" alt="Agent Builders Philippines" width="300">
  </picture>
  &nbsp;&nbsp;&nbsp;&nbsp;
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/prismo-logo-white.png">
    <img src="assets/prismo-logo-dark.png" alt="Prismo" width="200">
  </picture>
</p>

# Job Hunt Agent: starter template

**Agent Builders PH · Episode 4.** Build a personal agent that finds roles that fit you, reads each posting, drops the ones that break your deal-breakers, and tailors your resume bullets to the best match without inventing anything. Claude searches and reads the web with its **web search** and **web fetch** tools, inside an [Agno](https://docs.agno.com) agent that saves each job with a strict tool.

You'll build it in three phases: a **Hunter** agent that searches, reads and saves what each posting says, **plain Python** that records every field with its exact quote and decides what fits you, and a **proof check** that trusts a job only when its zero-knowledge Proof of Fit checks out on Prismochain Glassnet, Prismo's public test network. The host has already made the proofs; you only check them, with free read-only calls.

📘 **Follow [MODULE.md](MODULE.md)**. It walks you through everything, from setup to all 12 test cases.

🧭 **Prefer a click-through checklist?** Open the **[walkthrough guide](https://claude.ai/artifact/FeYNZm2rTRvgQxAfWcmmyi)**: an interactive map of how the agent works, every step with copy buttons and what you should see, and tick-boxes that remember your progress. A copy is also in this repo as [WALKTHROUGH.html](WALKTHROUGH.html); GitHub shows that file as source code, so open your local copy after cloning: `start WALKTHROUGH.html` (Windows) or `open WALKTHROUGH.html` (macOS).

🖥️ **Prefer a browser?** Run `python app.py` and open http://127.0.0.1:8767: the same agent, with the four steps, the ranked shortlist and each job's proof badge. Under a badge, **View on the Prismo explorer ↗** opens the transaction that registered the job's facts on the chain. Until your TODOs are done, it shows which one the pipeline stopped at.

## What you need

- **A laptop with PowerShell.** Every Windows 10 and 11 laptop has it. The steps below are for Windows; macOS and Linux need only small changes (see the end of "Get started").
- **uv**, which also installs Python 3.12 for you. You don't need to install Python yourself. If you already have another Python, such as 3.13, leave it: this project makes its own 3.12. To install uv, paste this into PowerShell, then **close PowerShell and open it again**:
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```
  That's the official command from [docs.astral.sh/uv](https://docs.astral.sh/uv/getting-started/installation/). Type `uv --version` to check: it prints a version number.
- **Git**, from [git-scm.com](https://git-scm.com/downloads/win). Accept the defaults. Type `git --version` to check.
- **A code editor.** [VS Code](https://code.visualstudio.com) is free and the easiest. Notepad works too.
- **An Anthropic API key**, from the [Claude Console](https://console.anthropic.com) → **API keys**, with a little prepaid credit. Every offline check is free. The live checks run the Hunter about four times on Claude Sonnet 5.5, plus a few Tailor calls and one real web search ($10 per 1,000 searches). Plan on a few US dollars for the whole session.
  <!-- HOST: replace "a few US dollars" with the per-person cost you measured in rehearsal. -->
- **The day's dollar rate (USD to PHP)**, which the host shares, for example `56`. Code uses it to turn pay in dollars into pesos.
- **Nothing for the chain.** No wallet, no key, no account.

## Get started (Windows PowerShell)

Open PowerShell: press the Windows key, type `PowerShell`, press Enter. Then type each command below, one at a time, and press Enter. Under each step is what you should see.

**1. Get the code**

```powershell
git clone https://github.com/Agent-Builders-PH/Job-Hunt-Agent-Demo.git
cd Job-Hunt-Agent-Demo
```

You see `Cloning into 'Job-Hunt-Agent-Demo'...` and a few progress lines. From now on, every command runs inside this folder.

**2. Make the project's own Python**

```powershell
uv venv --python 3.12
```

You see `Using CPython 3.12...` and `Creating virtual environment at: .venv`. The first time, uv also downloads Python 3.12 (about 20 MB). Type `--python 3.12` every time: without it, uv may pick another Python on your laptop.

**3. Let PowerShell run the activate script (once per laptop)**

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

If PowerShell asks you to confirm, type `Y` and press Enter. This changes a setting for your own Windows account only, and needs no admin. Skip it and the next step stops with a red `running scripts is disabled on this system`.

**4. Turn the project's Python on**

```powershell
.venv\Scripts\activate
```

Your prompt now starts with `(Job-Hunt-Agent-Demo)`. Do this step every time you open a new PowerShell window for this project.

**5. Install the packages**

```powershell
uv pip install -r requirements.txt
```

You see `Installed 39 packages`, then a list in A to Z order that includes `+ agno==3.1.3` and `+ anthropic==1.14.0`.

**6. Add your key and the rate**

```powershell
copy .env.example .env
notepad .env
```

Run the `copy` line only once: running it again replaces your `.env`, key and all, with the example. Notepad opens `.env`. Change two lines, with no quotes and no spaces:

```
ANTHROPIC_API_KEY=sk-ant-...your key...
USD_TO_PHP=56
```

Use the rate the host shares (56 is only an example). Leave every other line as it is, including `SEARCH_MODE=cached` and `CHAIN_MODE=cached`: the Hunter reads the 10 sample posts in `postings/`, and the proofs are checked against the answers Glassnet gave for them, saved in `chain_cache/`. Save with Ctrl+S and close Notepad.

**7. Run the first check**

```powershell
python check.py
```

Success looks like this. Your Python version may differ:

```
Phase 0
      Python 3.12.3, agno 3.1.3, anthropic 1.14.0
  PASS  python and packages
      setup ok, SEARCH_MODE=cached, CHAIN_MODE=cached, 10 sample posts, USD_TO_PHP=56
  PASS  settings and samples ready
  PASS  browser ui ready
  ...   anthropic key works (live)
  PASS  anthropic key works

Phase 1
  TODO  todo1 web search tool: TODO 1: write the WEB_SEARCH dict in job_hunt/hunter.py
  TODO  todo2 web fetch tool: TODO 2: write the WEB_FETCH dict in job_hunt/hunter.py
  TODO  todo3 hunter tools: TODO 3: give the Hunter its tools in build_hunter() (job_hunt/hunter.py)
  PASS  cached tools read the sample posts
  ...
Next: finish Phase 1 (the first TODO or FAIL above), then python check.py 1
```

**TODO** lines are normal: they're the work ahead of you. A fresh starter prints 25 of them, and no FAIL. Only **FAIL** lines need fixing now. The line under `Phase 0` must say `Python 3.12`. If it says another version, or you see `FAIL  python and packages: agno isn't installed in this Python`, the project's Python isn't on: go back to step 4. `check.py` stops right after that line, because every other check would fail the same way.

No key yet? Run `python check.py --offline`. It skips the key check, and everything else works the same.

No rate yet? `check.py` says `USD_TO_PHP not set yet` and still passes: every check uses its own rate (56). `python hunt.py` needs yours, and stops and asks for it before Claude runs.

**Can't change the setting in step 3?** Some work laptops block it. Skip steps 3 and 4, and put `uv run` in front of every `python` command instead, for example `uv run python check.py`. uv finds the project's Python by itself, so nothing needs turning on.

**macOS or Linux:** skip step 3, use `source .venv/bin/activate` in step 4, `cp .env.example .env` and any editor in step 6, and `/` instead of `\` in paths.

## How this template works

The project structure is ready. The parts you build are marked **`TODO`**, numbered to match the module:

| TODO | File → symbol | Module section |
|---|---|---|
| 1 | `job_hunt/hunter.py` → `WEB_SEARCH` | §5 Phase 1: the web search tool |
| 2 | `job_hunt/hunter.py` → `WEB_FETCH` | §5 the web fetch tool |
| 3 | `job_hunt/hunter.py` → `build_hunter` | §5 the Hunter's tools |
| 4 | `job_hunt/tools.py` → `SAVE_JOB_SCHEMA`, `save_job` | §6 Phase 2: `save_job` as a strict tool |
| 5 | `job_hunt/score.py` → `deal_breakers` | §6 deal-breakers in code |
| 6 | `job_hunt/score.py` → `fit_score` | §6 the fit score |
| 7 | `job_hunt/proof.py` → `verify` | §7 Phase 3: the three checks |
| 8 | `job_hunt/ground.py` → `ground` | §7 ground every field in the proof |

Open the project in VS Code with `code .`, or one file in Notepad, for example `notepad job_hunt\hunter.py`. Each TODO comment in the file says what to delete and where to paste. Four rules cover every TODO:

- **Delete the placeholder.** TODOs 1, 2 and 4 replace a line like `WEB_SEARCH = {}` (TODO 4: both `SAVE_JOB_SCHEMA = {}` and `save_job = None`). TODOs 3 and 5 to 8 replace the `raise NotImplementedError(...)` line. If you leave the old line in, `check.py` keeps saying TODO.
- **TODOs 1, 2 and 4 start at the left edge,** with no spaces in front.
- **TODOs 3 and 5 to 8 go inside a function.** Every line starts with 4 spaces, like the TODO comment above it, and 8 spaces under an `if` or `for`. Use spaces, not the Tab key (VS Code turns a Tab into spaces for you; Notepad doesn't).
- **The `def` line is already there.** MODULE.md shows each whole function so you can see where your lines go. Paste only the lines under the `def` line and its docstring, the `"""..."""` line.

After each TODO, save the file and run the offline checks for that phase. There are 41 of them across Setup and the three phases, with a scripted Hunter in Claude's place and a fake Prismo node: no Claude calls, no cost:

```powershell
python check.py 1 --offline     # PASS / FAIL (with a hint) / TODO
```

When every check of the phase passes, the last line says `Offline checks pass. Drop --offline for the live check: python check.py 1`. Drop `--offline` then, and `check.py` runs the Hunter on the cached posts with Claude (Phase 1 also makes one real web search).

Behind by more than a phase? Copy the finished file from `solutions/` into `job_hunt/`, for example `copy solutions\score.py job_hunt\score.py` (MODULE §9).

When `python check.py 3` prints `12 of 12 cases pass`, you're done. 🎉 Its last line then says `All 12 cases pass. Try it: python hunt.py   then   python hunt.py --tailor 1   then   python app.py`.

In the shortlist `python hunt.py` prints, every proof line now has the link to its transaction on the Prismo explorer, which anyone can open:

```
 1. 86  Junior AI Engineer, Bituin Labs    Remote  PHP 80,000-100,000/mo
        PROVEN  registered by Bituin Labs (0x7b6a…5491), confirmed Nov 30 12:42 PM: title, pay, setup, shift, PH OK
        on chain   https://explorer.glassnet.prismo.network/tx/0x8cb36b242375b90638a5c4da808d2aeb8d3b8b340000ae9481893bb5df11071d
```

## If something goes wrong

| You see | What to do |
|---|---|
| `uv : The term 'uv' is not recognized` (or the same for `git`) | Install it (see "What you need"), then close PowerShell and open it again |
| `activate.ps1 cannot be loaded because running scripts is disabled on this system` | Do step 3, then step 4 again. Or use `uv run python ...` instead |
| `FAIL  python and packages: agno isn't installed in this Python (...), so the project's Python isn't on`, then `Stopped here: every other check needs agno` (or the line under `Phase 0` says `Python 3.13`) | The project's Python isn't on. Do step 4: your prompt must start with `(Job-Hunt-Agent-Demo)`. Or use `uv run python check.py` |
| `FAIL  python and packages: agno isn't installed in .venv yet` | Do step 5 |
| `FAIL  anthropic key works: No .env yet` | Do step 6 |
| `USD_TO_PHP not set yet` | Not a FAIL: the checks use their own rate. Put the host's rate after `USD_TO_PHP=` in `.env` before you run `python hunt.py` |
| `USD_TO_PHP is not set` (from `python hunt.py`) | Put the host's rate after `USD_TO_PHP=` in `.env`, and save |
| `FAIL  anthropic key works: ANTHROPIC_API_KEY in .env is empty or still the placeholder. Paste your key from console.anthropic.com into .env, or run python check.py --offline` | Paste your key after `ANTHROPIC_API_KEY=` in `.env`, and save. Or use `--offline` until you have one |
| `FAIL  anthropic key works: Anthropic rejected the key in .env (401)`, or `Claude can't be reached with the key in .env` from `hunt.py` | The key is wrong or revoked. Make a new one in the Claude Console and paste it again |
| `TODO 1: write the WEB_SEARCH dict in job_hunt/hunter.py (is the old WEB_SEARCH = {} line still below your code?)` (or `WEB_FETCH = {}`, `save_job = None`) | You pasted the code but kept the old line, which empties it again. Delete the old line, save, run the check again |
| You pasted TODO 3 or 5 to 8, and `check.py` still says TODO for it | The `raise NotImplementedError(...)` line is still there, above your code. Delete it, save, run the check again |
| `IndentationError: unexpected indent` | A line has spaces in front where it shouldn't. TODOs 1, 2 and 4 start at the left edge |
| `SyntaxError: 'return' outside function`, `IndentationError: expected an indented block` or `unindent does not match` | Lines inside a function start with 4 spaces, and the lines under an `if` or `for` with 8 |
| `TabError: inconsistent use of tabs and spaces` | Some lines use the Tab key. Delete the space in front of each line and type 4 spaces instead |
| `build_hunter() returned None: did you paste a second def build_hunter inside it?` (or `deal_breakers`, `fit_score`, `verify`, `ground`) | You pasted the whole function inside the one already there. Delete the second `def` line and the docstring under it, and move the lines under it 4 spaces to the left |
| `Port 8767 is already in use` | `app.py` is already running in another window. Close it, or run `$env:HUNT_PORT="8770"; python app.py` |

More fixes, one for every message `check.py` and `hunt.py` print, are in MODULE §10.

## Never commit secrets

`.env` is in `.gitignore`, and so are your own files: `out/` (your tailored resumes), `data/jobs.json`, `data/shortlist.json` and `data/pages/` (your last hunt), and `my-postings/`. Keep it that way, never paste a key in the group chat, and keep your own copy of this repo **private** once your real resume and wants are in `me/`.
