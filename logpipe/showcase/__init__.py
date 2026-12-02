"""``logpipe showcase``: a guided tour of the whole product on a generated web shop.

It starts the server, a log generator and a real ``logpipe-agent``, then walks act by act:
connect the agent, draft templates, review them (with a hand-written rule), train, explore,
inject an incident, add a new service. Each act says what to do in the UI and waits until it
has happened; pressing Enter lets the showcase do it instead. ``--auto`` runs every act itself.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import select
import shlex
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from ..ask.service import PlanStatus
from ..settings import get_settings
from .datadog import ShowcaseDatadog
from .generator import FILES, ShopGenerator

ROOT = Path("artifacts/showcase")
HOST = "shop-web-1"
# an analysis that won't change any more (logpipe then posts it to Datadog)
FINISHED = {PlanStatus.DONE, PlanStatus.FAILED, PlanStatus.REJECTED, PlanStatus.EXPIRED}
PG_RULE = (
    "%{timestamp:ts} UTC [%{integer:pid}] LOG: duration: %{number:duration_ms} ms "
    "statement: %{data:statement}"
)
B, D, G, Y, R = "\033[1m", "\033[2m", "\033[32m", "\033[33m", "\033[0m"


class Api:
    def __init__(self, base: str):
        self.base = base
        self.cookie = ""  # the admin session, after login()

    def __call__(self, path: str, body: dict | None = None, method: str | None = None):
        req = urllib.request.Request(
            self.base + path,
            method=method or ("POST" if body is not None else "GET"),
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", "Cookie": self.cookie},
        )
        with urllib.request.urlopen(req, timeout=30) as res:
            if set_cookie := res.headers.get("Set-Cookie"):
                self.cookie = set_cookie.split(";", 1)[0]
            return json.loads(res.read() or b"null")

    def login(self, password: str) -> None:
        self("/api/auth/login", {"password": password})


AGENT = "logpipe-showcase-agent"  # the agent's container name
IMAGE = "ghcr.io/katovu/logpipe-agent:latest"


def need_docker() -> None:
    if not shutil.which("docker"):
        raise SystemExit("the showcase's agent runs in Docker: install Docker first")


# The data volume of each service the showcase can start, as named in docker-compose.yaml.
VOLUMES = {"clickhouse": "clickhouse_data", "mongo": "mongo_data", "kafka": "kafka_data"}


def host_zone(localtime: str = "/etc/localtime") -> str | None:
    """This machine's IANA zone (e.g. Asia/Singapore), or None when it can't be told (Windows)."""
    if "/" in (tz := os.environ.get("TZ", "").lstrip(":")):
        return tz
    _, found, name = os.path.realpath(localtime).partition("zoneinfo/")
    return name if found and name else None


def fresh_volumes(services: list[str], run: Callable = subprocess.run) -> list[str]:
    """Stop ``services`` and delete their data volumes, so the showcase starts from nothing.

    Only the showcase does this; ``logpipe start`` keeps whatever the volumes hold."""
    need_docker()
    config = json.loads(
        run(
            # every profile: without it, volumes of profiled services (mongo) are left out
            ["docker", "compose", "--profile", "*", "config", "--format", "json"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    volumes = [config["volumes"][VOLUMES[s]]["name"] for s in services]
    print(f"{D}fresh start: removing the Docker volumes {', '.join(volumes)}{R}", flush=True)
    run(
        ["docker", "compose", "rm", "--stop", "--force", *services], check=True, capture_output=True
    )
    run(["docker", "volume", "rm", "--force", *volumes], check=True, capture_output=True)
    return volumes


def _fit(text: str, indent: int) -> str:
    """One terminal line: a long status that wrapped would break redrawing it in place."""
    width = shutil.get_terminal_size((100, 24)).columns - indent - 1
    return text if len(text) <= width else text[: max(width - 1, 10)] + "…"


class Tour:
    def __init__(self, api: Api, url: str, auto: bool):
        self.api, self.url, self.auto = api, url, auto
        self._live = ""  # the counter line currently drawn under the cursor (terminal only)
        self._live_at = 0.0
        self._opened = -1e9  # when the tour last opened a tab

    def act(self, n: int | str, title: str, lines: list[str]) -> None:
        print(f"\n{B}── Act {n}: {title} {'─' * max(0, 60 - len(title))}{R}")
        for line in lines:
            print(f"  {line}")

    def show(self, where: str) -> None:
        """Open ``where`` (a UI path, or a full link) in the browser, so you land on what to look at."""
        url = where if where.startswith("http") else f"{self.url}{where}"
        if not self.auto and not (where.startswith("/") and self._moved_tab(where)):
            _open_quietly(url)
            self._opened = time.monotonic()
        self.say(f"→ look here: {url}", B, 2)

    def _moved_tab(self, path: str) -> bool:
        """Move the UI tab that's open to ``path``; False when there is none (you closed it).
        A tab opened in the last two minutes may still be on the login page: it follows once in."""
        tabs = _ask(lambda: self.api("/api/ui/goto", {"path": path})["tabs"], 0)
        return tabs > 0 or time.monotonic() - self._opened < 120

    def say(self, text: str, style: str = D, indent: int = 4) -> None:
        """A line of output under the current act, wrapped to the terminal at spaces only, so a
        link is never cut or split (one longer than the line just runs on); clears a counter line first."""
        if self._live:
            print("\r\033[K", end="")
            self._live = ""
        width = shutil.get_terminal_size((100, 24)).columns - indent - 1
        lines = textwrap.wrap(text, width, break_long_words=False, break_on_hyphens=False)
        for line in lines or [""]:
            print(f"{' ' * indent}{style}{line}{R}", flush=True)

    def live(self, text: str) -> None:
        """A counter redrawn in place in a terminal; in a file, a line now and then."""
        if not text or text == self._live:
            return
        if sys.stdout.isatty():
            print(f"\r\033[K    {D}{_fit(text, 4)}{R}", end="", flush=True)
            self._live = text
        elif time.monotonic() - self._live_at >= 10:
            print(f"    {D}{text}{R}", flush=True)
            self._live_at = time.monotonic()

    def wait(
        self,
        what: str,
        done: Callable[[], bool],
        do: Callable[[], None] | None = None,
        timeout: float = 900,
        live: Callable[[], str] | None = None,
        steps: Callable[[], list[str]] | None = None,
        give_up: str = "",
        show: str | Callable[[], str] | None = None,
    ) -> None:
        """Until ``done()``; Enter (or --auto) runs ``do`` instead of waiting for the UI.
        ``live`` is a counter (lines collected, your review); ``steps`` gives the background
        job's new steps (LLM prompts, answers, epochs), each printed as it happens. When Enter does
        it for you, ``show`` (a UI path, or a function giving one) opens first, so you watch it
        happen there. With
        ``give_up``, a timeout prints it and the tour goes on instead of stopping. When ``do``
        is refused or its job fails, the reason is printed and Enter tries again."""
        hint = " (or press Enter and I'll do it)" if do else ""
        self.say(f"… waiting: {what}{hint}", Y, 2)
        _drop_typed_ahead()  # an Enter pressed earlier must not do this act for you
        did, shown, start = False, False, time.monotonic()

        def run_do() -> bool:
            nonlocal shown
            if show and not shown:  # open the page first: you watch it load, not a finished page
                shown = True
                self.show(_ask(show, "") if callable(show) else show)
            return self._try(do)

        if self.auto and do:
            did = run_do()
        while True:
            for line in _ask(steps, []) if steps else []:
                self.say(line)
                if do and " job failed: " in line:
                    did = False  # otherwise nothing can move the act on but the UI
                    if self.auto:
                        raise SystemExit(f"gave up: {line}")
                    self.say("press Enter to try again, or do it in the UI", Y, 2)
            if _ask(done, False):
                break
            if time.monotonic() - start > timeout:
                if not give_up:
                    raise SystemExit(f"gave up waiting: {what}")
                self.say(give_up, Y, 2)
                return
            if live:
                self.live(_ask(live, "server busy, still waiting"))
            if not did and do and _enter_pressed(1.0):
                self.say("(doing it for you)")
                did = run_do()
            elif did or not do:
                time.sleep(1.0)
        self.say(f"✓ {what}", G, 2)

    def _try(self, do: Callable[[], None]) -> bool:
        """``do()``; False (with the server's reason printed) when the server refused it."""
        try:
            do()
            return True
        except urllib.error.HTTPError as e:
            try:
                reason = json.loads(e.read() or b"null")["detail"]
            except (ValueError, TypeError, KeyError):
                reason = e.reason
            if self.auto:
                raise SystemExit(f"the server refused it: {reason}") from None
            self.say(f"the server refused it: {reason}; press Enter to try again", Y, 2)
            return False

    def pause(self, text: str = "press Enter for the next act") -> None:
        if self.auto:
            time.sleep(1)
            return
        self.say(text, D, 2)
        while not _enter_pressed(3600):
            pass


def _open_quietly(url: str) -> None:
    """The browser, with its own chatter ("Opening in existing browser session", Chromium's zygote
    errors) sent to /dev/null instead of the tour's output: it inherits our stdout and stderr."""
    import webbrowser

    sys.stdout.flush()
    sys.stderr.flush()
    saved, null = (os.dup(1), os.dup(2)), os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(null, 1)
        os.dup2(null, 2)
        with contextlib.suppress(webbrowser.Error):
            webbrowser.open(url)
    finally:
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        for fd in (*saved, null):
            os.close(fd)


def _ask(fn: Callable, fallback):
    """``fn()``, or ``fallback`` while the server is too busy to answer (it catches up)."""
    try:
        return fn()
    except (TimeoutError, urllib.error.URLError, ConnectionError):
        return fallback


def _drop_typed_ahead() -> None:
    if sys.stdin.isatty():
        import termios

        termios.tcflush(sys.stdin, termios.TCIFLUSH)


def _job_steps(api: Api, *kinds: str, follow: Tour | None = None) -> Callable[[], list[str]]:
    """New steps of the ``kinds`` jobs started from now on, as the Jobs page logs them. With
    ``follow``, the UI tab moves to each job on the Jobs page as it starts running."""
    old = {j["id"] for j in api("/api/jobs")["jobs"]}
    printed: dict[str, int] = {}
    followed: set[str] = set()

    def new() -> list[str]:
        out = []
        for j in sorted(api("/api/jobs")["jobs"], key=lambda j: j["created_at"]):
            if j["kind"] not in kinds or j["id"] in old:
                continue
            log = [m for _, m in j.get("log") or []]
            if j["id"] not in printed:
                out.append(f"{j['kind']} job started")
            if follow and j["status"] == "running" and j["id"] not in followed:
                followed.add(j["id"])  # jobs run one at a time: the tab follows the running one
                follow.show(f"/jobs?open={j['id']}")
            out += log[printed.get(j["id"], 0) :]
            if j["status"] == "failed":
                out.append(f"{j['kind']} job failed: {j.get('error')}")
                old.add(j["id"])
            printed[j["id"]] = len(log)
        return out

    return new


def _enter_pressed(seconds: float) -> bool:
    if not sys.stdin.isatty():
        time.sleep(seconds)
        return False
    ready, _, _ = select.select([sys.stdin], [], [], seconds)
    if ready:
        sys.stdin.readline()
        return True
    return False


def _interrupt(*_) -> None:
    raise KeyboardInterrupt


def run(
    port: int | None = None,
    auto: bool = False,
    ask: bool = True,
    datadog: bool = False,
    fresh_templates: bool = False,
) -> None:
    from ..start import (
        SAVED,
        _save,
        ask_setup,
        confirm,
        dataplane,
        dataplane_key,
        docker_up,
        load_env,
        plan,
        spawn,
    )

    load_env()
    # `kill` (SIGTERM) stops the server and agent too, like Ctrl+C.
    signal.signal(signal.SIGTERM, _interrupt)
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]  # progress shows up live, even in a file
    auto = auto or not sys.stdin.isatty()  # nobody to press Enter
    if ask and not auto:
        saved = json.loads(SAVED.read_text()) if SAVED.exists() else {}
        print(
            "The showcase runs `logpipe server`; pick its store, queue and LLM (Enter keeps the default)."
        )
        a = ask_setup(saved | ({"server_port": port} if port else {}), "server")
        _save(saved, a, saved.get("signed_in", []))
        dd_keys = get_settings().datadog
        if a.get("residency") == "client":
            datadog = False  # Datadog would copy the client's lines off it
        elif not datadog and dd_keys.api_key and dd_keys.app_key:
            datadog = confirm("Also show the Datadog integration (your DD_API_KEY org)?", False)
    else:
        a = {
            "mode": "server",
            "queue": "memory",
            "store": "memory",
            "llm_kind": "offline",
            "server_port": port or 8080,
        }
    a |= {"data_dir": str(ROOT / "server")}
    services, [cmd] = plan(a)
    client = dataplane(a)
    port = int(a["server_port"])
    dd = ShowcaseDatadog(HOST) if datadog else None
    if dd:
        cmd.append("--datadog")
    if services:
        fresh_volumes(services)
        docker_up(services)
    if client:
        dataplane_key()
    settings = get_settings()
    password = settings.server.admin_password or secrets.token_urlsafe(9)
    # The server runs as a child process: its settings travel as environment variables.
    env = os.environ | {"CLICKHOUSE_DB": "logpipe_showcase", "LOGPIPE_ADMIN_PASSWORD": password}
    if a.get("llm_kind") == "web":
        env["WEB_BROWSER"] = a["browser"]  # was the --browser flag
    if dd:
        env |= dd.env(f"http://localhost:{port}")

    # draft cache for fast run next time (since it always use log generator)
    cache = ROOT.parent / f"showcase-drafts-{a.get('llm_kind', 'offline')}.json"
    if fresh_templates:
        cache.unlink(missing_ok=True)
    if not client:  # the cache keeps sample lines on the server side
        env["LOGPIPE_DRAFT_CACHE"] = str(cache.resolve())
    env["LOGPIPE_UI_GOTO"] = "1"  # the tour moves your one UI tab; off on any other server
    shutil.rmtree(ROOT, ignore_errors=True)
    (ROOT / "logs").mkdir(parents=True)
    need_docker()
    url = f"http://localhost:{port}"
    api = Api(url)
    procs: list[subprocess.Popen] = []
    gen = ShopGenerator(ROOT / "logs", topology=True)
    try:
        if dd:
            dd.start()
        print(f"{D}$ logpipe {' '.join(cmd)}   (output in {ROOT / 'server.out'}){R}")
        procs.append(
            spawn(cmd, env, stdout=(ROOT / "server.out").open("w"), stderr=subprocess.STDOUT)
        )
        if client:
            print(
                f"{D}$ logpipe {' '.join(client)}   (the client's side; {ROOT / 'dataplane.out'}){R}"
            )
            procs.append(
                spawn(
                    client, env, stdout=(ROOT / "dataplane.out").open("w"), stderr=subprocess.STDOUT
                )
            )
        for _ in range(120):
            try:
                api("/api/auth/status")
                break
            except (urllib.error.URLError, ConnectionError):
                if procs[0].poll() is not None:
                    raise SystemExit(f"the server stopped; see {ROOT / 'server.out'}") from None
                time.sleep(0.5)
        api.login(password)
        # Shorter thresholds so the tour's new service is drafted within a minute or two.
        api("/api/settings", {"draft_lines": 200, "draft_after_minutes": 2}, "PUT")
        _tour(Tour(api, url, auto), gen, procs, password, dd)
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        # uv forwards Ctrl+C on top of the terminal's, so a second one would cut the cleanup short.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        subprocess.run(["docker", "rm", "-f", AGENT], check=False, capture_output=True)
        gen.stop()
        if dd:
            dd.cleanup()
        for p in reversed(procs):
            p.terminate()
        for p in procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


