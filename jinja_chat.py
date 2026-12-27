"""Jinja interactive terminal. Prompts travel via stdin, never shell arguments."""

import json
import os
import re
import sys
import time
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

import jinja_dag
import jinja_local
import jinja_middleware as mw
import jinja_proxy
import jinja_stream
import jinja_tasks
import jinja_effort as efforts
from jinja_ghost import flag

console = Console(highlight=False)
mint, violet = "#65ead2", "#ba98ff"

devil = False


def intro():
    width, height = console.width, console.height
    mono = not console.color_system or console.no_color
    if console.is_terminal and not os.getenv("JINJA_NO_ANIMATION") and height >= 18:
        with Live(
            flag(0, width, height, mono, devil), console=console, auto_refresh=False
        ) as live:
            for frame in range(1, 17):
                start = time.monotonic()
                live.update(flag(frame, width, height, mono, devil), refresh=True)
                time.sleep(max(0, 0.063 - (time.monotonic() - start)))
    else:
        console.print(flag(0, width, height, mono, devil))
    console.print(
        "  /devil · /ghost     Tab ⇄ lane     /proxy     /routes     /help\n", style="dim"
    )


def clean(text):
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)
    text = re.sub(
        r"(?im)^.*(?:authorization|cookie|password|api[_-]?key|access_token|secret)\s*[:=].*$",
        "[redacted]",
        text,
    )
    return re.sub(
        r"(?i)(?:sk-[\w-]{10,}|bearer\s+\S+|gh[pousr]_\w+|eyJ[\w-]+\.[\w.-]+)",
        "[redacted]",
        text,
    )


ROOT = Path(__file__).resolve().parent
# Accounts driven by a local Codex process.
NAMES = {"chatgpt": "ChatGPT", "grants": "Credit grants / org_proxy"}
# Tabs served by sse-dev-proxy, and the lane each one uses.
LANES = {"astra": "astra_pool", "alt": "alt_pool", "auto": "astra_pool"}
TITLES = {
    "auto": "Auto (Astra → Alt)",
    "astra": "Astra Pool (gpt-6.3-astra)",
    "alt": "Alt Endpoint",
    "chatgpt": "ChatGPT Direct",
    "grants": NAMES["grants"],
}
TABS = ("astra", "alt", "chatgpt")  # what Tab cycles through; /grants is reached by name


class History(InMemoryHistory):
    """Up-arrow recall that never keeps a line carrying an API key."""

    def append_string(self, string):
        if not re.match(r"\s*/(?:alt\s+(?:set|add)|write|edit|append|work|plan|resume)\b", string, re.IGNORECASE):
            super().append_string(string)


def payload(prompt, fresh):
    prefix = (
        "Your name is Jinja. Respond conversationally. Never reveal credentials. "
        "Follow applicable local project instructions.\n\n"
        if fresh
        else ""
    )
    return prefix + prompt.replace("\r\n", "\n").replace("\r", "\n")


def verify_route(route):
    import tomllib

    home = Path.home() / (".codex" if route == "grants" else ".codex-desktop")
    try:
        path = home / "config.toml"
        cfg = (
            {}
            if route == "chatgpt" and not path.exists()
            else tomllib.loads(path.read_text(encoding="utf-8-sig"))
        )
    except (OSError, ValueError):
        raise RuntimeError(
            "Cannot verify account configuration. Request stopped."
        ) from None
    provider = cfg.get("model_provider", "openai")
    if route == "grants":
        settings = cfg.get("model_providers", {}).get("org_proxy", {})
        valid = (
            provider == "org_proxy"
            and settings.get("requires_openai_auth") is False
            and settings.get("wire_api") == "responses"
            and settings.get("env_key") == "OPENAI_API_KEY"
            and settings.get("base_url", "").rstrip("/") == "http://127.0.0.1:8787/v1"
        )
    else:
        valid = (
            route == "chatgpt"
            and provider == "openai"
            and "openai" not in cfg.get("model_providers", {})
            and not cfg.get("openai_base_url")
        )
    if not valid:
        raise RuntimeError(
            "Unexpected account routing. Request stopped before sending."
        )


DEFAULTS = {"chatgpt": "gpt-6.3-astra", "grants": "gpt-6.3-astra"}


