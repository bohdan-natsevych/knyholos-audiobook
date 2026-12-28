"""Which process on this PC serves a server's address, and the card it uses: the stages of GET /api/runtime.

Nothing is sent to a server. psutil is imported on first use.
"""
import dataclasses
import socket
from typing import Dict
from urllib.parse import urlsplit

import devices


def runtime_stage(process=None, device=None, precision=None, detail=None) -> dict:
    return {"process": process, "device": device and dataclasses.asdict(device), "precision": precision, "detail": detail}


def _is_this_pc(host: str) -> bool:
    """Whether `host` of a server's address is this PC, as far as that can be told without a name server."""
    import psutil
    addresses = (address.address.split("%")[0] for of_card in psutil.net_if_addrs().values() for address in of_card)
    return host.startswith("127.") or host in {"localhost", "::1", socket.gethostname().lower(), *addresses}


def _listening_process(url: str) -> tuple[dict | None, str | None]:
    """The process {"pid", "name"} on this PC that serves `url`, or None and why it is not known. Sends it nothing."""
    try:
        import psutil
    except ImportError:
        return None, "psutil, which names the processes, is not installed."
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port or {"http": 80, "https": 443}[parts.scheme]
    except (ValueError, KeyError):
        host = None
    if not host:
        return None, "Its address in the settings is no URL."
    if not _is_this_pc(host):
        return None, f"It is on another machine ({host}), which does not say."
    try:
        found = [c for c in psutil.net_connections("tcp") if c.status == psutil.CONN_LISTEN and c.laddr.port == port
                 and (c.laddr.ip in (host, "0.0.0.0", "::") or host == "localhost" and c.laddr.ip in ("127.0.0.1", "::1"))]
    except psutil.Error:
        return None, "The system does not say which process serves its address."
    if not found:
        return None, f"It is not running: nothing listens on port {port}."
    # A server of this address goes before one of every address, as the system does it.
    pid = min(found, key=lambda c: c.laddr.ip in ("0.0.0.0", "::")).pid
    if not pid:
        return None, "The system does not say which process serves its address."
    try:
        name = psutil.Process(pid).name()
    except psutil.Error:
        name = None
    return {"pid": pid, "name": name}, None


def server_stages(urls: Dict[str, str]) -> Dict[str, dict]:
    """The stages of GET /api/runtime for these servers {stage: URL}."""
    processes = {stage: _listening_process(url) for stage, url in urls.items()}
    serving = any(process for process, _ in processes.values())
    of_process, cards = (devices.cards_of_processes(), devices.cards()) if serving else (None, None)

    def described(process, problem):
        if not process:
            return runtime_stage(detail=problem)
        uuids = sorted((of_process or {}).get(process["pid"], ()))
        if of_process is None or cards is None:
            return runtime_stage(process, detail="nvidia-smi does not answer, and the server does not say its device and precision.")
        if len(uuids) != 1 or uuids[0] not in cards:
            return runtime_stage(process, detail=(
                f"It uses {len(uuids)} GPUs: {', '.join(uuids)}." if len(uuids) > 1 else
                "nvidia-smi names no GPU for this process, and the server does not say its device and precision."))
        card = cards[uuids[0]]
        return runtime_stage(process, devices.Device(None, "cuda", card["name"], uuids[0], card["total_bytes"]), detail=(
            "The server does not say its precision, nor which part of its model is in RAM."))
    return {stage: described(*found) for stage, found in processes.items()}