def _tour(
    t: Tour,
    gen: ShopGenerator,
    procs: list[subprocess.Popen],
    password: str,
    dd: ShowcaseDatadog | None = None,
) -> None:
    api, url = t.api, t.url
    lpa = ["docker", "exec", AGENT, "logpipe-agent"]

    def agent(*args: str) -> None:
        print(f"  {D}$ {shlex.join([*lpa, *args])}{R}")
        subprocess.run([*lpa, *args], check=True, stdout=subprocess.DEVNULL)

    t.act(
        0,
        "The server is up",
        [
            f"Open {B}{url}{R} in a browser and keep it next to this terminal.",
            f"Log in with the admin password {B}{password}{R}.",
            "Every act says what to look at; do it in the UI, or press Enter and I'll do it.",
        ],
    )
    t.pause()

    gen.start()
    t.act(
        1,
        "A web shop is writing logs",
        [
            f"A generator writes a shop's logs into {ROOT / 'logs'} (about 3 orders a second):",
            *(
                f"  {svc:<9} {ROOT / 'logs' / FILES[svc][0]}"
                for svc in ("nginx", "shop-api", "postgres")
            ),
            "The Java API also writes multiline stack traces when something fails.",
            f"Watch one: {D}tail -f {ROOT / 'logs' / FILES['shop-api'][0]}{R}",
        ],
    )
    t.pause()
    if dd:
        _dd_connected(t, dd)

    t.act(
        2,
        "Connect a collector agent",
        [
            f"In the UI: {B}Setup guide → API key{R}: create a key and copy it.",
            "Paste the key here and press Enter (or just press Enter and I'll create one).",
            "Then you start the agent container and track the files, with the commands I print.",
        ],
    )
    token = "" if t.auto or not sys.stdin.isatty() else input("  API key: ").strip()
    if not token.startswith("lp_"):
        token = api("/api/keys", {"name": "showcase"})["token"]
        print("  created a key named 'showcase'")
    _ship_traces(url, token, gen)
    _ship_metrics(url, token, gen)
    logs = str((ROOT / "logs").resolve())
    q = shlex.quote
    run = [  # one line per flag, so it prints like the install command in the docs
        ["docker", "run", "-d", "--rm", "--name", AGENT],
        ["--add-host=host.docker.internal:host-gateway"],  # reach this machine's server (Linux, macOS)
        ["-e", f"LOGPIPE_ENDPOINT={url.replace('localhost', 'host.docker.internal')}"],
        ["-e", f"LOGPIPE_API_KEY={token}"],
        ["-e", f"LOGPIPE_HOSTNAME={HOST}"],
        # the shop writes zone-less local times; the agent sends its offset with each line, and a
        # container's clock is UTC unless told otherwise, which put shop-api 8 h ahead at UTC+8
        *([["-e", f"TZ={zone}"]] if (zone := host_zone()) else []),
        ["-v", f"{logs}:{logs}:ro"],  # same path inside, so track takes the host's paths
        [IMAGE],
    ]  # fmt: skip
    subprocess.run(
        ["docker", "rm", "-f", AGENT], check=False, capture_output=True
    )  # a previous run's

    def start_agent() -> None:
        subprocess.run([a for part in run for a in part], check=True, capture_output=True)

    t.say(
        "Start the agent container: run this in another terminal (it pulls the image first):", G, 2
    )
    print(
        " \\\n".join(
            f"  {'' if i == 0 else '  '}{' '.join(q(a) for a in part)}"
            for i, part in enumerate(run)
        )
    )
    t.say(f"Its own log: docker logs -f {AGENT}", D, 2)

    def connected() -> bool:
        return any(a["hostname"] == HOST and a["online"] for a in api("/api/agents")["agents"])

    t.wait(
        f"agent {HOST} connected (see it in Setup guide → Agents)",
        connected,
        do=start_agent,
        show="/setup?step=agents",
    )

    def online() -> bool:
        agents = api("/api/agents")["agents"]
        return any(
            a["hostname"] == HOST and a["online"] and len(a["status"].get("sources") or []) >= 3
            for a in agents
        )

    shop = ("nginx", "shop-api", "postgres")

    def track(svc: str) -> list[str]:
        path, source, multi = FILES[svc]
        return [
            "track",
            str((ROOT / "logs" / path).resolve()),
            "--service",
            svc,
            "--source",
            source,
            "--start",
            "beginning",
            *(["--multiline", multi] if multi else []),
        ]

    def track_all() -> None:
        for svc in shop:
            subprocess.run([*lpa, *track(svc)], check=False, capture_output=True)

    t.say(
        text=(
            "The agent is running with no sources. Track the three files: run these in another"
            " terminal (the agent picks each one up by itself, no restart):"
        ),
        style=G,
        indent=2,
    )
    print(f"  alias lpa={shlex.quote(shlex.join(lpa))}")
    for svc in shop:
        print(f"  lpa {shlex.join(track(svc))}")
    t.wait(
        f"agent {HOST} online with 3 sources (see it in Setup guide → Sources)",
        online,
        do=track_all,
        show="/setup?step=sources",
    )
    t.pause()

    t.act(
        3,
        "Draft log templates from a sample",
        [
            f"In the UI: {B}Setup guide{R} → step through to {B}Sample{R} → {B}Draft templates{R}.",
            "Each source gives its most varied recent lines (priority sampling); Drain mines templates from them.",
            "Nothing reaches the parser yet: they become drafts for you to review.",
        ],
    )

    def lines() -> int:
        return sum(s["count"] for s in api("/api/setup")["sources"])

    t.wait(
        "a few hundred lines collected",
        lambda: lines() >= 300,
        live=lambda: f"{lines()} / 300 lines",
    )

    def batch() -> dict | None:
        """The open first review; you may draft again in the UI, so always the current one."""
        return api("/api/setup")["review"]

    def drafted() -> bool:  # and no newer draft still running
        if api("/api/settings")["calibrated"]:  # a server set up earlier: nothing to draft
            return True
        return batch() is not None and not any(
            j["kind"] == "draft" and j["status"] in ("queued", "running")
            for j in api("/api/jobs")["jobs"]
        )

    t.wait(
        "templates drafted",
        drafted,
        lambda: api("/api/review/generate", {"sample_cap": 2000}),
        steps=_job_steps(api, "draft"),
        show="/setup?step=sample",
    )
    t.pause()

    def postgres(b: dict | None) -> dict | None:
        drafts = api(f"/api/review/{b['id']}")["drafts"] if b else []
        return next((d for d in drafts if "statement:" in " ".join(d["tokens"])), None)

    pg = postgres(batch())
    t.act(
        4,
        "Review the templates, then calibrate",
        [
            f"In the UI: {B}Setup guide → Review{R}. Click a template to see the lines it matches.",
            *(
                [
                    f"The Postgres one came out as {D}… statement: <*> <*> <*> …{R}, one slot per word. Click {B}Edit{R}",
                    f"and replace the rule with:  {B}{PG_RULE}{R}",
                    "The table under it shows what each field extracts from real lines, and lines it misses.",
                ]
                if pg
                else []
            ),
            f"Then {B}Approve undecided{R} and {B}Apply … and train{R}: templates go live, stored lines are",
            "back-filled, and LogBERT trains on each service's sequence of templates.",
            "Its progress shows on the guide's last step; the steps print here too.",
        ],
    )

    def review_done() -> bool:
        streams = api("/api/streams")["streams"]
        return api("/api/settings")["calibrated"] and all(
            s["has_model"] or s.get("waiting") for s in streams
        )

    def reviewed() -> str:
        b = batch()
        if b is None:
            return "applied; training (steps below)"
        return f"your review: {b['approved']} approved, {b['drafts'] - b['approved'] - b['pending']} rejected, {b['pending']} undecided"

    def do_review() -> None:
        b = batch()
        if b is None:  # you already applied it in the UI
            return
        mine = postgres(b)
        if mine and not mine.get("rule_edited"):  # a rule you wrote yourself stays
            api(f"/api/drafts/{mine['id']}", {"rule": PG_RULE}, "PUT")
            t.say(f"set the Postgres rule: {PG_RULE}")
        api(f"/api/review/{b['id']}/decide-all", {"status": "approved"})
        api(f"/api/review/{b['id']}/apply", {})

    jobs = _job_steps(api, "apply", "retrain")  # from now: applying starts while you review
    t.wait(
        "your review applied",
        lambda: batch() is None,
        do_review,
        live=reviewed,
        show="/setup?step=review",
        steps=jobs,
    )
    t.show("/setup?step=train")  # the guide's last step shows the apply and training progress
    t.wait("templates applied and the model trained", review_done, live=reviewed, steps=jobs)
    t.pause()

    t.act(
        5,
        "Look around",
        [
            f"{B}Log Explorer{R}: click a line; its side panel shows the template and the extracted fields",
            "  (a Postgres line now has duration_ms and statement). Stack traces are one event, not ten lines.",
            f"{B}Templates{R}: the Postgres template is marked 'rule'; open it to edit or link templates.",
            f"{B}Query → Builder{R}: Show {B}Average of @duration_ms{R}, By {B}service{R}, tick {B}over time{R}, Run.",
            f"{B}Overview / Analytics{R}: volume by level, errors by service, parsing coverage.",
        ],
    )
    t.pause()
    _topology_act(t, api)

    t.act(
        6,
        "An incident: the payment gateway goes down",
        [
            "I'll switch the shop to an outage for a minute: payments retry and time out, orders fail",
            "with Java stack traces, nginx returns 502, Postgres runs out of connections.",
            f"Watch {B}Anomaly alerts{R}: LogBERT flags the API's broken order of events (sequence alerts).",
            f"{B}Maintenance{R} also lists the new error templates as 'new to a model', not as anomalies.",
            f"On {B}Topology{R} the traced links nginx → shop-api → postgres turn red: their calls fail.",
        ],
    )
    before = len(api("/api/alerts")["alerts"])
    t.pause("press Enter to start the incident")
    gen.incident(60)
    t.wait(
        "an anomaly alert",
        lambda: len(api("/api/alerts")["alerts"]) > before,
        timeout=180,
        give_up=(
            "no alert this time: the model trained on only a few minutes of logs, so its threshold "
            "may sit at 100% missed. Let it collect more, Retrain now on Streams, and try another "
            "incident."
        ),
        live=lambda: f"outage: {max(0, round(gen.incident_until - time.monotonic()))}s left",
    )
    if dd:
        _dd_incident(t, dd)
    t.pause()

    _metrics_act(t, api, gen)
    _ask_act(t, api)
    if dd:
        _dd_export(t, dd)
        _dd_webhook(t, dd, token)

    t.act(
        8,
        "A firmware update: the same events, slightly different lines",
        [
            "shop-api ships v2.1. Checkout lines now carry the customer's currency (EUR, USD or GBP) instead",
            "of always EUR, and 'payment … authorized' now reads 'payment … approved'.",
            "The parser can't match the changed lines, so the online learner (every 30 s) mines templates for",
            "them and checks each against the events it already knows: a changed variable is linked by itself,",
            "a rewording only when the LLM confirms it is the same event.",
            f"Watch {B}Templates{R}: the new ones show up under the old, marked 'linked automatically' or 'linked by LLM'.",
        ],
    )

    def templates() -> list[dict]:
        return api("/api/templates")["templates"]

    known = {x["template_id"] for x in templates()}
    t.pause("press Enter to roll out v2.1")
    gen.firmware = True

    def new(word: str) -> dict | None:
        return next(
            (x for x in templates() if x["template_id"] not in known and word in x["text"]), None
        )

    t.wait(
        "the learner handled the changed lines",
        lambda: bool(new("approved") and new("checkout started")),
        timeout=300,
        live=lambda: (
            f"{api('/api/overview')['status'].get('PENDING', 0)} lines waiting for the learner (runs every 30 s)"
        ),
    )
    currency, reworded = new("checkout started"), new("approved")
    assert currency is not None and reworded is not None
    old = next(x for x in templates() if "authorized" in x["text"] and x["alias_of"] is None)
    if currency["alias_of"] is not None:
        t.say(
            f"✓ the checkout line with a currency is linked to #{currency['alias_of']} by the pipeline: only a variable differs",
            G,
        )
    else:
        t.say(f"the checkout line with a currency became #{currency['template_id']}, not linked", Y)
    if reworded["alias_of"] is not None:
        t.say(
            f"✓ 'payment … approved' is linked to #{reworded['alias_of']}: the LLM confirmed it is the same event",
            G,
        )
        if reworded.get("link_reason"):
            t.say(f"  its reason: {reworded['link_reason']}")
        # in production this happens silently; here, see it: the template, marked 'linked by LLM'
        t.show(f"/templates?id={reworded['template_id']}")
    else:
        t.say(
            "'payment … approved' stays a new template: a rewording is only linked when an LLM confirms it, and "
            "this run has none. Link it yourself: Maintenance → the template new to the shop-api model → "
            f"Same event as… → #{old['template_id']} (payment … authorized).",
            Y,
            2,
        )
        t.show("/maintenance")

        def link() -> None:
            try:  # also closes its "new to a model" item
                api(
                    f"/api/warnings/novel_template:{reworded['template_id']}/same-as",
                    {"target": old["template_id"]},
                )
            except urllib.error.HTTPError:  # no such item yet
                api(
                    f"/api/templates/{reworded['template_id']}/link", {"target": old["template_id"]}
                )

        t.wait(
            "the reworded line linked to the event it replaces",
            lambda: (
                next(x for x in templates() if x["template_id"] == reworded["template_id"])[
                    "alias_of"
                ]
                is not None
            ),
            link,
            show=f"/templates?id={reworded['template_id']}",
        )
    t.say(
        "Linked lines count as the old event: the shop-api model needs no retrain and raises no alert for the change.",
        D,
        2,
    )
    t.pause()

    t.act(
        9,
        "A new service appears",
        [
            "The shop starts an inventory service with its own log file, and I track it on the agent.",
            f"In {B}Maintenance{R} it first shows as 'collecting lines'; at 200 lines its templates are",
            "drafted on their own and wait for your review there. Approve them and click Add.",
            f"Then {B}Topology{R} gains shop-api → inventory: the API names the inventory URL it calls.",
        ],
    )
    t.pause("press Enter to start the inventory service")
    gen.inventory = True
    inv_path, inv_source, _ = FILES["inventory"]
    gen.path("inventory").parent.mkdir(parents=True, exist_ok=True)
    gen.path("inventory").touch()
    agent(
        "track",
        str((ROOT / "logs" / inv_path).resolve()),
        "--service",
        "inventory",
        "--source",
        inv_source,
        "--start",
        "beginning",
    )
    sid = f"{HOST}|inventory|{inv_source}"

    def inv_batch() -> dict | None:
        return next((b for b in api("/api/maintenance")["review"] if sid in b["sources"]), None)

    def inv_collected() -> str:
        c = next((c for c in api("/api/maintenance")["collecting"] if c["id"] == sid), None)
        return f"inventory: {c['have']} / {c['need']} lines" if c else ""

    t.wait(
        "the inventory service's templates drafted for review",
        lambda: inv_batch() is not None,
        timeout=300,
        live=inv_collected,
        steps=_job_steps(api, "draft"),
    )
    t.show("/maintenance")
    t.say(
        f"Review them now in {B}Maintenance{R}: approve the inventory templates, then click {B}Add{R} "
        "(the retrain request for LogBERT comes after that, on its own). Then the tab moves to Jobs.",
        Y,
        2,
    )

    def inv_done() -> bool:
        return any(s["id"] == sid and s["calibrated"] for s in api("/api/sources")["sources"])

    def do_inv() -> None:
        b = inv_batch()
        if b:
            api(f"/api/review/{b['id']}/decide-all", {"status": "approved"})
            api(f"/api/review/{b['id']}/apply", {})

    def inv_reviewed() -> str:
        b = inv_batch()
        return (
            f"your review: {b['approved']} approved, {b['pending']} undecided"
            if b
            else "added; retraining"
        )

    t.wait(
        "inventory templates reviewed and added",
        inv_done,
        do_inv,
        live=inv_reviewed,
        steps=_job_steps(api, "apply", "retrain", follow=t),
        show="/maintenance",
    )

    t.act(
        10,
        "That's the tour",
        [
            "Everything keeps running: new lines, the agent, the models. Try more in the UI:",
            "  write a rule on another template, link two templates, save a query, push a source to the",
            "  agent from its page, or start another incident and ask Ask why it happened.",
            f"Files: {ROOT}. Server output: {ROOT / 'server.out'}. Press {B}Ctrl+C{R} to stop everything.",
            *(
                [f"In Datadog: {k:<9} {v}" for k, v in dd.links.items()]
                + ["What the showcase created in Datadog is deleted when you stop it."]
                if dd
                else []
            ),
        ],
    )
    while True:
        time.sleep(3600)


