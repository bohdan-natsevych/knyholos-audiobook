"""Opens and closes the models that work needs: it decides what has to close for what opens, and why, and does it.

A model is "text" (the LLM), "voice" (voice design) or "speech" (Drama 3), each a server of local_models, or "inside":
the Qwen models that run in this process. Where each of the three runs is a setting (config_store.ModelsConfig):
"knyholos" are opened and closed here, one that the user runs ("self") is only used, and "online" needs nothing.
"""
import concurrent.futures
import dataclasses
import socket
import threading
import time
from collections import Counter
from urllib.parse import urlsplit

import config_store
import jobs
import local_models
import runtime_stages
import stage_plan

NAMES = {"text": "Text model", "voice": "Voice model", "speech": "Speech model", "inside": "Models inside Knyholos"}
LOW = {"text": "text model", "voice": "voice model", "speech": "speech model", "inside": "models inside Knyholos"}
SERVERS = {"text": "llm", "voice": "design", "speech": "tts"}       # names in local_models
PARTS = {"text": "llm", "voice": "design", "speech": "drama3", "inside": "app models"}   # names in stage_plan
MEMORY_WAIT = 60        # seconds that the card gets to have the memory free that a model needs
CACHE_SECONDS = 3       # how long rows() and card() keep what the system said
_ADDRESSES = {"text": ("llm", "base_url"), "voice": ("tts", "voice_design_url"), "speech": ("tts", "drama3_url")}
_MODEL_IDS = {"text": ("llm", "model_name"), "voice": ("tts", "voice_design_model"), "speech": ("tts", "drama3_model")}
_PROGRAMS = {"text": "llama.cpp", "voice": "audio.cpp", "speech": "audio.cpp"}
_USES = {"text": "Script, speaker check, descriptions of voices", "voice": "New voices and their versions, saved voices",
         "speech": "Recording", "inside": "Voices that run in the app itself"}
_SETTINGS_CHANGED = "Its settings were changed, so it is started again."


class ModelError(Exception):
    """A model that work needs cannot be there; the text is for the user."""


@dataclasses.dataclass(frozen=True)
class Plan:
    """What the work `needs`, what has to close (in this order) and open for it, and why, in words."""
    needs: tuple[str, ...]
    closes: tuple[str, ...] = ()
    opens: tuple[str, ...] = ()
    why: str = ""


def to_close(needs, open_, gb: dict, total_gb) -> list[str]:
    """The models of `open_` that have to close before `needs` are open, the largest first. `gb`: {model: the GPU
    memory it takes, None when unknown}; `total_gb`: the memory of the card, None when unknown. Others stay as long as
    they fit beside the needs; with an unknown size or card nothing stays."""
    if set(needs) <= set(open_):
        return []
    stays = [model for model in open_ if model not in needs]
    size = lambda model: float("inf") if gb.get(model) is None else gb[model]
    closes = sorted(stays, key=size, reverse=True)
    if total_gb is None or any(gb.get(model) is None for model in [*needs, *stays]):
        return closes
    total = sum(gb[model] for model in [*needs, *stays])
    for count, model in enumerate(closes):
        if total <= total_gb:
            return closes[:count]
        total -= gb[model]
    return closes


def _named(models, gb) -> str:
    return " and ".join(f"the {LOW[model]}" + (f" ({gb[model]:.1f} GB)" if gb is not None else "") for model in models)


def _in_use_by(model, busy_text) -> str:
    return f"The {LOW[model]} {'are' if model == 'inside' else 'is'} in use ({busy_text()})"


def _sentence(text) -> str:
    return text[0].upper() + text[1:]


