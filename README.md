# Jinja Desktop + CLI

Jinja brings chat, account switching and local SSE controls into one Windows app. Choose Astra, Alt, ChatGPT or Grants. Each tab keeps its own draft and conversation. The terminal is still available from **Open CLI** or any project directory.

![Jinja Desktop control panel with a local proxy, four connections and a live activity view](assets/desktop.png)

*Example connections from the offline UI test.*

## Install on Windows

Use Windows 11, Python 3.13 or newer, PowerShell and the Microsoft Edge WebView2 Runtime. The installer builds an x64 Windows executable with the .NET Framework compiler and downloads the pinned WebView2 SDK. The first installation needs access to NuGet and Python packages.

```powershell
git clone https://github.com/SSH-PuR66/Jinja.git
cd Jinja
.\setup-desktop.ps1 -Shortcut -Start
```

The installer creates a local Python environment. Keep `bin\Jinja.exe`, the `desktop` folder and the Python files together. To use only the terminal, install `requirements.txt` in a Python environment and run `.\jinja.cmd`.

**ChatGPT** uses the local Codex Desktop sign-in. **Astra** and **Alt** use a compatible sse-dev-proxy installation. **Grants** needs a configured Codex CLI and a working proxy. A fresh public clone contains the desktop and CLI clients. It contains no private proxy installation, provider keys, account sessions or enabled routes. If you already have the companion, set `SSE_PROXY_HOME` to its checkout before starting Jinja.

## First run

1. Open **Overview** to inspect the four connections. **Start proxy** starts the installed service on `127.0.0.1:8787` if the port is free. A compatible process is reused. An occupied incompatible port is left alone.
2. Use **Routes** to check local availability and cooldowns. **Configured** checks account routing only. Readiness does not establish account quota, billing or a successful generation.
3. Open **Chat**, select a tab, choose an effort and send. **Stop** discards the unfinished response from Jinja's history. A provider may continue working until cancellation reaches it. Saved desktop preferences exclude chat content.
4. Choose a **CLI workspace** and use **Open CLI** for project operations, reviewed edits, DAG plans and [Forge](FORGE.md). **Tools → Run demo** exercises Forge in a disposable directory and checks rollback. It needs no model account.

**Ctrl K** opens commands. **Ctrl 1–4** switches between Overview, Chat, Routes and Tools. **Ctrl T** opens the terminal. **Ctrl R** refreshes local status.

| Windows command | Action |
| --- | --- |
| `.\jinja.cmd desktop` | Launch the native window from this directory |
| `.\jinja.cmd` | Open the original interactive terminal |
| `.\jinja.cmd up` | Start or reuse SSE on 8787 and pin the terminal to it |
| `.\jinja.cmd status --json` | Check local availability without starting a service |
| `.\jinja.cmd routes` | Inspect route details, cooldowns and limits |
| `.\jinja.cmd doctor` | Check local dependencies |

See [desktop architecture and verification](desktop/README.md) for the build, local message protocol and test procedures.

## The terminal

I wanted a ghost in my terminal. Then I got tired of opening another window every time I switched accounts. Hit **Tab** halfway through a sentence. Switch back and your draft is still there. The ghost gets horns when you type `/devil`.

![Jinja’s ghost and devil over the rooftops at dusk](assets/jinja.gif)

![A terminal demo at the fictional Acme Lab](assets/demo.gif)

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

### Grants

The optional Grants tab expects the npm Codex CLI, the existing `.codex` home and an `org_proxy` Responses provider at `http://127.0.0.1:8787/v1` using `OPENAI_API_KEY` with `requires_openai_auth` set to false. Jinja checks the route before sending. Desktop and CLI account files stay separate.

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

### Astra Local 2.3

Jinja finds sse-dev-proxy through `SSE_PROXY_HOME`, an existing local override, a bundled checkout or a sibling directory, in that order. The desktop and `jinja up` stay on 8787. The standalone terminal can also use compatible loopback sidecars. Older services without `GET /lanes/local/status` cannot pass the desktop compatibility check.

Start with `jinja_middleware.example.json`. Both context cleanup and response retry are off by default. The proxy checks the configured middleware file on every lane request. A change to the proxy code requires a compatible running build.

- Desktop pool chats request strict routing. Review any configured preflight rules before sending sensitive material. The CLI also offers `/auto`, which can retry on a configured alternate provider. Original-payload replay shares the original conversation with that provider, including any history removed from the first request.
- Retry inspects the first 320 characters by default. A structured prefix can commit the stream sooner. Once the client receives output, later interruptions cannot trigger a transparent replacement.
- `/nb files` checks file presence. `/nb check-map` validates a local map without displaying it. The optional NB application, its workers and personal configuration are separate from this repository.
- Keep `config.json`, `private_map.json`, `jinja.local.json` and `jinja_middleware.json` local. Never put credentials in a shared example.

### Local extras

**`/dag`** uses your desktop sign-in even from the other tab. Keep private data out of prompts and specs.

- For a single task, try `/dag write hello.txt containing hello world` or pass a text, Markdown or JSON brief. One ephemeral read-only worker returns a bundle. A separate Python process checks file names, sizes, UTF-8, Python syntax and JSON structure.
- For a structured JSON plan, install **dag-packer** separately with its Windows virtual environment. Place the checkout next to Jinja or set `DAG_PACKER_HOME` to its directory before launching Jinja. To run the packer’s example, enter `/dag "..\dag-packer\sample.json"` from the Jinja directory.

Jinja asks `normalizer.py` for the dependency order and exports DTO bundles. Then `dispatch.py` runs each worker with a disposable Codex home and memory off. The verifier must fail before the change and pass afterward. Jinja checks every report for acceptance, cleanup and protected-file violations before saving the handlers and alias map.

Both paths save results in a fresh `plugins/dag_*` directory. Jinja never imports them. Read the files before use.

**`/nb`**, **`/app`** and **`/scan`** are optional adapters for a separately installed `nb.cmd` beside Jinja. They run local commands directly, outside chat. The companion app and its data aren't included. Commands can cause real changes in that app.

## Run the tests

```powershell
python -B -X utf8 -m unittest discover -v
```

Offline by default. Set `JINJA_TEST_LIVE=1` or `JINJA_TEST_NB=1` and run `python -m unittest test_jinja.Installed -v` for the optional live checks. The live chat test uses account quota.

Personal project. Independent of OpenAI and the Jinja template engine.