ASK_QUESTION = "why did the shop break in the last 15 minutes?"
GRAPH_QUESTION = "what breaks if postgres fails?"


def _ship_traces(url: str, token: str, gen: ShopGenerator) -> None:
    """Send the shop's spans to /v1/traces every few seconds, as an OTel SDK's exporter would."""

    def loop() -> None:
        while True:
            time.sleep(5)
            if body := gen.take_traces():
                req = urllib.request.Request(
                    url + "/v1/traces",
                    data=json.dumps(body).encode(),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {token}",
                    },
                )
                try:
                    urllib.request.urlopen(req, timeout=10).close()
                except OSError:
                    pass  # the server is restarting or gone: the next batch tries again

    threading.Thread(target=loop, daemon=True, name="showcase-traces").start()


def _ship_metrics(url: str, token: str, gen: ShopGenerator) -> None:
    """Send the shop's metrics to /v1/metrics every 10 s, as an OTel SDK's periodic reader would."""

    def loop() -> None:
        gen.metrics()  # opens the first interval
        while True:
            time.sleep(10)
            req = urllib.request.Request(
                url + "/v1/metrics",
                data=json.dumps(gen.metrics()).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            )
            try:
                urllib.request.urlopen(req, timeout=10).close()
            except OSError:
                pass  # the server is restarting or gone: the next export tries again

    threading.Thread(target=loop, daemon=True, name="showcase-metrics").start()