def reason(opens, closes, stays, gb: dict, total_gb) -> str:
    """Why `closes` close before `opens` open while `stays` stay open; "" when nothing opens or closes."""
    if not opens and not closes:
        return ""
    if not closes:
        if stays:
            both = "Both" if len(stays) + len(opens) == 2 else "All"
            return f"{both} models fit on your graphics card, so nothing is closed."
        return f"This work needs {_named(opens, None)}, and no other model is open."
    if "inside" in [*opens, *closes]:
        return "The models inside Knyholos need the whole graphics card."
    if total_gb is None:
        return "The memory of your graphics card is not known, so only one model is open at a time."
    if unknown := next((model for model in [*closes, *opens, *stays] if gb.get(model) is None), None):
        return f"How much memory the {LOW[unknown]} needs is not known, so only one model is open at a time."
    card = f"the {total_gb:.0f} GB of your graphics card"
    if len(closes) + len(opens) == 2:
        return _sentence(f"{_named([*closes, *opens], gb)} do not fit together in {card}.")
    do = "does" if len(closes) == 1 else "do"
    return _sentence(f"{_named(closes, gb)} {do} not fit beside {_named(opens, gb)} in {card}.")


@dataclasses.dataclass
class _Server:
    """A model that has a server, as the settings and this PC have it now."""
    model: str
    where: str
    address: str
    host: str | None
    port: int | None
    ours: bool = False          # a server that local_models started runs, on whatever port
    here: bool = False          # ... on this port
    foreign: bool = False       # something else answers on this port
    taken: bool = False         # something else holds the port without answering
    this_pc: bool = True
    missing: str | None = None  # why it cannot be started (LocalServers.missing)
    cmd: list | None = None     # what starts it (LocalServers.command)
    config: str | None = None
    current: bool = True        # ours on this port was started with this command and these settings


def _address(model, cfg) -> tuple[str, str | None, int | None]:
    section, key = _ADDRESSES[model]
    address = cfg[section][key]
    try:
        parts = urlsplit(address)
        return address, parts.hostname, parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return address, None, None


def _connects(host, port, timeout) -> bool:
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


def _gb(cfg) -> dict:
    """{model: the GPU memory that it takes, None when unknown}: what stage_plan measured."""
    gb = {model: stage_plan.PROFILE["per_stage"][part]["vram_gb"] for model, part in PARTS.items()}
    if cfg["llm"]["model_name"] != stage_plan.PROFILE["llm_name"]:
        gb["text"] = None
    return gb


def _not_this_pc(server: _Server) -> str:
    return (f"Knyholos opens the {LOW[server.model]} only on this PC, and its address is {server.address}: change it in "
            "Settings, Models.")


def _port_taken(server: _Server) -> str:
    return (f"Port {server.port} is used by another program. Close it, or change the address of the {LOW[server.model]} "
            "in Settings, Models.")


def _not_downloaded(model) -> str:
    return (f"The {LOW[model]} is not downloaded yet: run Step 2 of the notebook, or choose where it runs in Settings, "
            "Models.")


