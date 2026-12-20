# Two passes on one worker

Astra writes a file. The second model gets the complete draft and returns a revised file. Only the revision goes to the local verifier. An unchanged draft gets one more attempt. A verdict, truncated stream or failed verification cannot promote the draft.

This is a standalone Windows runner. Jinja chat and the existing `/dag` command keep their own execution paths.

## Run the two-worker example

Use Python 3.14, PowerShell and WSL with Python 3, GNU timeout and Bubblewrap installed. The runner expects Astra Local on loopback port 8790 with the desktop route, middleware and retry enabled. The inference service on port 18766 must accept OpenAI-compatible chat completions. The runner starts neither service. The model field is a request label and does not attest to the weights behind the endpoint.

Only run specifications you trust. A specification can supply an executable `verify_cmd` for a non-Python artifact. It runs with the bundle as its working directory and a 30-second timeout. The working directory does not sandbox a command.

```powershell
cd tools/dag-packer
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
& $py -m unittest tests.test_astra
.\run_astra_tasks.ps1 -DryRun -ProbeRoutes

$run = Join-Path $env:TEMP ("jinja-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $run | Out-Null
$map = Join-Path $run "aliases.json"
$bundles = Join-Path $run "bundles"
& $py normalizer.py sample.json --alias-style semantic --alias-map $map --export-bundles $bundles
if ($LASTEXITCODE) { throw "Export failed" }
.\run_astra_tasks.ps1 -Spec sample.json -AliasMap $map -BundlesDir $bundles -Effort medium
if ($LASTEXITCODE) { throw "Worker failed" }
& $py glue.py --spec sample.json --alias-map $map --handlers-dir $bundles
```

The sample counts two nonblank lines. Use a fresh export for each effort. The alias map stays outside the workers. Keep it and the generated files private.

The refiner requests streaming first and retries once without streaming for selected HTTP errors, including 504. The retry can incur additional inference time. A second failure stops the run. A proxy retry can also share a task with an alternate provider according to your existing middleware settings.