def _metrics_act(t: Tour, api: Api, gen: ShopGenerator) -> None:
    """A fault only the metrics show: BARO finds when it began and which service it started in."""
    t.act(
        "6b",
        "A slow database: no error anywhere, only the metrics show it",
        [
            "Every service has been sending its metrics to /v1/metrics: CPU, memory, request time,",
            f"errors and requests (see {B}Metrics{R}). Now Postgres becomes CPU-bound for a few minutes:",
            "its queries slow down and the API and nginx wait on them, but nothing logs an error.",
            "BARO watches the latency and error series: Bayesian change point detection finds when",
            "they changed, then every series is ranked by how far it left its own normal range.",
            f"Watch {B}Metrics{R}: within about two minutes a change opens, naming postgres's CPU first.",
        ],
    )
    t.pause("press Enter to slow the database down")
    gen.slow_db(300)
    seen: dict = {}

    def opened() -> bool:
        for w in api("/api/warnings")["warnings"]:
            if w["kind"] == "metrics" and w["status"] == "open":
                seen.update(w)
                return True
        return False

    t.wait(
        "BARO reports the change",
        opened,
        timeout=420,
        give_up="no change reported yet: the metrics need about five minutes of normal history first.",
        live=lambda: f"slow database: {max(0, round(gen.slow_db_until - time.monotonic()))}s left",
    )
    if seen:
        t.say(seen["title"], G, 4)
        for i, c in enumerate(seen.get("causes", [])[:3], 1):
            unit = f" {c['unit']}" if c.get("unit") else ""
            t.say(
                f"{i}. {c['service']} {c['name']}: {c['before']:.4g} → {c['peak']:.4g}{unit} "
                f"(score {c['score']:.3g})",
                D,
                6,
            )
        t.show(f"/metrics?change={urllib.parse.quote(seen['id'])}")
    t.pause()