class ModelManager:
    """The models of this app. One change at a time; a model that work holds (acquire, hold) is never closed."""

    def __init__(self, servers, config, inside, say, busy_text=lambda: "other work"):
        """`servers`: local_models.LocalServers; `config()`: the settings (config_store.effective); `inside`: the models
        of this process, with loaded() and unload(); `say(text)`: a line for the log "Models"; `busy_text()`: what is
        running, for a refusal."""
        self.servers, self.config, self.inside, self.say, self.busy_text = servers, config, inside, say, busy_text
        self._change = threading.Lock()     # held while models close and open
        self._state = threading.Lock()      # of the fields below, held briefly
        self._use = Counter()               # {model: how much work holds it}
        self._phases = {}                   # {model: "closing" or "opening"}
        self._version, self._cache = 0, {}

    # --- What there is ---

    def _look(self, model, cfg) -> _Server:
        where, name = cfg["models"][model], SERVERS[model]
        address, host, port = _address(model, cfg)
        server = _Server(model, where, address, host, port, ours=self.servers.running(name) is not None)
        if where != "knyholos":
            return server
        if not (host and port and runtime_stages.is_this_pc(host)):
            server.this_pc = False
            return server
        if server.ours:
            record = self.servers.record(name)
            server.here = bool(record) and record["port"] == port
        if not server.here and local_models.port_open(port):
            server.foreign = local_models.healthy(port)
            server.taken = not server.foreign
        server.missing = self.servers.missing(name)
        if not server.missing:
            section, key = _MODEL_IDS[model]
            server.cmd, server.config = self.servers.command(name, port=port, model_id=cfg[section][key],
                                                             slots=cfg["generation"]["review_parallel"])
            server.current = not server.here or self.servers.started_with(name, server.cmd, server.config)
        return server

    def _looks(self, models, cfg) -> dict:
        """{model: _look} of `models`, at the same time: a port that nothing listens on takes a second to say so."""
        if not models:
            return {}
        with concurrent.futures.ThreadPoolExecutor(len(models)) as pool:
            return dict(zip(models, pool.map(lambda model: self._look(model, cfg), models)))

    def _in_use(self, model) -> bool:
        return self._use[model] > 0

    # --- What to do ---

    def _work(self, needs, cfg, seen=None) -> tuple[Plan, dict, list, dict]:
        """(the plan for `needs`, {model: _Server}, the models that are stopped to be started again, _gb). `seen`: the
        _Server of every server, when they were looked at already; the card is then the one that _gpu keeps. Raises
        ModelError for what cannot be done; changes nothing."""
        served = [model for model in needs if model in SERVERS and cfg["models"][model] == "knyholos"]
        managed = [model for model in needs if model == "inside" or model in served]
        # In use counts as loaded: the engine loads its model only when the work needs it, a persona process loads its own.
        loaded, opens, restarts = self.inside.loaded() or self._in_use("inside"), [], []
        facts = dict(seen) if seen is not None else self._looks(served, cfg)
        for model in managed:
            if model == "inside":
                if not loaded:
                    opens.append(model)
                continue
            server, in_use = facts[model], self._in_use(model)
            if not server.this_pc:
                raise ModelError(_not_this_pc(server))
            # One that is in use is used as it is, whatever its settings are now.
            if server.foreign or server.here and (server.current or in_use):
                continue
            if server.ours:
                if in_use:
                    raise ModelError(f"{_in_use_by(model, self.busy_text)}: try again when that has finished.")
                restarts.append(model)
            if server.taken:
                raise ModelError(_port_taken(server))
            if server.missing:
                raise ModelError(_not_downloaded(model))
            opens.append(model)
        if not opens:
            return Plan(needs), facts, restarts, {}
        facts |= self._looks([model for model in SERVERS if model not in facts], cfg)
        # A server of a model that the user runs is not counted: Knyholos does not close it.
        open_ = [model for model in SERVERS
                 if cfg["models"][model] != "self" and (facts[model].ours or facts[model].foreign) and model not in restarts]
        open_ += ["inside"] if loaded else []
        gb, card = _gb(cfg), local_models.gpu_memory() if seen is None else self._gpu()
        total = card[2] if card else None
        closes = to_close(managed, open_, gb, total)
        if len(managed) > 1 and total is not None and (None in [gb[m] for m in managed] or sum(gb[m] for m in managed) > total):
            named = " and ".join(f"the {LOW[m]}" + (f" ({gb[m]:.1f} GB)" if gb[m] is not None else "") for m in managed)
            # Voice design is the voice model, or a model inside.
            after = (" Describe the voices first, then create them." if "text" in managed and {"voice", "inside"} & set(managed)
                     else "")
            raise ModelError(f"This work needs {named} together, and your graphics card has {total:.0f} GB.{after}")
        for model in closes:
            if self._in_use(model):
                do = "they do" if model == "inside" else "it does"
                raise ModelError(f"{_in_use_by(model, self.busy_text)}, and {do} not fit together with the "
                                 f"{LOW[opens[0]]}. Try again when that has finished.")
            if model != "inside" and not facts[model].ours:
                raise ModelError(f"The {LOW[model]} was not started by Knyholos and is in the way: close it where it was "
                                 "started.")
        stays = [model for model in open_ if model not in closes and model not in opens]
        why = _SETTINGS_CHANGED if not closes and set(opens) == set(restarts) else reason(opens, closes, stays, gb, total)
        return Plan(needs, tuple(closes), tuple(opens), why), facts, restarts, gb

    def plan(self, needs) -> Plan:
        """What acquire(needs) would do now. Raises ModelError; changes nothing and connects to no model that the user
        runs."""
        return self._work(tuple(needs), self.config())[0]

    def plans(self, actions: dict) -> dict:
        """{action: plan(needs)} for `actions` {action: needs}, with the ModelError in place of a plan that cannot be
        made. For a page that polls: by what the system said at most CACHE_SECONDS ago."""
        cfg, facts = self._facts()
        found = {}
        for action, needs in actions.items():
            try:
                found[action] = self._work(tuple(needs), cfg, facts)[0]
            except ModelError as e:
                found[action] = e
        return found

    # --- Doing it ---

    def acquire(self, needs, job=None):
        """Open the models `needs` and close those that do not fit beside them, and hold them until the returned function
        is called. job.models and its log say what happens, and job.cancel stops it (jobs.JobCancelled). Raises
        ModelError; whatever it raises, it holds nothing."""
        needs = tuple(needs)
        cancel = job.cancel if job else threading.Event()
        cfg = self.config()
        if all(cfg["models"].get(model) == "online" for model in needs):
            return lambda: None
        for model in needs:
            if model in SERVERS and cfg["models"][model] == "self":
                address, host, port = _address(model, cfg)
                if not (host and port and _connects(host, port, 5)):
                    after = ", or let Knyholos open it (Settings, Models)." if config_store.can_open_models() else "."
                    raise ModelError(f"Nothing answers at {address}. Open the {LOW[model]} there{after}")
        while not self._change.acquire(timeout=0.2):
            if cancel.is_set():
                raise jobs.JobCancelled()
        try:
            if cancel.is_set():
                raise jobs.JobCancelled()
            self._carry_out(*self._work(needs, self.config()), job, cancel)
            return self.hold(needs)
        finally:
            with self._state:
                self._phases.clear()
            self._changed()
            self._change.release()

    def _carry_out(self, plan, facts, restarts, gb, job, cancel):
        def state(name):        # job.models is replaced, never changed: requests read it at any time
            if job:
                job.models = {"needs": list(plan.needs), "closes": list(plan.closes), "opens": list(plan.opens),
                              "why": plan.why, "state": name}
        state("closing" if plan.closes else "opening" if plan.opens else "ready")
        with self._state:
            self._phases |= {model: "closing" for model in plan.closes} | {model: "opening" for model in plan.opens}
        self._changed()
        for index, model in enumerate(plan.closes):
            self._say(job, f"Closing the {LOW[model]}." + (f" {plan.why}" if index == 0 else ""))
            self._close(model)
            self._done(model)
            self._say(job, f"{NAMES[model]} closed.")
        for model in restarts:
            self._close(model)
        for model in plan.needs:
            server = facts.get(model)
            # Ours can still load: the notebook has just started it, or the app was started again meanwhile.
            if (server and server.here and model not in plan.opens and not self._in_use(model)
                    and not local_models.healthy(server.port)):
                state("opening")
                with self._state:
                    self._phases[model] = "opening"
                self._changed()
                self._say(job, f"The {LOW[model]} is still loading: waiting for it.")
                self._until_loaded(self.servers.wait_until_loaded, SERVERS[model], server.port, cancelled=cancel.is_set)
                self._say(job, f"{NAMES[model]} is ready.")
                self._done(model)
        if plan.opens:
            state("opening")
            if not self._in_use("inside"):      # PyTorch keeps the memory of an engine that a save of the settings dropped
                self.inside.unload()
            self._wait_for_room(plan.opens, gb, cancel)
        why = "" if plan.closes else f" {plan.why}"
        for model in plan.opens:
            if model != "inside":       # the models inside open when the engine is first used
                size = f", needs {gb[model]:.1f} GB" if gb[model] is not None else ""
                self._say(job, f"Starting the {LOW[model]}{size}.{why}".rstrip())
                why = ""
                if cancel.is_set():
                    raise jobs.JobCancelled()
                server = facts[model]
                self._until_loaded(self.servers.start, SERVERS[model], server.cmd, server.config, server.port,
                                   cancelled=cancel.is_set)
                self._say(job, f"{NAMES[model]} is ready.")
            self._done(model)
        state("ready")

    def _say(self, job, text):
        if job:
            job.log(text, "Models")
        if job is None or job.listener is None:     # a job with a listener passes its lines on itself
            self.say(text)

    def _done(self, model):
        with self._state:
            self._phases.pop(model, None)
        self._changed()

    def _close(self, model):
        if model == "inside":
            self.inside.unload()
            return
        try:
            self.servers.stop(SERVERS[model])
        except PermissionError as e:
            raise ModelError(str(e)) from e

    @staticmethod
    def _until_loaded(work, *args, cancelled):
        """Call `work`, which starts a server or waits for one."""
        try:
            loaded = work(*args, cancelled=cancelled)
        except (local_models.ServerError, PermissionError) as e:
            raise ModelError(str(e)) from e
        if not loaded:
            raise jobs.JobCancelled()

    def _wait_for_room(self, opens, gb, cancel):
        """Wait until the card has free what the models to open need (stage_plan), which memory that was just given back
        takes a moment to be."""
        layers = {"llm": self.servers.n_cpu_moe, "drama3": self.servers.drama3_cpu_expert_layers}
        sized = [model for model in opens if not (model == "text" and gb[model] is None)]    # else nobody knows its size
        need = sum(stage_plan.least_free_gpu_gb(PARTS[model], layers.get(PARTS[model])) for model in sized)
        if not need:
            return
        enough = lambda card: card is None or card[2] - card[1] >= need
        card = local_models.gpu_memory()
        for _ in range(MEMORY_WAIT // 2):
            if enough(card):
                return
            if cancel.is_set():
                raise jobs.JobCancelled()
            time.sleep(2)
            card = local_models.gpu_memory()
        if enough(card):
            return
        subject = _sentence(" and ".join(f"the {LOW[model]}" for model in sized))
        verb = "need" if len(sized) > 1 or sized == ["inside"] else "needs"
        programs = local_models.gpu_programs()
        raise ModelError(f"{subject} {verb} at least {need:.1f} GB of free GPU memory, and {card[2] - card[1]:.1f} of "
                         f"{card[2]:.1f} GB are free. Close programs that use the graphics card"
                         + (f": {', '.join(programs)}." if programs else "."))

    # --- Use ---

    def hold(self, needs):
        """Count the models as used, which keeps them from being closed; opens nothing. Returns what gives them back."""
        needs, given_back = tuple(needs), []
        with self._state:
            self._use.update(needs)
        self._changed()

        def release():
            with self._state:
                if given_back:
                    return
                given_back.append(True)
                self._use.subtract(needs)
            self._changed()
        return release

    def close(self, model_id):
        """Close an open model that no work holds, which Knyholos started. Raises ModelError."""
        if not self._change.acquire(timeout=1):
            raise ModelError("Knyholos is opening or closing a model right now: try again in a moment.")
        try:
            low = LOW[model_id]
            if self._in_use(model_id):
                raise ModelError(f"{_in_use_by(model_id, self.busy_text)}: close it when that has finished.")
            if model_id == "inside":
                if not self.inside.loaded():
                    raise ModelError(f"The {low} are not open.")
            else:
                cfg = self.config()
                server = self._look(model_id, cfg)
                if not server.ours:
                    if server.foreign or server.where == "self" and server.host and server.port \
                            and _connects(server.host, server.port, 1):
                        raise ModelError(f"The {low} was not started by Knyholos: close it where it was started.")
                    raise ModelError(f"The {low} is not open.")
            self._close(model_id)
            self._say(None, f"{NAMES[model_id]} closed.")
        finally:
            self._changed()
            self._change.release()

    # --- What the page shows ---

    def _changed(self):
        with self._state:
            self._version += 1
            self._cache.clear()

    def _cached(self, key, build):
        """build(), kept for CACHE_SECONDS unless the manager changes something meanwhile."""
        with self._state:
            if key in self._cache and time.monotonic() - self._cache[key][0] < CACHE_SECONDS:
                return self._cache[key][1]
            version = self._version
        value = build()
        with self._state:
            if version == self._version:
                self._cache[key] = (time.monotonic(), value)
        return value

    def _facts(self) -> tuple[dict, dict]:
        """(the settings, {model: _Server} of every server), kept as _cached keeps them."""
        def build():
            cfg = self.config()
            return cfg, self._looks(list(SERVERS), cfg)
        return self._cached("facts", build)

    def _gpu(self):
        """local_models.gpu_memory(), kept as _cached keeps it."""
        return self._cached("gpu", local_models.gpu_memory)

    def card(self) -> dict | None:
        """{"name", "used_gb", "total_gb"} of the graphics card, None when nothing says."""
        card = self._gpu()
        return card and {"name": card[0], "used_gb": round(card[1], 1), "total_gb": round(card[2], 1)}

    def rows(self) -> list[dict]:
        """One row for each model that the settings use or that is open; does not wait for a running acquire."""
        return [dict(row) for row in self._cached("rows", self._rows)]

    def _rows(self):
        cfg, facts = self._facts()
        loaded = self.inside.loaded()
        used = {"text": True, "voice": cfg["tts"]["voice_design_engine"] == "audiocpp",
                "speech": cfg["tts"]["clone_engine"] == "drama3"}
        rows = [self._row(model, cfg, server) for model, server in facts.items()
                if used[model] or server.ours or server.foreign]
        if loaded or cfg["tts"]["clone_engine"] == "qwen" or cfg["tts"]["voice_design_engine"] == "pytorch":
            in_use = self._in_use("inside")
            rows.append({"id": "inside", "name": NAMES["inside"], "uses": _USES["inside"], "where": "knyholos",
                         "state": self._phases.get("inside") or ("open" if loaded else "closed"), "gb": None,
                         "program": None, "address": None, "in_use": in_use, "can_close": loaded and not in_use,
                         "problem": None})
        return rows

    def _row(self, model, cfg, server):
        where, is_open, in_use = server.where, server.ours or server.foreign, self._in_use(model)
        if where == "online":
            state = "online"
        elif where == "self":
            answers = bool(server.host and server.port) and _connects(server.host, server.port, 1)
            state = "open" if answers else "not_answering"
        else:
            state = "open" if is_open else "closed"
        problem = None
        if where == "knyholos" and not is_open:
            problem = (_not_this_pc(server) if not server.this_pc else _port_taken(server) if server.taken
                       else _not_downloaded(model) if server.missing else None)
        section, key = _MODEL_IDS[model]
        model_id = cfg[section][key]
        return {"id": model, "name": NAMES[model], "uses": _USES[model], "where": where,
                "state": self._phases.get(model) or state, "gb": _gb(cfg)[model] if where == "knyholos" else None,
                "program": f"{_PROGRAMS[model]}, {model_id}" if where == "knyholos" else model_id, "address": server.address,
                "in_use": in_use, "can_close": server.ours and not in_use, "problem": problem}
