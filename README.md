<p align="center">
  <img src="assets/jinja.gif" alt="Jinja with a floating ghost and a little devil" width="100%">
</p>

# Jinja

i wanted a ghost in my terminal. then i got tired of opening another window every time i switched accounts.

Jinja is a Windows chat client for Codex. **Tab** swaps between ChatGPT and an optional credit-grants account. Your half-written message stays where you left it. The ghost hangs out while you wait, and the answer starts appearing as Codex writes it.

Type `/devil` if the ghost looks a little too well behaved.

![Jinja switches to Hellfire on GPT-6.3 Astra, streams a staging review, ranks three fixes, then shows isolated workers and local status](assets/demo.gif)

*Scripted demo using Jinja’s terminal mascots. The staging host, findings and `review.json` plan are fictional. Playing the animation makes no requests to the host.*

## Get it running

Use Windows 11, Python 3.13+, PowerShell and a signed-in Codex Desktop install. Windows Terminal gives the colors room to breathe.

```powershell
git clone https://github.com/SSH-PuR66/Jinja.git
cd Jinja
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 jinja_chat.py
```

With the environment active, `.\jinja.cmd` works too.

The default is **GPT-6.3 Astra**. If it isn't in your local catalog, use `/models` and pick one that is. Catalog entries don't guarantee access. The desktop tab expects the Windows OpenAI.Codex package and an existing `.codex-desktop` home with a `models_cache.json` file.

## Try these

| Type this | What happens |
| --- | --- |
| Tab or `/switch` | Swap accounts. Each tab keeps its own draft, conversation and model. |
| `/models` · `/model 2` · `/model default` | See the current catalog, pick by number or reset. |
| `/ghost` · `/devil` · `/flag` | Change colors and mascot or replay the intro. |
| Alt+Enter | Add a line without sending. |
| `/new` · `/clear` | Start fresh or just clear the display. |
| `/status` · `/retry` · `/exit` | Check the route, repeat the last prompt or quit. |

Chat runs read-only. Jinja uses Codex app-server over stdio and listens for assistant text deltas. You see the latest lines while the mascot moves, then the full Markdown reply. Set `JINJA_NO_ANIMATION=1` for a still mascot.

### The second tab

You can skip this entirely. The grants tab expects the npm Codex CLI, the existing `.codex` home and an `org_proxy` Responses provider at `http://127.0.0.1:8787/v1` using `OPENAI_API_KEY` with `requires_openai_auth` set to false. Jinja checks the route before sending. It doesn't ship a proxy, copy login sessions or silently switch billing sources.

### Teach it your nicknames

Run `/mw status` to create `jinja_middleware.json` beside the launcher. Edit it and send the next message. The file stays out of Git.

```json
{
  "enabled": true,
  "system_preamble": "Keep answers short.",
  "outbound_replace": [{"from": "moonbase", "to": "the demo project"}],
  "inbound_replace": [{"from": "the demo project", "to": "moonbase"}],
  "extra_codex_args": []
}
```

Preamble text goes at the front of your user message. Rules run in order on literal substrings, ignoring case. Inbound rules affect the display. They don't edit stored conversation history. The starter file uses empty rules and no preamble.

- `/mw on`, `/mw off` and `/mw reload` control the local file. Each chat turn reads it again.
- Extra flags accept `--enable` or `--disable` paired with `shell_snapshot`, `multi_agent`, `apps` or `web_search_request`, subject to CLI support.
- `/mw sync-proxy` stages the outbound rules in `Desktop/sse-dev-proxy/config.local.yaml` under `request_body_transforms.string_replacements`. It leaves unrelated rules alone and never restarts the service. After a restart, proxy replacements are global, case-sensitive and can apply a second time. Keep rules idempotent. Turning local middleware off doesn't remove staged rules until you sync and restart again.

### Local extras

**`/dag`** uses your desktop sign-in even from the other tab. Keep private data out of prompts and specs.

- For a single task, try `/dag write hello.txt containing hello world` or pass a text, Markdown or JSON brief. One ephemeral read-only worker returns a bundle. A separate Python process checks file names, sizes, UTF-8, Python syntax and JSON structure.
- For a structured JSON plan, install **dag-packer** separately with its Windows virtual environment. Place the checkout next to Jinja or set `DAG_PACKER_HOME` to its directory before launching Jinja. To run the packer’s example, enter `/dag "..\dag-packer\sample.json"` from the Jinja directory.

Jinja asks `normalizer.py` for the dependency order and exports DTO bundles. Then `dispatch.py` runs each worker with a disposable Codex home and memory off. The verifier must fail before the change and pass afterward. Jinja checks every report for acceptance, cleanup and protected-file violations before saving the handlers and alias map.

Both paths save results in a fresh `plugins/dag_*` directory. Jinja never imports them. Read the files before use.

**`/nb`**, **`/app`** and **`/scan`** are optional adapters for a separately installed `nb.cmd` beside Jinja. They run local commands directly, outside chat. The companion app and its data aren't included. Commands can cause real changes in that app.

## Run the tests

```powershell
python -m unittest test_jinja.Behavior -v
```

Offline by default. Set `JINJA_TEST_LIVE=1` or `JINJA_TEST_NB=1` and run `python -m unittest test_jinja.Installed -v` for the optional live checks. The live chat test uses account quota.

Personal project. Independent of OpenAI and the Jinja template engine.