def _topology_act(t: Tour, api: Api) -> None:
    """The component graph learned with the templates, and a dependency question it answers."""
    t.act(
        "5b",
        "Which service depends on which",
        [
            "When the templates were drafted, the LLM (or, without one, a rule) also read which other",
            "service each template names: nginx's upstream, the API's connection pool to postgres:5432.",
            f"{B}Topology{R} draws those links. Click {B}postgres{R}: what breaks if it fails is outlined in red.",
            f"Click a link to see the templates it was learned from. Ask answers {B}{GRAPH_QUESTION}{R}",
            "from the graph, without reading any log line.",
            "The shop also sends its traces to /v1/traces (as an OpenTelemetry SDK would): links learned",
            f"by {B}traces{R} carry how many calls went over them and how many failed. In act 6 they turn red.",
        ],
    )
    t.wait(
        "the first links",
        lambda: bool(api("/api/graph")["edges"]),
        lambda: t.show("/topology"),
        timeout=120,
        give_up="no links yet: the templates are labelled a few seconds after they're applied.",
    )
    for e in api("/api/graph")["edges"]:
        t.say(
            f"{e['src']} {e['relation'].replace('_', ' ')} {e['dst']}  (learned by {e['by']})", G, 4
        )
    plan = api("/api/ask", {"question": GRAPH_QUESTION})
    for _ in range(30):
        plan = api(f"/api/ask/{plan['id']}")
        if plan["status"] == "waiting_approval":
            api(f"/api/ask/{plan['id']}/approve", {})
        elif plan["status"] in ("done", "failed", "rejected", "expired"):
            break
        time.sleep(1)
    rows = (plan.get("result") or {}).get("rows") or []
    t.say(
        f"{GRAPH_QUESTION} -> "
        + (", ".join(sorted({r[0] for r in rows})) or "nothing recorded yet"),
        G,
        2,
    )
    t.pause()


