"""The GPU that models in this process run on, its precision and its memory, and what nvidia-smi knows of all cards.

resolve() decides it for the setting tts.device. torch counts the cards that CUDA_VISIBLE_DEVICES leaves, in an order of
its own, and nvidia-smi all of them: only the UUID names the same card in both. torch is imported on first use.
"""
import os
import re
import subprocess
import threading
from dataclasses import dataclass
from typing import Literal


class DeviceError(RuntimeError):
    """No model can run on the device of the settings; the message says why, and which devices there are."""


@dataclass(frozen=True)
class Device:
    index: int | None       # torch's; None for the CPU and for the card of another process
    kind: Literal["cuda", "cpu"]
    name: str
    uuid: str | None        # as nvidia-smi writes it
    total_bytes: int | None

    @property
    def torch_name(self) -> str:
        return "cpu" if self.kind == "cpu" else f"cuda:{self.index}"


CPU = Device(None, "cpu", "CPU", None, None)
NUMBER_BYTES = {"bfloat16": 2, "float32": 4}      # of each precision()

# CLAUDE CODE: Held by every load of a model in this process, the import of its library included. While transformers loads
# a model it changes torch for all threads: of two loads at a time one fails ("cannot import name ...", "Cannot copy out
# of meta tensor").
loading_a_model = threading.Lock()


def _cards() -> list[tuple[Device, str | None]]:
    """Every CUDA card that torch sees, with the reason why this PyTorch cannot use it, or None.
    CLAUDE CODE: Polls ask this, so it calls nothing that makes a CUDA context, which takes 0.1-0.5 GB of the card."""
    try:
        import torch
    except ImportError:
        return []
    if torch.version.hip or not torch.cuda.is_available():
        return []
    # "sm_86" is compute capability 8.6, whose kernels run on every later card of the same major version.
    built_for = [divmod(int(arch[1]), 10) for arch in
                 (re.fullmatch(r"sm_(\d+)", name) for name in torch.cuda.get_arch_list()) if arch]
    found = []
    for index in range(torch.cuda.device_count()):
        card = torch.cuda.get_device_properties(index)
        uuid = str(card.uuid)
        device = Device(index, "cuda", card.name, uuid if uuid.startswith("GPU-") else f"GPU-{uuid}", card.total_memory)
        usable = any(major == card.major and minor <= card.minor for major, minor in built_for)
        found.append((device, None if usable else
                      f"PyTorch {torch.__version__} has no kernels for its compute capability {card.major}.{card.minor}"))
    return found


def usable() -> list[Device]:
    """The devices that a TTS model can run on."""
    return [device for device, problem in _cards() if not problem]


def _why_no_card() -> str:
    from config_store import not_available
    try:
        import torch
    except ImportError:
        return "PyTorch is not installed"
    if torch.version.hip:
        return not_available("ROCm")
    if not torch.version.cuda:
        mps = getattr(torch.backends, "mps", None)
        return (f"PyTorch {torch.__version__} is a build without CUDA"
                + (f", and {not_available('MPS')}" if mps and mps.is_available() else ""))
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    return (f"PyTorch {torch.__version__} finds no NVIDIA GPU: check its driver"
            + (f", and CUDA_VISIBLE_DEVICES, which is {visible!r}" if visible is not None else ""))


def resolve(setting: str) -> Device:
    """The device of the setting tts.device: "auto" is the first usable card. Raises DeviceError when it cannot be
    used; nothing stands in for it."""
    import config_store
    if not config_store.is_device(setting):
        raise DeviceError(config_store.not_available(setting))
    cards = _cards()
    for device, problem in cards:
        if not problem and setting in ("auto", device.torch_name):
            return device
    there = "; ".join(f"{device.torch_name} ({device.name}{': ' + problem if problem else ''})" for device, problem in cards)
    if setting == "auto" or not cards:
        raise DeviceError(f"Qwen models in Alexandria need an NVIDIA GPU: {there or _why_no_card()}.")
    raise DeviceError(f"The device {setting} of the settings cannot be used. This PC has: {there}. Choose another Device "
                      "in Setup.")


def precision(device: Device) -> Literal["bfloat16", "float32"]:
    """What a model on `device` computes in. It makes a CUDA context there: ask only for a model that is to be loaded.
    CLAUDE CODE: float32 for a card without bfloat16 of its own: float16 has not the range of the bfloat16 that the
    Qwen models are trained in, and numbers over it turn into infinity."""
    if device.kind == "cpu":
        return "float32"
    import torch
    with torch.cuda.device(device.index):       # is_bf16_supported asks the current device
        return "bfloat16" if torch.cuda.is_bf16_supported(including_emulation=False) else "float32"


def own_memory(device: Device) -> dict[str, int]:
    """The bytes of `device` that this process has `reserved`, and those of them that are `allocated`."""
    if device.kind == "cpu":
        return {"reserved": 0, "allocated": 0}
    import torch
    return {"reserved": torch.cuda.memory_reserved(device.index), "allocated": torch.cuda.memory_allocated(device.index)}


def memory(device: Device) -> dict[str, int | None]:
    """own_memory and the bytes of `device` that are `free` for every process (None: unknown). It makes a CUDA context
    there, so polls ask nvidia-smi (cards)."""
    if device.kind == "cpu":
        try:
            import psutil
            free = psutil.virtual_memory().available
        except ImportError:
            free = None
    else:
        import torch
        free = torch.cuda.mem_get_info(device.index)[0]
    return {"free": free, **own_memory(device)}


def _ask_nvidia_smi(query: str) -> list[list[str]] | None:
    """The rows of the reply to a query of nvidia-smi; None when it does not answer."""
    fields = query.split("=")[1].count(",")
    try:
        reply = subprocess.run(["nvidia-smi", f"--query-{query}", "--format=csv,noheader,nounits"], capture_output=True,
                               text=True, timeout=3, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    rows = [[cell.strip() for cell in line.split(",", fields)] for line in reply.splitlines()]
    return [row for row in rows if len(row) == fields + 1]


def cards() -> dict[str, dict] | None:
    """{uuid: {"name", "used_bytes", "total_bytes"}} of every NVIDIA card of this PC, by all programs; None when
    nvidia-smi does not answer. A number that it does not know is None."""
    def number(mib):
        return int(mib) * 1024 ** 2 if mib.isdecimal() else None
    rows = _ask_nvidia_smi("gpu=uuid,memory.used,memory.total,name")
    return None if rows is None else {uuid: {"name": name, "used_bytes": number(used), "total_bytes": number(total)}
                                      for uuid, used, total, name in rows}


def cards_of_processes() -> dict[int, set[str]] | None:
    """{pid: the uuids of the cards that the process uses}; None when nvidia-smi does not answer."""
    rows = _ask_nvidia_smi("compute-apps=pid,gpu_uuid")
    if rows is None:
        return None
    found = {}
    for pid, uuid in rows:
        if pid.isdecimal():
            found.setdefault(int(pid), set()).add(uuid)
    return found
