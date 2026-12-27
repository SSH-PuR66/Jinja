// The desktop host shares the Python client with the terminal. Its only backend
// transport is the private stdin/stdout pair of the bridge it creates.
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("Jinja")]
[assembly: AssemblyProduct("Jinja Desktop")]
[assembly: AssemblyDescription("Jinja chat and SSE control panel")]
[assembly: AssemblyVersion("1.0.0.0")]

internal sealed class Jinja : Form
{
    const string Origin = "https://jinja.local";
    const string Home = Origin + "/index.html";
    const string Policy = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; " +
        "script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:";
    static readonly Dictionary<string, string> Mime = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
        {".html", "text/html; charset=utf-8"}, {".js", "text/javascript; charset=utf-8"},
        {".css", "text/css; charset=utf-8"}, {".svg", "image/svg+xml"}, {".png", "image/png"},
        {".jpg", "image/jpeg"}, {".jpeg", "image/jpeg"}, {".webp", "image/webp"}, {".gif", "image/gif"},
        {".ico", "image/x-icon"}, {".woff", "font/woff"}, {".woff2", "font/woff2"}, {".ttf", "font/ttf"}
    };
    readonly string root = Directory.GetParent(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\')).FullName;
    readonly WebView2 view = new WebView2();
    readonly BlockingCollection<string> requests = new BlockingCollection<string>(64);
    readonly string capture;
    readonly string page;
    readonly System.Windows.Forms.Timer watchdog = new System.Windows.Forms.Timer { Interval = 35000 };
    Process bridge;
    volatile bool closing;
    bool failed, loaded, sent, received, takingPicture;
    int result;

    [STAThread]
    static int Main(string[] args)
    {
        try
        {
            string png = null, page = "";
            int width = 1280, height = 840;
            for (int i = 0; i < args.Length; i += 2)
            {
                if (i + 1 == args.Length) return 2;
                var value = args[i + 1];
                switch (args[i])
                {
                    case "--self-test":
                        if (!value.EndsWith(".png", StringComparison.OrdinalIgnoreCase)) return 2;
                        png = Path.GetFullPath(value);
                        break;
                    case "--page":
                        if (!Regex.IsMatch(value, "^[a-zA-Z0-9_-]{1,50}$")) return 2;
                        page = "#" + value;
                        break;
                    case "--width": if (!int.TryParse(value, out width) || width < 640 || width > 3840) return 2; break;
                    case "--height": if (!int.TryParse(value, out height) || height < 480 || height > 2160) return 2; break;
                    default: return 2;
                }
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var app = new Jinja(png, page, width, height))
            {
                Application.ThreadException += delegate { app.Fail(10, "The desktop window could not initialize. Reopen Jinja."); };
                Application.Run(app);
                return app.result;
            }
        }
        catch
        {
            if (args.Length == 0)
                MessageBox.Show("Keep Jinja.exe with its WebView2 libraries and install Microsoft Edge WebView2 Runtime.",
                    "Jinja could not start", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 10;
        }
    }

    Jinja(string png, string hash, int width, int height)
    {
        capture = png;
        page = hash;
        Text = "Jinja";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        AutoScaleMode = AutoScaleMode.None;
        BackColor = Color.FromArgb(246, 248, 251);
        StartPosition = FormStartPosition.Manual;
        var area = Screen.FromPoint(Cursor.Position).WorkingArea;
        Location = area.Location;
        float scale;
        using (var graphics = CreateGraphics()) scale = graphics.DpiX / 96f;
        int w = (int)(width * scale), h = (int)(height * scale);
        if (capture == null)
        {
            int maxWidth = Math.Max(1, area.Width - (int)(32 * scale));
            int maxHeight = Math.Max(1, area.Height - (int)(32 * scale));
            MinimumSize = new Size(Math.Min(maxWidth, (int)(940 * scale)), Math.Min(maxHeight, (int)(650 * scale)));
            ClientSize = new Size(w, h);
            Size = new Size(Math.Min(maxWidth, Width), Math.Min(maxHeight, Height));
            Location = new Point(area.Left + (area.Width - Width) / 2, area.Top + (area.Height - Height) / 2);
        }
        else
        {
            ShowInTaskbar = false;
            ClientSize = new Size(w, h);
            Location = new Point(-18000, -18000);
            result = 15;
            watchdog.Tick += delegate { Close(); };
            watchdog.Start();
        }
        view.DefaultBackgroundColor = BackColor;
        view.Dock = DockStyle.Fill;
        Controls.Add(view);
        Load += Initialize;
    }

    protected override bool ShowWithoutActivation { get { return capture != null; } }

    async void Initialize(object sender, EventArgs args)
    {
        if (!File.Exists(Path.Combine(root, "desktop", "index.html")) ||
            !File.Exists(Path.Combine(root, "jinja_desktop.py")))
        {
            Fail(11, "Keep bin, desktop and jinja_desktop.py together in the Jinja installation.");
            return;
        }
        try
        {
            string profile = capture == null
                ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Jinja", "WebView2")
                : Path.Combine(Path.GetDirectoryName(capture), ".webview-test");
            var options = new CoreWebView2EnvironmentOptions();
            options.AdditionalBrowserArguments = "--disable-background-networking --disable-component-update";
            var environment = await CoreWebView2Environment.CreateAsync(null, profile, options);
            if (closing) return;
            await view.EnsureCoreWebView2Async(environment);
            if (closing) return;
            var core = view.CoreWebView2;
            var settings = core.Settings;
            settings.AreDefaultContextMenusEnabled = false;
            settings.AreDefaultScriptDialogsEnabled = false;
            settings.AreDevToolsEnabled = false;
            settings.AreHostObjectsAllowed = false;
            settings.IsPasswordAutosaveEnabled = false;
            settings.IsGeneralAutofillEnabled = false;
            settings.IsStatusBarEnabled = false;
            settings.AreBrowserAcceleratorKeysEnabled = false;
            settings.IsSwipeNavigationEnabled = false;
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
                CoreWebView2WebResourceRequestSourceKinds.All);
            core.WebResourceRequested += ServeLocal;
            core.NavigationStarting += (s, e) => e.Cancel = !IsMain(e.Uri);
            core.FrameNavigationStarting += (s, e) => e.Cancel = true;
            core.NewWindowRequested += (s, e) => e.Handled = true;
            core.DownloadStarting += (s, e) => { e.Cancel = true; e.Handled = true; };
            core.LaunchingExternalUriScheme += (s, e) => e.Cancel = true;
            core.PermissionRequested += (s, e) => { e.SavesInProfile = false; e.State = CoreWebView2PermissionState.Deny; };
            core.WebMessageReceived += ReceiveMessage;
            core.NavigationCompleted += (s, e) => {
                if (!e.IsSuccess) { Fail(13, "The local interface could not load. Check the desktop folder."); return; }
                loaded = true;
                CaptureWhenReady();
            };
            core.ProcessFailed += (s, e) => {
                if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                    e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                    Fail(13, "The desktop renderer stopped. Reopen Jinja.");
            };
            if (!StartBridge()) { Fail(12, "Could not start Jinja's Python bridge. Check the Python environment and dependencies."); return; }
            core.Navigate(Home + page);
        }
        catch { Fail(10, "Jinja needs the Microsoft Edge WebView2 Runtime. Check the installation and reopen Jinja."); }
    }

    static bool IsMain(string uri)
    {
        return uri == Home || uri.StartsWith(Home + "#", StringComparison.Ordinal);
    }

    // Route only bundled UI assets. No loopback HTTP server, navigation to other
    // origins, directory listing or access to Python settings through the page.
    void ServeLocal(object sender, CoreWebView2WebResourceRequestedEventArgs e)
    {
        var env = view.CoreWebView2.Environment;
        try
        {
            Uri uri = new Uri(e.Request.Uri);
            string path = Uri.UnescapeDataString(uri.AbsolutePath).TrimStart('/');
            string type;
            if (e.Request.Method == "GET" && uri.GetLeftPart(UriPartial.Authority) == Origin &&
                Regex.IsMatch(path, @"^[A-Za-z0-9_][A-Za-z0-9 _./-]*$") && !path.Contains("..") &&
                !path.StartsWith("host/", StringComparison.OrdinalIgnoreCase) &&
                Mime.TryGetValue(Path.GetExtension(path), out type) &&
                (path == "index.html" || !type.StartsWith("text/html")))
            {
                var file = Path.Combine(root, "desktop", path.Replace('/', '\\'));
                var stream = new MemoryStream(File.ReadAllBytes(file), false);
                e.Response = env.CreateWebResourceResponse(stream, 200, "OK", "Content-Type: " + type +
                    "\r\nX-Content-Type-Options: nosniff\r\nCache-Control: no-store\r\nContent-Security-Policy: " + Policy);
                return;
            }
        }
        catch (Exception) { /* A missing optional image is an ordinary 404. */ }
        e.Response = env.CreateWebResourceResponse(null, 404, "Not Found", "Cache-Control: no-store");
    }

    string Python()
    {
        var candidates = new List<string> { Path.Combine(root, ".venv", "Scripts", "python.exe"), @"C:\Python314\python.exe" };
        foreach (var dir in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
        {
            var folder = dir.Trim('"', ' ');
            if (Path.IsPathRooted(folder)) candidates.Add(Path.Combine(folder, "python.exe"));
        }
        return candidates.Find(File.Exists);
    }

    string Workspace()
    {
        // A terminal launch inherits its project. A shortcut often starts in
        // System32 or beside the executable, which are both poor project roots.
        try
        {
            string cwd = Directory.GetCurrentDirectory();
            var comparison = StringComparison.OrdinalIgnoreCase;
            if (Directory.Exists(cwd) && !string.Equals(cwd, Environment.SystemDirectory, comparison) &&
                !string.Equals(cwd, Path.Combine(root, "bin"), comparison))
                return cwd;
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        return root;
    }

    bool StartBridge()
    {
        try
        {
            string python = Python();
            if (python == null) return false;
            var info = new ProcessStartInfo(python, "-B -X utf8 -u \"" + Path.Combine(root, "jinja_desktop.py") + "\" --bridge") {
                WorkingDirectory = Workspace(), UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = new UTF8Encoding(false), StandardErrorEncoding = new UTF8Encoding(false)
            };
            bridge = new Process { StartInfo = info };
            bridge.OutputDataReceived += (s, e) => {
                if (e.Data == null) Ui(delegate { Fail(12, "The desktop bridge stopped. Check Python dependencies, then reopen Jinja."); });
                else Ui(delegate { Deliver(e.Data); });
            };
            bridge.ErrorDataReceived += delegate { }; // Drain; never persist or display backend diagnostics.
            if (!bridge.Start()) return false;
            bridge.BeginOutputReadLine();
            bridge.BeginErrorReadLine();
            var writer = new Thread(WriteRequests) { IsBackground = true };
            writer.Start();
            return true;
        }
        catch { return false; }
    }

    void ReceiveMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (closing || failed || !IsMain(e.Source)) return;
        var json = e.WebMessageAsJson;
        if (json.Length > 4 * 1024 * 1024 || !json.StartsWith("{") ||
            json.IndexOfAny(new[] { '\n', '\r' }) >= 0 || !requests.TryAdd(json))
            Fail(14, "The local request could not be queued. Reopen Jinja and try a smaller request.");
        else sent = true;
    }

    void WriteRequests()
    {
        try
        {
            using (var input = new StreamWriter(bridge.StandardInput.BaseStream, new UTF8Encoding(false)))
            {
                input.AutoFlush = true;
                input.NewLine = "\n";
                foreach (var request in requests.GetConsumingEnumerable())
                {
                    if (closing) break;
                    input.WriteLine(request);
                }
            }
        }
        catch { Ui(delegate { Fail(12, "Communication with the desktop bridge stopped. Reopen Jinja."); }); }
    }

    void Ui(Action action)
    {
        if (closing) return;
        try { BeginInvoke(action); } catch (InvalidOperationException) { }
    }

    void Deliver(string json)
    {
        if (closing || failed || !IsMain(view.CoreWebView2.Source) || !json.StartsWith("{")) return;
        try
        {
            view.CoreWebView2.PostWebMessageAsJson(json);
            received = sent;
            CaptureWhenReady();
        }
        catch { Fail(14, "The desktop bridge returned an unexpected message. Check that the app and bridge versions match."); }
    }

    async void CaptureWhenReady()
    {
        if (capture == null || !loaded || !received || takingPicture || closing || failed) return;
        takingPicture = true;
        try
        {
            await Task.Delay(1000);
            if (closing) return;
            string visible = await view.CoreWebView2.ExecuteScriptAsync("Boolean(document.body && document.body.innerText.trim().length)");
            if (visible != "true") { Fail(13, "No rendered content."); return; }
            using (var output = new MemoryStream())
            {
                await view.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, output);
                if (output.Length < 1024) throw new IOException();
                File.WriteAllBytes(capture, output.ToArray());
            }
            result = 0;
            Close();
        }
        catch { Fail(16, "Could not capture the local window."); }
    }

    void Fail(int code, string message)
    {
        if (closing || failed) return;
        failed = true;
        result = code;
        if (capture != null) { Close(); return; }
        view.Visible = false;
        var notice = new Label { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter,
            ForeColor = Color.FromArgb(34, 43, 63), Font = new Font("Segoe UI", 12),
            Text = "Jinja could not connect\r\n\r\n" + message };
        Controls.Add(notice);
        notice.BringToFront();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        closing = true;
        watchdog.Stop();
        requests.CompleteAdding(); // Closing stdin is the bridge's shutdown signal.
        if (bridge != null)
        {
            try { bridge.WaitForExit(1200); } catch (InvalidOperationException) { }
            bridge.Dispose();
        }
        base.OnFormClosing(e);
    }
}
