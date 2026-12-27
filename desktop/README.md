# Inside Jinja Desktop

Jinja Desktop uses a Windows Forms host, Microsoft Edge WebView2 and the same Python client as [the CLI](../README.md). The host serves packaged HTML, CSS, icons and JavaScript at an in-process origin. It opens no TCP listener. The window works offline for diagnostics, the CLI launcher and the Forge demo.

## What runs where

- [Jinja.cs](host/Jinja.cs) creates the native window. It starts one Python child and forwards messages over standard input and output. It blocks external navigation, downloads and access to host objects.
- [jinja_desktop.py](../jinja_desktop.py) accepts a fixed set of actions. The workspace picker supplies the working directory for a new terminal. The web page cannot submit shell commands. Chat processes use Jinja's existing account and SSE clients.
- [jinja_runtime.py](../jinja_runtime.py) checks the local SSE service at `127.0.0.1:8787`. Opening the window checks status. **Start proxy** and `jinja up` can start an installed companion on a free port. Closing the window leaves the service available to the CLI.
- The ChatGPT and Grants tabs use separate existing Codex homes. Setup leaves account routing alone. The desktop stores appearance, refresh and keyboard preferences in the WebView profile. Drafts, activity and chat history in the panel live in memory for that window. Provider and CLI retention policies still apply.

## Bridge and SSE contract

Each UTF-8 JSON line carries an `id` and an `action`. Replies carry the same ID with `ok` and either `result` or `error`. For example, the panel checks availability with `{"id":"panel-1","action":"status"}`. A chat request adds `lane`, `text` and `effort`. Interim `delta` frames contain the latest visible answer so the panel can replace the preview. Only a completed reply advances the tab's conversation. **Stop** discards the local turn. It cannot guarantee that remote processing stops immediately.

The companion exposes `GET /lanes/local/status` with a compatible build ID, a policy check, strict routing, worker isolation, middleware flags and model availability. This check does not send a model prompt. **Routes** can request cooldown details. A route marked ready locally may still fail an upstream quota or authorization check. The outbound header policy allows only `content-type` and `accept`, with `User-Agent` set to `OpenAI/Python 1.68.2`. An incompatible service stays in place and the panel reports it.

## Build and verify

Run these commands at the checkout root on Windows. The build script verifies the pinned WebView2 NuGet package against its SHA-256 digest. Use `-CacheDir` to reuse a downloaded package. Use `-BuildOnly` to rebuild the executable when Python is already configured.

```powershell
.\setup-desktop.ps1
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -v
.\jinja.cmd status --json
```

For the optional browser checks, install Playwright in a development environment and use an installed Microsoft Edge or Playwright Chromium. The suite supplies a synthetic bridge and exercises all six pages. The example screenshot in the main README comes from this suite.

```powershell
python -m pip install playwright
python -B -X utf8 desktop\smoke_ui.py
```

To check WebView2 and the real Python bridge together, run the native self-test. It renders the local panel using a separate .webview-test profile beside the screenshot and exits. Keep the output private because it can show local workspace and route names.

```powershell
$preview = Join-Path $env:TEMP 'jinja-preview.png'
$process = Start-Process .\bin\Jinja.exe -ArgumentList "--self-test `"$preview`" --page overview --width 1280 --height 840" -PassThru -Wait -WindowStyle Hidden
$process.ExitCode
```

## Design reference

The sidebar, command palette and list with a detail pane draw on [ui_app.html](https://github.com/Xieshenhao-god/Shenghao-breaker-v2/blob/9d571aae1aa5561c8118abe99466a74536d6e175/ui_app.html). The separation of window, bridge and build script draws on [ui_bridge.py](https://github.com/Xieshenhao-god/Shenghao-breaker-v2/blob/9d571aae1aa5561c8118abe99466a74536d6e175/ui_bridge.py) and [build_v2.2.py](https://github.com/Xieshenhao-god/Shenghao-breaker-v2/blob/9d571aae1aa5561c8118abe99466a74536d6e175/build_v2.2.py). Jinja implements these ideas independently. Its mascot and icons come from the project's terminal artwork and original vector shapes. No code or assets from that project are bundled.