def _ask_act(t: Tour, api: Api) -> None:
    """Group the shop's streams, then ask why the incident happened: every round of read-only
    queries waits for approval, and the answer cites the lines it rests on."""
    t.act(
        7,
        "Ask why it broke",
        [
            f"First a {B}group{R}: on {B}Streams & models{R}, the shop's three streams (nginx, shop-api, postgres)",
            f"become one group, {B}shop{R}, so a question can name all of them at once. I'll make it now.",
            f"Then {B}Query → Ask{R} (or press {B}g k{R}) and ask: {B}{ASK_QUESTION}{R}",
            f"Nothing runs until you say so: it lists its read-only queries and waits for {B}Run{R}, once per",
            "question (the follow-up rounds it needs run on their own). It first looks for when things broke, then reads around that moment and",
            "ranks what changed against the day before. The answer cites the lines it rests on (L3, T12);",
            "without an LLM it shows the top of that ranking as leads instead of a diagnosis.",
        ],
    )
    if not any(g["name"] == "shop" for g in api("/api/groups")["groups"]):
        streams = [s["id"] for s in api("/api/streams")["streams"]]
        api(
            "/api/groups",
            {"name": "shop", "description": "nginx, the Java API and Postgres", "streams": streams},
        )
        t.say("made the group 'shop' with every stream")
    before = {p["id"] for p in api("/api/ask")["plans"]}

    def answered() -> dict | None:
        return next(
            (
                p
                for p in api("/api/ask")["plans"]
                if p["id"] not in before
                and p["status"] == "done"
                and p["intent"] in ("rca", "summary")
            ),
            None,
        )

    def ask() -> None:
        plan = api("/api/ask", {"question": ASK_QUESTION})
        t.show(f"/query?tab=ask&plan={plan['id']}")
        t.say(
            f"read as: {plan['spec']['intent']}"
            + (f", groups {plan['spec']['groups']}" if plan["spec"].get("groups") else "")
        )
        for _ in range(300):
            plan = api(f"/api/ask/{plan['id']}")
            if plan["status"] == "waiting_approval":
                r = plan["rounds"][-1]
                t.say(
                    f"round {r['n']}: {r['purpose']} ({len(r['queries'])} read-only queries), approved"
                )
                api(f"/api/ask/{plan['id']}/approve", {})
            elif plan["status"] in ("done", "failed", "rejected", "expired"):
                return
            time.sleep(1)

    t.wait(
        "an answer to a 'why' question",
        lambda: answered() is not None,
        ask,
        timeout=600,
        give_up="no answer yet: open Query → Ask and approve it, or ask again.",
    )
    if done := answered():
        result = api(f"/api/ask/{done['id']}")["result"] or {}
        answer = result.get("answer") or {}
        anchor = result.get("anchor") or {}
        if anchor:
            t.say(
                f"broke at {anchor.get('at', '')[11:19]} UTC: {anchor.get('why', '')}",
                G,
                2,
            )
        for i, h in enumerate((answer.get("hypotheses") or answer.get("leads") or [])[:3], 1):
            t.say(f"{i}. {h['cause']}  [{', '.join(h['cites'])}]", G, 4)
        if answer.get("insufficient_evidence"):
            t.say(f"not enough evidence: {answer.get('missing', '')}", Y, 2)
    t.pause()


