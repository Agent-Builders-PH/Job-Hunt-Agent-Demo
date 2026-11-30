<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/ab-logo-white.png">
    <img src="assets/ab-logo-dark.png" alt="Agent Builders Philippines" width="320">
  </picture>
</p>

# Job Hunt Agent: starter template

**Agent Builders PH · Episode 4.** Build a personal agent that finds roles that fit you, reads each posting, drops the ones that break your deal-breakers, and tailors your resume bullets to the best match without inventing anything. Claude searches and reads the web with its **web search** and **web fetch** tools, inside an [Agno](https://docs.agno.com) agent that saves each job with a strict tool.

You'll build it in three phases: a **Hunter** agent that searches, reads and saves what each posting says, **plain Python** that records every field with its exact quote and decides what fits you, and a **proof check** that trusts a job only when its zero-knowledge Proof of Fit checks out on Prismochain Glassnet, Prismo's public test network. The host has already made the proofs; you only check them, with free read-only calls.

📘 **Follow [MODULE.md](MODULE.md)**. It walks you through everything, from setup to all 12 test cases.

🧭 **Prefer a click-through checklist?** This repo has a walkthrough guide, [WALKTHROUGH.html](WALKTHROUGH.html), with an interactive map of how the agent works, every step with copy buttons, and tick-boxes that remember your progress. GitHub shows that file as source code, so open your local copy after cloning: `start WALKTHROUGH.html` (Windows) or `open WALKTHROUGH.html` (macOS).

🖥️ **Prefer a browser?** Run `python app.py` and open http://127.0.0.1:8767: the same agent, with the four steps, the ranked shortlist and each job's proof badge. Until your TODOs are done, it shows which one the pipeline stopped at.

## Get started

```bash
git clone https://github.com/Agent-Builders-PH/Job-Hunt-Agent-Demo.git
cd Job-Hunt-Agent-Demo

uv venv --python 3.12
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS / Linux
uv pip install -r requirements.txt

cp .env.example .env            # Windows: copy .env.example .env
python check.py                 # shows what's left to build
```

Before you run `check.py`, open `.env` and fill in two lines: your Anthropic key after `ANTHROPIC_API_KEY=`, and the day's dollar rate the host shares after `USD_TO_PHP=` (for example `USD_TO_PHP=56`). Leave `SEARCH_MODE=cached` and `CHAIN_MODE=cached`: the Hunter reads the 10 sample posts in `postings/`, and the proofs are checked against the answers Glassnet gave for them, saved in `chain_cache/`. Nothing else needs a key or a wallet.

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

After each TODO, run the offline checks for that phase. No Claude calls, no cost:

```bash
python check.py 1 --offline     # PASS / FAIL (with a hint) / TODO
```

Drop `--offline` when a phase passes, and `check.py` runs the Hunter on the cached posts with Claude (Phase 1 also makes one real web search). Behind by more than a phase? Copy the finished file from `solutions/` into `job_hunt/`, for example `copy solutions\score.py job_hunt\score.py` (MODULE §9).

When `python check.py 3` prints `12 of 12 cases pass`, you're done. 🎉 Its last line then says `All 12 cases pass. Try it: python hunt.py   then   python hunt.py --tailor 1   then   python app.py`.

## Never commit secrets

`.env` is in `.gitignore`, and so are your own files: `out/` (your tailored resumes), `data/jobs.json`, `data/shortlist.json` and `data/pages/` (your last hunt), and `my-postings/`. Keep it that way, never paste a key in the group chat, and keep your own copy of this repo **private** once your real resume and wants are in `me/`.
