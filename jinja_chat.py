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
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.text import Text

import jinja_dag
import jinja_local
import jinja_middleware as mw
import jinja_stream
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
        "  /devil · /ghost     Tab ⇄ account     /models     /help\n", style="dim"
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
NAMES = {"chatgpt": "ChatGPT", "grants": "Credit grants / org_proxy"}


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
    state["model"] = value
    console.print(
        Text(f"  {NAMES[route]} → {value}   ·   /model default to reset", style=mint)
    )


def ask(prompt, thread, route, model, emit=lambda text: None):
    verify_route(route)
    if model not in catalog(route):
        raise RuntimeError("Model unavailable. See /models.")
    cfg = mw.load()
    data = mw.transform(payload(prompt, not thread), cfg, True)
    extra = cfg["extra_codex_args"] if cfg["enabled"] else []

    def preview(text):
        # Recompute from cumulative text to handle aliases split across chunks.
        visible = mw.transform(text, cfg, False)
        emit(clean(visible))

    tid, answer = jinja_stream.stream(
        route, model, data, thread, extra, preview, decode_reply
    )
    return tid, clean(mw.transform(answer, cfg, False))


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


def animate(label, action):
    start = time.monotonic()
    latest = [""]

    def view():
        elapsed = time.monotonic() - start
        frame = 0 if os.getenv("JINJA_NO_ANIMATION") else int(elapsed * 10) % 16
        width = console.width
        avatar = flag(
            frame,
            width,
            min(20, console.height),
            not console.color_system or console.no_color,
            devil,
        )
        status = Text(
            f"  {label}  ·  {'writing' if latest[0] else 'thinking'}  {elapsed:.1f}s",
            style=mint,
        )
        # Keep the mascot visible even during long answers.
        tail = "\n".join(latest[0][-max(60, (width - 2) * 5) :].splitlines()[-5:])
        return Group(avatar, status, Text(tail))

    def update(text):
        latest[0] = text

    if not console.is_terminal:
        return action(update)
    with Live(
        console=console, get_renderable=view, refresh_per_second=10, transient=True
    ) as live:

        def display(text):
            first = not latest[0]
            update(text)
            if first:
                live.refresh()

        return action(display)


def main():
    global mint, violet, devil
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    intro()
    tabs = {
        key: {
            "model": DEFAULTS[key],
            "thread": None,
            "last": "",
            "turns": 0,
            "draft": "",
            "session": None,
        }
        for key in NAMES
    }
    route = "chatgpt"
    if sys.stdin.isatty() and sys.stdout.isatty():
        keys = KeyBindings()

        @keys.add("escape", "enter")
        def newline(event):
            event.current_buffer.insert_text("\n")

        @keys.add("tab", eager=True)
        @keys.add("s-tab", eager=True)
        def switch(event):
            tabs[route]["draft"] = event.current_buffer.text
            event.app.exit(result=None)

        for state in tabs.values():
            state["session"] = PromptSession(
                key_bindings=keys, auto_suggest=AutoSuggestFromHistory()
            )

    def banner():
        for key, name in NAMES.items():
            console.print(
                Text(
                    (" ● " if key == route else " ○ ") + name + "  ",
                    style="bold " + mint if key == route else "dim",
                ),
                end="",
            )
        console.print("  Tab ⇄", style=violet)

    banner()
    while True:
        state = tabs[route]
        label = NAMES[route] + " · " + state["model"]
        try:
            session = state["session"]
            if session:
                raw = session.prompt(
                    HTML(f'<style fg="{mint}"><b>{label} ❯ </b></style>'),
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
            if cmd in ("/switch", "/chatgpt", "/grants"):
                route = (
                    ("grants" if route == "chatgpt" else "chatgpt")
                    if cmd == "/switch"
                    else cmd[1:]
                )
                banner()
                continue
            verb, _, tail = msg.strip().partition(" ")
            verb = verb.lower()
            if verb in ("/ghost", "/devil"):
                devil = verb == "/devil"
                mint, violet = (
                    ("#ffad55", "#ff5276") if devil else ("#65ead2", "#ba98ff")
                )
                intro()
                banner()
                continue
            if verb == "/mw":
                console.print(Text(mw.command(tail.strip().lower()), style=mint))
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
                verify_route("chatgpt")
                result = animate(
                    "Desktop worker",
                    lambda _, spec=tail, model=state["model"]: jinja_dag.run(
                        spec, model
                    ),
                )
                console.print(Text(result, style=mint))
                continue
            if cmd in ("/quit", "/exit"):
                return
            if cmd.split()[0] in ("/models", "/model"):
                select_model(route, state, cmd.partition(" ")[2].strip())
                continue
            if cmd == "/help":
                console.print(
                    "  /ghost · /devil   Theme    /flag   Replay intro\n"
                    "  /mw status | on | off | reload | sync-proxy\n"
                    "  /nb <args> · /app · /scan <args>     Local commands\n"
                    "  /dag <prompt or spec file>    Desktop worker, verified bundle\n"
                    "  /dag plan.json    Isolated workers for a dag-packer plan\n"
                    "  Tab or /switch   Change account without sending your draft\n"
                    "  /models   List models    /model NAME   Select    Alt+Enter   New line\n"
                    "  /chatgpt   Desktop login     /grants   org_proxy\n"
                    "  /new   Reset this conversation     /clear   Clear display\n"
                    "  /retry   Repeat this tab's last prompt     /status   View route\n"
                    "  /flag   Replay intro    /exit   Close Jinja     ↑   Recall this tab's prompts",
                    style=mint,
                )
                continue
            if cmd == "/new":
                state.update(thread=None, last="", turns=0, draft="")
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
                console.print(
                    Text(
                        f"{label}  ·  read-only  ·  {state['turns']} completed turns\n"
                        f"{ROOT}  ·  jinja_route.ps1",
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
            state["thread"], answer = animate(
                label,
                lambda emit, message=msg, tab=state, account=route: ask(
                    message, tab["thread"], account, tab["model"], emit
                ),
            )
            state["turns"] += 1
            console.print("\n✦ Jinja · " + label, style="bold " + violet)
            console.print(Markdown(answer, hyperlinks=False))
            console.print()
        except EOFError:
            return
        except KeyboardInterrupt:
            console.print("\nCancelled. /exit to quit.", style="dim")
        except RuntimeError as e:
            console.print(Text(str(e), style="yellow"))
        except OSError:
            console.print(
                "Unable to start or communicate with Codex. Try /retry.", style="yellow"
            )


if __name__ == "__main__":
    main()