# What the Datadog steps wait on, from a showcase run with Gemini in the browser: the analysis took
# 15-40 s (its LLM call 14-27 s), and logpipe posted the event 1-45 s after (it posts every 15 s).
# Datadog's search then lags behind its intake; that part wasn't measured.
DD_WAIT = (
    "Datadog takes a while: the analysis takes about 15-40 s with Gemini in the browser (its LLM "
    "call 14-27 s) and logpipe posts the result within 5 s. Datadog's events search lists it a "
    "minute or two later; the tour doesn't wait for that."
)


def _dd_connected(t: Tour, dd: ShowcaseDatadog) -> None:
    t.act(
        "1b",
        "Datadog is watching too",
        [
            f"The Datadog Agent (Docker) tails the same files and ships them to your org as host {B}{HOST}{R}:",
            f"  {dd.links['logs']}",
            "The server runs with --datadog: its stage timings, anomaly logs and LLM calls go there too.",
            f"Dashboard: {dd.links['dashboard']}",
            f"Monitors:  {dd.links['monitors']}",
            f"Every request it serves is traced: the Service Map draws what it calls, {dd.links['map']}",
            "Nothing to do here. The Agent ships logs every few seconds, but Datadog can take a",
            "minute or two to show the first ones in search.",
        ],
    )
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(dd.started))
    t.wait(
        "the shop's logs in Datadog",
        lambda: bool(dd.api.search_logs(f"host:{HOST} -service:logpipe", since, limit=1)),
        timeout=300,
        give_up="none yet; check `docker logs logpipe_datadog`. The tour goes on without them.",
    )
    t.pause()