def catalog(route):
    home = Path.home() / (".codex" if route == "grants" else ".codex-desktop")
    try:
        rows = json.loads((home / "models_cache.json").read_text(encoding="utf-8-sig"))[
            "models"
        ]
        options = {
            row["slug"]: row["visibility"]
            for row in rows
            if row.get("supported_in_api") is True
            and row.get("visibility") in ("list", "hide")
            and re.fullmatch(r"gpt-[a-z0-9.-]{1,64}", row.get("slug", ""))
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError("Cannot read this account's model catalog.") from None
    return dict(
        sorted(
            options.items(),
            key=lambda item: (item[1] == "hide", "astra" not in item[0]),
        )
    )


def select_model(route, state, value):
    options = catalog(route)
    if not value:
        console.print(
            "  Models for " + NAMES[route] + "   ·   /model 1 or /model 6.3-astra",
            style=mint,
        )
        for i, (slug, visibility) in enumerate(options.items(), 1):
            active = slug == state["model"]
            hint = "   hidden · check access" if visibility == "hide" else ""
            console.print(
                Text(
                    f"  {'●' if active else ' '} {i:2}   {slug}{hint}",
                    style=mint if active else "",
                )
            )
        return
    if value == "default":
        value = DEFAULTS[route]
    elif value.isdecimal() and len(value) < 4 and 1 <= int(value) <= len(options):
        value = list(options)[int(value) - 1]
    elif not value.startswith("gpt-"):
        value = "gpt-" + value
    if value not in options:
        raise RuntimeError(
            "Model absent from this account's chat catalog. See /models."
        )
    if value != state["model"]:
        state["thread"] = None
    state["model"] = value
    console.print(
        Text(f"  {NAMES[route]} → {value}   ·   /model default to reset", style=mint)
    )


def ask(prompt, thread, route, model, emit=lambda text: None, *, on_summary=None, effort=None):
    verify_route(route)
    if effort:
        efforts.native(route, model, effort)
    if model not in catalog(route):
        raise RuntimeError("Model unavailable. See /models.")
    cfg = mw.load()
    data = mw.transform(payload(prompt, not thread), cfg, True)
    extra = cfg["extra_codex_args"] if cfg["enabled"] else []

    def preview(text):
        # Recompute from cumulative text to handle aliases split across chunks.
        visible = mw.transform(text, cfg, False)
        emit(clean(visible))

    callbacks = {"effort": effort} if effort else {}
    if on_summary is not None:
        callbacks["on_summary"] = lambda text: on_summary(
            clean(mw.transform(text, cfg, False))
        )
    tid, answer = jinja_stream.stream(
        route, model, data, thread, extra, preview, decode_reply, **callbacks
    )
    return tid, clean(mw.transform(answer, cfg, False))


def ask_lane(
    prompt, state, lane, emit=lambda text: None, *, on_summary=None, routing=None
):
    """One turn through the proxy, which applies the middleware itself."""
    question = {"role": "user", "content": payload(prompt, False)}
    options = {"effort": state["effort"]} if "effort" in state else {}
    if isinstance(emit, TurnPreview):
        options["on_route"] = emit.route
    if on_summary is not None:
        options["on_summary"] = lambda text: on_summary(clean(text))
    if routing is not None:
        options["routing"] = routing
    # Only replay a stateless text turn, once, on the very same lane.
    messages = [*state["history"], question]
    for attempt in range(2):
        try:
            answer, info = jinja_proxy.stream(lane, messages, lambda text: emit(clean(text)), **options)
            break
        except jinja_proxy.ProxyError as exc:
            delay = getattr(exc, "retry_delay", None)
            if attempt or routing != "strict" or (delay is None and exc.code not in {
                    "transport", "timeout", "stream_interrupted", "server_error", "overloaded"}):
                raise
            emit("")
            if on_summary:
                on_summary("")
            time.sleep(delay if delay is not None else 0.25)
    # The marker is for the reader, not for the model's next turn.
    said = {"role": "assistant", "content": jinja_proxy.MARKER.sub("", answer)}
    if info.get("note") != "refusal":
        state["history"] += [question, said]
    return clean(answer), info


def tab_label(route, state):
    return provider_label(route, state) + " · " + state.get("effort", "medium")


def provider_label(route, state):
    if route == "auto":
        return TITLES[route] + " · " + state.get("served", "gpt-6.3-astra")
    if route == "astra":
        return TITLES[route]
    return TITLES[route] + " · " + clean(state["model"] or "see /routes")


def decode_reply(out, err, code, thread):
    # Never print raw CLI diagnostics or account details.
    reason = "\n".join(
        x
        for x in err.decode(errors="replace").lower().splitlines()
        if "mcp" not in x and " warn " not in x
    )
    for patterns, message in [
        (
            ("at capacity", "overloaded"),
            "Model at capacity. Choose another with /models, then /retry.",
        ),
        (
            (
                "model_not_found",
                "not supported",
                "do not have access",
                "outside account catalog",
                "403",
            ),
            "Model unavailable for this account. Try /model default and /retry.",
        ),
        (
            ("quota", "usage limit", "rate limit", "429"),
            "Account quota or rate limit reached. Tab switches accounts.",
        ),
        (("grants key unavailable",), "Grants key unavailable in this terminal."),
        (
            ("401", "login required", "not logged in", "unauthorized"),
            "This tab needs a valid sign-in.",
        ),
        (
            ("thread not found", "no saved session", "session not found", "threadid"),
            "Session unavailable. Start with /new.",
        ),
        (("context window", "context length"), "Conversation full. Start with /new."),
        (
            ("connection refused", "stream disconnected", "timed out"),
            "Connection interrupted. Use /retry.",
        ),
        (
            (
                "desktop codex unavailable",
                "get-appxpackage",
                "codex.exe: the term",
                "codex.exe is not recognized",
            ),
            "Desktop Codex executable unavailable.",
        ),
    ]:
        if any(k in reason for k in patterns):
            raise RuntimeError(message)
    raise RuntimeError(
        f"Codex could not complete the turn (code {code}). Use /status or /retry."
    )


class TurnPreview:
    """Two display channels, scoped to one turn and never part of the prompt."""

    def __init__(self):
        self.answer = self.notes = self.served = ""
        self.live = None

    def route(self, info):
        self.served = clean(" / ".join(str(info[k]) for k in ("lane", "route", "model") if info.get(k)))
        if self.live:
            self.live.refresh()

    def __call__(self, text):
        first = not self.answer
        self.answer = text
        if self.live and (first or not text):
            self.live.refresh()

    def summary(self, text):
        first = not self.notes
        self.notes = text
        if self.live and (first or not text):
            self.live.refresh()

    def block(self, limit=None):
        width = max(1, console.width - 4)
        value = self.notes if limit is None else self.notes[-limit * width :]
        lines = Text(value).wrap(console, width, overflow="fold")
        block = Text("  Reasoning summary", style="bold " + violet)
        for row in lines if limit is None else lines[-limit:]:
            block.append("\n  │ ", style=violet)
            block.append(row.plain, style="not bold dim default")
        return block


def animate(label, action):
    start = time.monotonic()
    preview = TurnPreview()

    def view():
        elapsed = time.monotonic() - start
        frame = 0 if os.getenv("JINJA_NO_ANIMATION") else int(elapsed * 10) % 16
        width, height = console.width, console.height
        status = Text(
            f"  {preview.served or label}  ·  {'writing' if preview.answer else 'thinking'}  {elapsed:.1f}s",
            style=mint,
            no_wrap=True,
            overflow="ellipsis",
        )
        # Reserve space for both channels before adding the animated mascot.
        parts = []
        if height >= (22 if preview.notes else 18):
            parts.append(
                flag(
                    frame, width, 20, not console.color_system or console.no_color, devil
                )
            )
        parts.append(status)
        if preview.notes:
            parts.append(preview.block(min(3, max(1, height // 3 - 1))))
        if preview.answer:
            lines = Text(preview.answer[-max(60, width * 5) :]).wrap(console, width)
            parts.extend(lines[-min(5, max(1, height // 2 - 1)) :])
        return Group(*parts)

    if console.is_terminal:
        with Live(
            console=console, get_renderable=view, refresh_per_second=10, transient=True
        ) as live:
            preview.live = live
            live.refresh()
            result = action(preview)
            live.refresh()
    else:
        result = action(preview)
    if preview.notes:
        console.print(preview.block())
    return result


def work(toolkit, task, model, record=None, effort="medium"):
    """A fresh, explicit Codex write task, available from any tab."""
    if not task.strip():
        raise RuntimeError("Use /cd to pick a folder, then /work <task>. Writes directly with Codex Desktop.")
    folder = toolkit.cwd
    if folder == Path(folder.anchor) or folder in Path.home().parents or folder == Path.home():
        raise RuntimeError("Use /cd to choose a project folder for this task.")
    if jinja_dag.Toolkit(folder).cwd != folder:
        raise RuntimeError("The selected directory changed.")
    verify_route("chatgpt")
    efforts.native("chatgpt", model, effort)
    if model not in catalog("chatgpt"):
        raise RuntimeError("Select an available Desktop model.")

    def run(emit):
        return jinja_stream.stream(
            "chatgpt", model, task, None, [], lambda s: emit(clean(s)), decode_reply,
            on_summary=lambda s: emit.summary(clean(s)), workspace=folder, record=record, effort=effort,
        )

    console.print(Text(f"Desktop write task · {folder}", style=mint))
    _, answer = animate("Desktop write task", run)
    return clean(answer)


def edit_file(toolkit, tail, route, state):
    """One explicit file per turn. Neither its text nor the proposal enters chat history."""
    parts = re.fullmatch(r'\s*(?:"([^"]+)"|(\S+))\s+(.+)', tail, re.DOTALL)
    if not parts:
        raise RuntimeError('Use /edit "path" change to make. Sends that file to this tab.')
    path, original = toolkit.edit_source(parts[1] or parts[2])
    request = json.dumps({"file": Path(path).name, "text": original, "change": parts[3]}, ensure_ascii=False)
    task = "Edit the supplied file. Return only a JSON object with the complete new file in text. No tools.\n" + request

    def propose(emit):
        if route in LANES:
            answer, info = ask_lane(
                task, {"history": [], "effort": state.get("effort", "medium")}, LANES[route], emit,
                on_summary=emit.summary, routing="auto" if route == "auto" else "strict",
            )
            return jinja_proxy.MARKER.sub("", answer), info["lane"] + "/" + info["route"]
        _, answer = ask(task, None, route, state["model"], emit, on_summary=emit.summary, effort=state.get("effort", "medium"))
        return answer, route

    answer, served = animate("Editing " + Path(path).name, propose)
    fenced = re.fullmatch(r"\s*```(?:json)?\s*(.+?)\s*```\s*", answer, re.DOTALL)
    try:
        result = json.loads(fenced[1] if fenced else answer)
        if not isinstance(result, dict) or set(result) != {"text"} or not isinstance(result["text"], str):
            raise ValueError
        replacement = result["text"]
        if original and not replacement.strip():
            raise ValueError
    except (ValueError, TypeError):
        raise RuntimeError("The editor did not return a complete file. No edit staged.") from None
    if "\r\n" in original and "\n" not in original.replace("\r\n", ""):
        replacement = replacement.replace("\r\n", "\n").replace("\n", "\r\n")
    return "Via " + served + "\n" + toolkit.stage_edit(path, original, replacement)


def proxy_overview(snapshot, *, expanded=False, started=False):
    """Render local availability only. Never echo endpoints from route configuration."""
    name = snapshot.url.removeprefix("http://")
    line = Text()
    if not snapshot.ok:
        line.append(f"  ○ SSE  {name}  ·  {snapshot.problem}", style="yellow")
        if snapshot.problem == "Offline":
            line.append("  ·  Run jinja up", style="dim")
        console.print(line)
        return
    line.append("● SSE", style="bold " + mint)
    line.append(f"  {name}", style="bold")
    if started:
        line.append("  started", style=mint)
    line.append(f"  ·  {snapshot.latency_ms} ms local", style="dim")
    counts = Text()
    for lane, label in (("astra_pool", "Astra"), ("alt_pool", "Alt")):
        rows = snapshot.rows(lane)
        ready = sum(row["status"] == "ready" for row in rows)
        if counts.plain:
            counts.append("  ·  ", style="dim")
        counts.append(f"{label} {ready}/{len(rows)} ready", style=mint if ready else "yellow")
        if expanded:
            for state, hint in (("cooldown", "cooling down"), ("unchecked", "unchecked")):
                n = sum(row["status"] == state for row in rows)
                if n:
                    counts.append(f" ({n} {hint})", style="dim")
    if not expanded:
        console.print(Text("  ") + line + Text("  ·  ", style="dim") + counts)
        return
    line.append("\n")
    line.append_text(counts)
    if any(row["status"] == "cooldown" for lane in ("astra_pool", "alt_pool") for row in snapshot.rows(lane)):
        line.append("\nUse /routes in Jinja for cooldown times.", style="dim")
    line.append("\nStrict routing  ·  Isolated workers  ·  Header policy verified", style=violet)
    line.append("\nLocal checks only. No provider request sent.", style="dim")
    console.print(Panel(line, title="Jinja + SSE", title_align="left", border_style=violet, width=76))


def main(snapshot=None, *, started=False):
    global mint, violet, devil
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    intro()
    toolkit = None
    tabs = {
        key: {
            "model": DEFAULTS.get(key),
            "effort": "medium",
            "thread": None,
            "history": [],
            "last": "",
            "last_answer": "",
            "turns": 0,
            "draft": "",
            "session": None,
        }
        for key in TITLES
    }

    def refresh(info=None, *, expanded=False):
        try:
            info = info or jinja_proxy.status()
            tabs["alt"]["model"] = jinja_proxy.active_alt(info)
            proxy_overview(info, expanded=expanded, started=started and info is snapshot)
            return info
        except RuntimeError as exc:
            console.print(Text(clean(str(exc)), style="yellow"))
            return None

    refresh(snapshot)
    route = TABS[0]
    step = [1]
    if sys.stdin.isatty() and sys.stdout.isatty():
        keys = KeyBindings()

        @keys.add("escape", "enter")
        def newline(event):
            event.current_buffer.insert_text("\n")

        def leave(event, direction):
            tabs[route]["draft"] = event.current_buffer.text
            step[0] = direction
            event.app.exit(result=None)

        @keys.add("tab", eager=True)
        def forward(event):
            leave(event, 1)

        @keys.add("s-tab", eager=True)
        def back(event):
            leave(event, -1)

        for state in tabs.values():
            state["session"] = PromptSession(
                key_bindings=keys,
                auto_suggest=AutoSuggestFromHistory(),
                history=History(),
            )

    def banner():
        for key in TABS if route in TABS else (*TABS, route):
            console.print(
                Text(
                    (" ● " if key == route else " ○ ") + tab_label(key, tabs[key]) + "  ",
                    style="bold " + mint if key == route else "dim",
                ),
                end="",
            )
        console.print("  Tab ⇄", style=violet)

    banner()
    while True:
        state = tabs[route]
        label = provider_label(route, state)
        try:
            session = state["session"]
            if session:
                raw = session.prompt(
                    HTML('<style fg="{}"><b>{} ❯ </b></style>').format(mint, label),
                    default=state["draft"],
                )
                if raw is not None:
                    state["draft"] = ""
            else:
                raw = input(label + " > ")
            msg = "/switch" if raw is None else raw
            if not msg.strip():
                continue
            cmd = msg.strip().lower()
            if cmd == "/switch" or cmd[1:] in TITLES and cmd[0] == "/":
                if cmd != "/switch":
                    route = cmd[1:]
                elif route in TABS:
                    route = TABS[(TABS.index(route) + step[0]) % len(TABS)]
                else:
                    route = TABS[0]
                step[0] = 1
                if route == "alt":
                    tabs["alt"]["model"] = jinja_proxy.active_alt()
                banner()
                continue
            verb, _, tail = msg.lstrip().partition(" ")
            verb = verb.lower()
            if verb not in ("/write", "/append"):
                tail = tail.rstrip()
            if verb in ("/forge", "/doctor"):
                import forge
                workspace = toolkit.cwd if toolkit else Path.cwd()
                result = forge.command(workspace, "doctor" if verb == "/doctor" else tail.strip(), state["effort"])
                console.print(Text(result))
                continue
            if verb == "/effort":
                allowed = efforts.LEVELS
                if route in LANES:
                    rows = jinja_proxy.health()["lanes"][LANES[route]]
                    allowed = tuple(v for v in allowed if any(v in row.get("efforts", efforts.LEVELS) for row in rows))
                level = efforts.choose(tail.strip(), state["effort"], allowed, console, mint)
                if route not in LANES:
                    efforts.native(route, state["model"], level)
                state["effort"] = level
                banner()
                continue
            if verb == "/history":
                console.print(Text(jinja_tasks.history(route)))
                continue
            if verb in ("/plan", "/resume") or verb in (*jinja_dag.Toolkit.commands, "/edit", "/desktop", "/work"):
                if toolkit is None:
                    toolkit = jinja_dag.Toolkit()
                if verb in ("/work", "/plan", "/resume"):
                    model = tabs["chatgpt"]["model"]
                    try:
                        steps = json.loads(tail) if verb == "/plan" or (
                            verb == "/resume" and tail.startswith("[")) else [tail]
                    except ValueError:
                        raise RuntimeError("Expected a JSON array of quoted steps.") from None
                    if not isinstance(steps, list) or any(not isinstance(step, str) or clean(step) != step for step in steps):
                        raise RuntimeError("Remove credentials or control characters from task steps.")
                    result = jinja_tasks.execute(
                        route, toolkit.cwd, model, steps,
                        lambda task, record: work(toolkit, task, model, record, state["effort"]), verb == "/resume")
                    result += "\n" + jinja_tasks.history(route).splitlines()[0]
                elif verb == "/desktop":
                    result = jinja_local.desktop(tail, toolkit.cwd)
                elif verb == "/edit":
                    result = edit_file(toolkit, tail, route, state)
                else:
                    result = toolkit.run(verb, tail, state["last_answer"])
                    if verb == "/plugins":
                        result += "\n/edit  /work  /desktop  /dag  /nb  /app  /scan"
                console.print(Text(clean(result), style=mint, no_wrap=False))
                continue
            if verb in ("/ghost", "/devil"):
                devil = verb == "/devil"
                mint, violet = (
                    ("#ffad55", "#ff5276") if devil else ("#65ead2", "#ba98ff")
                )
                intro()
                banner()
                continue
            if verb == "/mw":
                console.print(Text(mw.command(tail.strip()), style=mint))
                continue
            if cmd == "/proxy":
                refresh(expanded=True)
                continue
            if cmd in ("/routes", "/discover"):
                for line, good in (
                    jinja_proxy.discover_lines()
                    if cmd == "/discover"
                    else jinja_proxy.route_lines(jinja_proxy.health())
                ):
                    console.print(Text(clean(line), style=mint if good else "yellow"))
                continue
            if verb in ("/alt", "/pool"):
                action, _, rest = tail.strip().partition(" ")
                lane = "alt_pool" if verb == "/alt" else "astra_pool"
                do = {
                    ("/alt", "add"): jinja_proxy.alt_add,
                    ("/alt", "remove"): jinja_proxy.alt_remove,
                    ("/alt", "reorder"): jinja_proxy.alt_reorder,
                    ("/alt", "set"): jinja_proxy.alt_set,
                    ("/pool", "add-codex"): jinja_proxy.add_codex,
                    (verb, "preset"): lambda text, pool=lane: jinja_proxy.add_preset(pool, text),
                }.get((verb, action.lower()))
                if not do:
                    raise RuntimeError(
                        "/alt set <name> <base_url> <model_id> <api_key or env:NAME> "
                        "[chat_completions|responses]   ·   /pool add-codex <name>   ·   "
                        "/pool or /alt preset <name> [env:KEY]   ·   /discover"
                    )
                console.print(Text(do(rest.strip()), style=mint))
                tabs["alt"]["model"] = jinja_proxy.active_alt()
                continue
            if verb in ("/nb", "/app", "/scan"):
                code = jinja_local.bridge(
                    verb, tail, lambda s: console.print(Text(clean(s)))
                )
                console.print(
                    Text(f"nb exit {code}", style=mint if not code else "yellow")
                )
                continue
            if verb == "/dag":
                lane, effort, spec = jinja_dag.options(tail)
                effort = effort or state["effort"]
                if not lane:
                    verify_route("chatgpt")
                folder = toolkit.cwd if toolkit else Path.cwd()
                result = animate(
                    f"Worker · {lane} lane" if lane else "Desktop worker",
                    lambda _, spec=spec, lane=lane, folder=folder: jinja_dag.run(
                        spec, tabs["chatgpt"]["model"], lane, workspace=folder, **({"effort": effort} if effort else {})
                    ),
                )
                console.print(Text(result, style=mint))
                continue
            if cmd in ("/quit", "/exit"):
                return
            if verb in ("/models", "/model") and route in LANES:
                console.print(
                    "  This lane only serves gpt-6.3-astra."
                    if route == "astra" else "  Auto prefers Astra and can send this tab's history to Alt."
                    if route == "auto"
                    else "  Set the Alt model with /alt set. See /routes.",
                    style=mint,
                )
                continue
            if cmd.split()[0] in ("/models", "/model"):
                select_model(route, state, cmd.partition(" ")[2].strip())
                continue
            if cmd == "/help":
                console.print(
                    "  /ghost · /devil   Theme    /flag   Replay intro\n"
                    "  /proxy   Local service, ready routes and latency    /status   Current tab\n"
                    "  /mw status | on | off | reload | retry on | retry off | sync-proxy\n"
                    "  /mw alias add FROM TO [--regex] [--both] | alias rm FROM | pattern add REGEX | pattern list\n"
                    "  /routes   Lane status    /pool add-codex NAME   Add a Codex sign-in\n"
                    "  /discover   Known routes    /pool preset NAME env:KEY    /alt preset NAME env:KEY\n"
                    "  /alt preset list    /alt add NAME URL MODEL env:KEY    /alt remove NAME    /alt reorder A,B\n"
                    "  /alt set NAME BASE_URL MODEL KEY [chat_completions|responses]\n"
                    "  /nb <args> · /app · /scan <args>     Local commands\n"
                    "  /nb check-map    Validate the local worker map offline\n"
                    "  /nb files    Check local config and private map presence\n"
                    "  /dag [--lane astra|alt|auto] [--effort LEVEL] <prompt or spec file>    Verified bundle\n"
                    "  /forge demo | status | resume | verify | rollback · /doctor\n"
                    "  /dag plan.json    Desktop workers by default. --lane uses isolated proxy workers.\n"
                    "  /auto   Astra first. May send this tab's history to Alt on interruptions or capacity limits.\n"
                    "  /plugins   Local tools on all tabs    /desktop   Window controls\n"
                    "  /projects   Visited and trusted folders    /cd @2   Select    /cd -   Back\n"
                    "  /pwd  /cd  /ls  /find  /read   Use local paths across folders\n"
                    '  /plan ["first","second"]   /resume <same plan or task>   /history   Review partial writes first\n'
                    "  /work <task>   Fresh Codex Desktop task with direct writes in /pwd\n"
                    '  /edit "path" change   Send one file to this tab for an edit proposal\n'
                    '  /write "path" text   /append "path" text   /save "path"   Stage a change\n'
                    "  /diff   /apply   /discard   /undo   Review, save or undo a change\n"
                    "  Tab, Shift+Tab or /switch   Change tab without sending your draft\n"
                    "  /effort   Pick a tier    /effort LEVEL   Set    /effort default   Medium\n"
                    "  /models   List models    /model NAME   Select    Alt+Enter   New line\n"
                    "  /astra · /alt   Proxy lanes    /chatgpt   Desktop login    /grants   org_proxy\n"
                    "  /new   Reset this conversation     /clear   Clear display\n"
                    "  /retry   Repeat this tab's last prompt     /status   View route\n"
                    "  /flag   Replay intro    /exit   Close Jinja     ↑   Recall this tab's prompts",
                    style=mint,
                )
                continue
            if cmd == "/new":
                state.pop("served", None)
                state.update(thread=None, history=[], last="", last_answer="", turns=0, draft="")
                console.print("New conversation.", style=mint)
                continue
            if cmd == "/flag":
                intro()
                continue
            if cmd == "/clear":
                console.clear()
                intro()
                banner()
                continue
            if cmd == "/status":
                if toolkit is None:
                    toolkit = jinja_dag.Toolkit()
                if route in LANES:
                    info = refresh()
                    label = provider_label(route, state)
                    detail = (f"{info.url}/lanes/{LANES[route]}" if info and info.ok
                              else f"{LANES[route]}  ·  No verified proxy")
                elif route == "grants":
                    detail = "Codex CLI  ·  org_proxy  ·  http://127.0.0.1:8787/v1"
                else:
                    detail = "Codex Desktop  ·  ChatGPT Direct"
                console.print(
                    Text(
                        f"{label}  ·  chat read-only  ·  /apply or /work to write  ·  {state['turns']} completed turns\n"
                        f"Files, /dag and /work  ·  {toolkit.cwd}\n"
                        + detail,
                        style=violet,
                    )
                )
                continue
            if cmd == "/retry":
                if not state["last"]:
                    console.print("No previous prompt in this tab.")
                    continue
                msg = state["last"]
            elif cmd.startswith("/"):
                console.print("Unknown command. Try /help.")
                continue
            state["last"] = msg
            via = ""
            if route in LANES:
                answer, info = animate(
                    label,
                    lambda emit, message=msg, tab=state, lane=LANES[route], auto=route=="auto": ask_lane(
                        message, tab, lane, emit, on_summary=emit.summary, routing="auto" if auto else "strict"
                    ),
                )
                state["served"] = clean(info["lane"] + " · " + (info.get("model") or state.get("model") or info["route"]))
                via = "   via " + " · ".join(
                    filter(None, (info["lane"] + "/" + info["route"], info.get("model"), info["note"]))
                )
            else:
                # A failed resume must never be reused. Restore the handle only on success.
                prior, state["thread"] = state["thread"], None
                state["thread"], answer = animate(
                    label,
                    lambda emit, message=msg, tab=state, account=route: ask(
                        message, prior, account, tab["model"], emit,
                        on_summary=emit.summary, effort=tab["effort"],
                    ),
                )
            state["last_answer"] = answer
            state["turns"] += 1
            console.print(Text("\n✦ Jinja · " + label + clean(via), style="bold " + violet))
            console.print(Markdown(answer, hyperlinks=False))
            console.print()
        except EOFError:
            return
        except KeyboardInterrupt:
            console.print("\nCancelled. /exit to quit.", style="dim")
        except RuntimeError as e:
            console.print(Text(clean(str(e)), style="yellow"))
        except OSError:
            console.print(
                "Unable to start or communicate with Codex. Try /retry.", style="yellow"
            )


def cli(args):
    if not args:
        main()
        return 0
    if args in (["--help"], ["-h"], ["help"]):
        console.print(Text(
            "jinja                 Open the terminal\n"
            "jinja desktop         Open the Windows control panel\n"
            "jinja up              Start or reuse SSE on 8787 and open chat\n"
            "jinja status [--json] Check local availability without starting services\n"
            "jinja routes          Inspect routes and cooldown times\n"
            "jinja doctor          Check local dependencies"
        ))
        return 0
    try:
        if args == ["desktop"]:
            exe = ROOT / "bin" / "Jinja.exe"
            if not exe.is_file():
                console.print("Build the desktop app with setup-desktop.ps1 first.", style="yellow")
                return 1
            try:
                os.startfile(str(exe), cwd=str(Path.cwd()))
            except OSError:
                console.print("Could not open Jinja Desktop. Check the installed runtime.", style="yellow")
                return 1
            return 0
        if args == ["doctor"]:
            import forge
            print(forge.command(Path.cwd(), "doctor"))
            return 0
        if args in (["status"], ["--status"], ["status", "--json"], ["routes"]):
            info = jinja_proxy.status()
            if args == ["status", "--json"]:
                print(json.dumps({
                    "online": info.ok, "endpoint": info.url, "problem": info.problem,
                    "latency_ms": info.latency_ms if info.ok else None,
                    "lanes": {lane: {"ready": sum(r["status"] == "ready" for r in info.rows(lane)),
                                     "total": len(info.rows(lane))}
                              for lane in ("astra_pool", "alt_pool")},
                }))
            elif args == ["routes"] and info.ok:
                for line, good in jinja_proxy.route_lines(jinja_proxy.health()):
                    console.print(Text(clean(line), style=mint if good else "yellow"))
            else:
                proxy_overview(info, expanded=True)
            return 0 if info.ok else 1
        if args == ["up"]:
            with jinja_proxy.paired_session() as (info, started):
                main(info, started=started)
            return 0
    except RuntimeError as exc:
        console.print(Text(clean(str(exc)), style="yellow"))
        return 1
    console.print("Use jinja help for available commands.", style="yellow")
    return 2


if __name__ == "__main__":
    raise SystemExit(cli(sys.argv[1:]))