def _dd_incident(t: Tour, dd: ShowcaseDatadog) -> None:
    t.say(
        "logpipe posts the incident to Datadog as an event, then starts a root-cause analysis by "
        "itself and posts its answer as a second event. Watch it in the UI under Anomaly alerts → "
        "the incident → Investigation. While Settings → Ask requires approval (the default), it "
        "waits for you there: approve it on that page, or press Enter and I'll open it and approve it.",
    )
    t.say(DD_WAIT, Y)
    t.say(dd.links["events"])
    t.wait(
        "the anomaly event in Datadog",
        lambda: dd.event("logpipe: anomaly"),
        timeout=180,
        give_up="no event yet; see the server output.",
    )
    # the newest incident; the Datadog sync started its analysis, unless you clicked Investigate
    # first: that one waits for your approval like any Ask, so Enter approves it
    iid = t.api("/api/incidents")["incidents"][0]["id"]

    _rca_wait(
        t,
        dd,
        what="its root cause analysed",
        plan=lambda: t.api(f"/api/incidents/{iid}").get("ask_plan"),
        show=f"/alerts/{iid}",
        give_up="not done yet; the analysis is still on the incident page, and posts when done.",
    )
    t.say(f"Each LLM step of that analysis, with prompts and tokens: {dd.links['llm']}")


def _rca_wait(
    t: Tour,
    dd: ShowcaseDatadog,
    *,
    what: str,
    plan: Callable[[], dict | None],
    show: str,
    give_up: str,
) -> None:
    """Until the analysis ``plan()`` has finished, not until Datadog's events search lists the
    answer (a minute or two behind the post). Enter opens ``show`` and approves it if it waits."""

    def approve() -> None:
        if (p := plan()) and p["status"] == PlanStatus.WAITING:
            t.api(f"/api/ask/{p['id']}/approve", {})

    live, steps = _rca_progress(plan)
    t.wait(
        what,
        lambda: (p := plan()) is not None and p["status"] in FINISHED,
        approve,
        timeout=600,
        live=live,
        steps=steps,
        show=show,
        give_up=give_up,
    )
    t.say(
        f"logpipe posts the answer to Datadog within 5 s; it shows here shortly: {dd.links['events']}"
    )


def _rca_progress(
    plan: Callable[[], dict | None],
) -> tuple[Callable[[], str], Callable[[], list[str]]]:
    """An analysis's progress from ``plan()`` (the full plan, or None before it exists): a live
    line, and each LLM step once it finishes."""
    printed: set[str] = set()

    def live() -> str:
        p = plan()
        if p is None:
            return "starting the analysis"
        if p.get("status") == PlanStatus.WAITING:
            return (
                "waiting for your approval on the incident page (press Enter and I'll approve it)"
            )
        steps = p.get("llm_steps") or []
        running = next((s for s in steps if s.get("status") == "running"), None)
        doing = f", waiting for the LLM: {running['step']}" if running else ""
        return f"analysis {p.get('status')}, round {len(p.get('rounds') or [])}{doing}"

    def steps() -> list[str]:
        p, out = plan(), []
        for i, s in enumerate((p or {}).get("llm_steps") or []):
            if s.get("status") != "running" and (key := f"{p['id']}:{i}") not in printed:
                printed.add(key)
                out.append(f"LLM {s['step']}: {s['status']} in {round(s.get('seconds') or 0)} s")
        return out

    return live, steps


def _dd_export(t: Tour, dd: ShowcaseDatadog) -> None:
    t.act(
        "7b",
        "Templates as a Datadog log pipeline",
        [
            f"In the UI: {B}Templates → Export to Datadog{R}.",
            "Every template's parsing rule (your Postgres rule too) becomes a grok rule in a",
            f"'logpipe (auto)' pipeline, so the shop's logs in Datadog get fields like {B}@duration_ms{R}.",
            f"Pipelines: {dd.links['pipelines']}",
        ],
    )
    t.wait(
        "the 'logpipe (auto)' pipeline in Datadog",
        dd.pipeline,
        lambda: t.api("/api/datadog/pipeline", {}),
        show=dd.links["pipelines"],
    )
    t.pause()


def _dd_webhook(t: Tour, dd: ShowcaseDatadog, token: str) -> None:
    t.act(
        "7c",
        "A Datadog monitor fires",
        [
            "A Datadog monitor can call logpipe through a webhook (see docs/guides/datadog.md).",
            f"I'll send what one would: {B}[Triggered] shop-api error rate is high{R}.",
            "logpipe analyses the logs around that moment and posts the answer back as an event.",
            "I send it now. While Settings → Ask requires approval (the default), the analysis waits",
            f"for you on the {B}Query → Ask{R} page: approve it there, or press Enter and I'll do it.",
        ],
    )
    t.say(DD_WAIT, Y)
    plan_id = dd.webhook(t.url, token, "shop-api")
    t.say(f"sent; analysis {plan_id} started")
    t.show(f"/query?tab=ask&plan={plan_id}")
    _rca_wait(
        t,
        dd,
        what="the alert analysed",
        plan=lambda: t.api(f"/api/ask/{plan_id}"),
        show=f"/query?tab=ask&plan={plan_id}",
        give_up="not done yet; the analysis is on the Query page under Ask, and posts when done.",
    )
    t.pause()
