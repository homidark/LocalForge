"""Hardware probing and inference-capacity budgeting."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from ..logbus import LogBus


def _run(cmd: list[str], timeout: float = 6.0) -> str:
    try:
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=flags,
            encoding="utf-8",
            errors="replace",
        )
        return (out.stdout or "").strip()
    except Exception:
        return ""


def _powershell(script: str, timeout: float = 8.0) -> str:
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        system_root = os.environ.get("SystemRoot") or r"C:\Windows"
        fallback = (
            Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0"
            / "powershell.exe"
        )
        if not fallback.exists():
            return ""
        exe = str(fallback)
    return _run([exe, "-NoProfile", "-NonInteractive", "-Command", script], timeout)


@dataclass
class GPUInfo:
    name: str
    vram_gb: float
    vendor: str = "unknown"          # nvidia | amd | intel | apple | oem | unknown
    backend: str = "cpu"             # cuda | rocm | vulkan | sycl | openvino | metal | cpu
    source: str = ""
    pci_id: str = ""

    @property
    def vendor_label(self) -> str:
        return {
            "nvidia": "NVIDIA",
            "amd": "AMD",
            "intel": "INTEL",
            "apple": "APPLE",
            "oem": "OEM",
        }.get(self.vendor, "UNKNOWN")

    @property
    def is_software(self) -> bool:
        low = self.name.lower()
        return any(
            hint in low
            for hint in (
                "basic display", "basic render", "remote display", "virtual",
                "vmware", "hyper-v", "citrix", "parsec", "indirect display",
                "qxl", "bochs",
            )
        )

    @property
    def is_integrated(self) -> bool:
        low = self.name.lower()
        if any(
            hint in low
            for hint in (
                "rtx", "gtx", "quadro", "geforce", "radeon rx", "rx ",
                "radeon pro", "arc a", "arc b", "instinct", "data center",
            )
        ):
            return False
        return any(
            hint in low
            for hint in (
                "integrated", "uhd", "hd graphics", "iris", "radeon graphics",
                "vega", "apu", "basic display", "virtual", "vmware", "hyper-v",
            )
        )

    @property
    def is_discrete(self) -> bool:
        return (
            self.vendor in ("nvidia", "amd", "intel", "oem")
            and not self.is_software
            and not self.is_integrated
        )


@dataclass
class HardwareProfile:
    cpu_name: str = "unknown"
    physical_cores: int = 0
    logical_cores: int = 0
    ram_total_gb: float = 0.0
    ram_available_gb: float = 0.0
    disk_free_gb: float = 0.0
    gpus: list[GPUInfo] = field(default_factory=list)
    os_name: str = ""

    # derived
    vram_gb: float = 0.0
    ram_bandwidth_gbs: float = 20.0
    usable_ram_gb: float = 0.0
    fast_budget_gb: float = 0.0     # fits fully in VRAM (or fast memory)
    max_budget_gb: float = 0.0      # VRAM + CPU offload / system RAM

    def primary_gpu(self) -> GPUInfo | None:
        if not self.gpus:
            return None
        discrete = [
            gpu for gpu in self.gpus if gpu.is_discrete and not gpu.is_software
        ]
        if discrete:
            return max(discrete, key=lambda g: g.vram_gb)
        return max(self.gpus, key=lambda g: g.vram_gb)

    def tokens_per_second_estimate(self, size_gb: float) -> float:
        """Rough decode-rate model: bandwidth bound, ~55% efficiency."""
        if size_gb <= 0:
            return 0.0
        bw = self.ram_bandwidth_gbs
        if self.vram_gb >= 4 and size_gb <= self.vram_gb * 0.9:
            gpu = self.primary_gpu()
            bw = max(bw, _gpu_bandwidth(gpu))
        eff = 0.55 if bw < 60 else 0.45
        return max(0.2, (bw / size_gb) * eff)

    def verdict_for(self, size_gb: float) -> str:
        if size_gb <= self.fast_budget_gb:
            return "FAST"
        if size_gb <= self.max_budget_gb:
            return "HYBRID"
        return "NO"

    def backend_candidates(self) -> list[str]:
        """Installed-runtime candidates for the detected GPU, best first."""
        gpu = self.primary_gpu()
        if gpu is None or gpu.is_software:
            return ["cpu"]
        if gpu.vendor == "nvidia":
            return ["cuda", "vulkan", "cpu"]
        if gpu.vendor == "amd":
            return ["rocm", "vulkan", "cpu"]
        if gpu.vendor == "intel":
            return ["vulkan", "sycl", "openvino", "cpu"]
        if gpu.vendor == "apple":
            return ["metal", "cpu"]
        # OEM rebrands and unknown PCI adapters use the portable Vulkan path.
        return ["vulkan", "cpu"]

    def summary(self) -> str:
        gpu = self.primary_gpu()
        if gpu:
            gpu_txt = (
                f"{gpu.name} [{gpu.vendor_label}/{gpu.backend.upper()}] "
                f"/ {gpu.vram_gb:.0f} GB"
            )
        else:
            gpu_txt = "none"
        return (
            f"{self.cpu_name} | {self.physical_cores}C/{self.logical_cores}T | "
            f"RAM {self.ram_total_gb:.1f} GB | GPU {gpu_txt} | "
            f"budget {self.max_budget_gb:.1f} GB"
        )


def _gpu_bandwidth(gpu: GPUInfo | None) -> float:
    if gpu is None:
        return 20.0
    name = gpu.name.lower()
    table = {
        "4090": 1008, "4080": 717, "4070": 504, "4060": 272,
        "3090": 936, "3080": 760, "3070": 448, "3060": 360,
        "2080": 448, "2070": 448, "1660": 192, "1650": 128,
        "a100": 1555, "h100": 3350, "a6000": 768, "l40": 864,
        "7900": 960, "7800": 624, "7700": 432, "7600": 288,
        "6900": 512, "6800": 512, "6700": 384, "6600": 224,
    }
    for key, bw in table.items():
        if key in name:
            return float(bw)
    if gpu.vendor == "nvidia":
        return 400.0
    if gpu.vendor == "amd":
        return 350.0
    if gpu.vendor == "intel":
        return 120.0 if "arc" in name else 60.0
    if gpu.vendor == "apple":
        return 200.0
    if gpu.vendor == "oem" and not gpu.is_integrated:
        return 300.0
    return 60.0  # integrated GPUs share system memory


def _cim_inventory() -> dict:
    """One PowerShell round-trip for CPU, video controllers and real VRAM.

    ``AdapterRAM`` is a 32-bit WMI field, so it wraps above 4 GB.  The display
    class registry keeps a 64-bit ``HardwareInformation.qwMemorySize`` value for
    every adapter - NVIDIA, AMD, Intel and OEM cards - which is what we use for
    the VRAM figure whenever it is available.
    """
    if os.name != "nt":
        return {}
    class_key = (
        r"HKLM:\SYSTEM\CurrentControlSet\Control\Class"
        r"\{4d36e968-e325-11ce-bfc1-08002be10318}"
    )
    script = (
        "$g = @(Get-CimInstance Win32_VideoController | "
        "Select-Object Name,AdapterRAM,VideoProcessor,PNPDeviceID,"
        "AdapterCompatibility,DriverVersion,Status); "
        "$v = @{}; "
        f"Get-ChildItem '{class_key}' -ErrorAction SilentlyContinue | "
        "ForEach-Object { "
        "$p = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue; "
        "if ($p -and $p.DriverDesc) { "
        "$q = $p.'HardwareInformation.qwMemorySize'; "
        "if ($q -ne $null) { "
        "if ($q -is [byte[]]) { "
        "if ($q.Length -ge 8) { $q = [BitConverter]::ToUInt64($q, 0) } "
        "else { $q = 0 } }; "
        "$v[$p.DriverDesc] = [double]$q } } }; "
        "[pscustomobject]@{cpu=(Get-CimInstance Win32_Processor).Name; "
        "gpus=$g; vram=$v} | ConvertTo-Json -Compress -Depth 4"
    )
    raw = _powershell(script)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


_PCI_VENDORS = {
    "10de": "nvidia",
    "1002": "amd",
    "1022": "amd",
    "8086": "intel",
    "8087": "intel",
    "1af4": "oem",       # virtio / cloud virtual GPU
    "15ad": "oem",       # VMware
    "1414": "oem",       # Microsoft basic display
    "1b36": "oem",       # QXL
    "1234": "oem",       # Bochs
    "80ee": "oem",       # VirtualBox
    "1ae0": "oem",       # Google
}

_INTEGRATED_HINTS = (
    "integrated", "uhd", "hd graphics", "iris", "radeon graphics", "vega",
    "apu", "basic display", "virtual", "vmware", "hyper-v", "remote",
)
_DISCRETE_HINTS = (
    "rtx", "gtx", "quadro", "geforce", "radeon rx", "rx ", "radeon pro",
    "arc a", "arc b", "instinct", "data center",
)


def _vendor_from(name: str, pnp_id: str = "", compatibility: str = "") -> str:
    low = f"{name} {compatibility}".lower()
    pnp = (pnp_id or "").upper()
    if "VEN_" in pnp:
        code = pnp.split("VEN_", 1)[1][:4].lower()
        if code in _PCI_VENDORS:
            return _PCI_VENDORS[code]
    if any(k in low for k in ("nvidia", "geforce", "quadro", "rtx", "gtx")):
        return "nvidia"
    if any(k in low for k in ("amd", "radeon", "ati ", "firepro")):
        return "amd"
    if any(k in low for k in ("intel", "arc ", "iris", "uhd", "hd graphics")):
        return "intel"
    if any(k in low for k in ("apple", "m1", "m2", "m3", "m4")):
        return "apple"
    return "oem"


def _is_integrated_name(name: str) -> bool:
    low = name.lower()
    if any(hint in low for hint in _DISCRETE_HINTS):
        return False
    return any(hint in low for hint in _INTEGRATED_HINTS)


def _backend_for(vendor: str, name: str) -> str:
    low = name.lower()
    if any(hint in low for hint in ("basic display", "basic render", "virtual",
                                    "vmware", "hyper-v", "remote", "qxl", "bochs")):
        return "cpu"
    if vendor == "nvidia":
        return "cuda"
    if vendor == "amd":
        return "rocm" if ("instinct" in low or "mi2" in low or "mi3" in low) else "vulkan"
    if vendor == "intel":
        return "vulkan"
    if vendor == "apple":
        return "metal"
    return "vulkan"


def _registry_vram_gb(inventory: dict, name: str) -> float:
    table = (inventory or {}).get("vram") or {}
    if not isinstance(table, dict):
        return 0.0
    wanted = name.strip().lower()
    for key, value in table.items():
        if not isinstance(key, str):
            continue
        candidate = key.strip().lower()
        if candidate == wanted or candidate in wanted or wanted in candidate:
            try:
                size = float(value)
            except (TypeError, ValueError):
                continue
            if size > 0:
                return size / (1024 ** 3)
    return 0.0


def _same_gpu_name(left: str, right: str) -> bool:
    a = " ".join(left.lower().split())
    b = " ".join(right.lower().split())
    return bool(a and b) and (a == b or a in b or b in a)


def _find_nvidia_smi() -> str | None:
    found = shutil.which("nvidia-smi")
    if found:
        return found
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    for candidate in (
        Path(system_root) / "System32" / "nvidia-smi.exe",
        Path(r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


def _detect_cpu(inventory: dict) -> tuple[str, int, int]:
    name = str(inventory.get("cpu") or "").strip()
    if not name:
        name = platform.processor() or "CPU"
    phys = psutil.cpu_count(logical=False) or 1
    logi = psutil.cpu_count(logical=True) or phys
    return name.strip(), phys, logi


def _detect_gpus(log: LogBus, inventory: dict | None = None) -> list[GPUInfo]:
    """Detect every GPU, including hybrid Intel + NVIDIA/AMD laptops.

    NVIDIA is read from nvidia-smi (authoritative VRAM), while AMD, Intel and
    OEM adapters come from WMI with the 64-bit display-class registry value.
    The previous code returned immediately after nvidia-smi, which hid Intel
    integrated GPUs on hybrid machines.
    """
    gpus: list[GPUInfo] = []

    smi = _find_nvidia_smi()
    if smi:
        raw = _run([
            smi,
            "--query-gpu=name,memory.total",
            "--format=csv,noheader,nounits",
        ])
        for line in raw.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2:
                try:
                    gpus.append(GPUInfo(
                        name=parts[0],
                        vram_gb=round(float(parts[1]) / 1024.0, 2),
                        vendor="nvidia",
                        backend="cuda",
                        source="nvidia-smi",
                    ))
                except ValueError:
                    pass

    # Windows CIM inventory gathered alongside the CPU probe.
    items = (inventory or {}).get("gpus") or []
    if isinstance(items, dict):
        items = [items]
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "GPU").strip()
        pnp = str(item.get("PNPDeviceID") or "")
        compatibility = str(item.get("AdapterCompatibility") or "")
        vendor = _vendor_from(name, pnp, compatibility)
        if any(_same_gpu_name(k.name, name) for k in gpus):
            continue

        vram = _registry_vram_gb(inventory or {}, name)
        if vram <= 0:
            vram = float(item.get("AdapterRAM") or 0) / (1024 ** 3)
            # AdapterRAM is a 32-bit field and wraps on large cards.
            if vram <= 0 or vram > 64:
                vram = 0.0

        gpus.append(GPUInfo(
            name=name,
            vram_gb=round(vram, 2),
            vendor=vendor,
            backend=_backend_for(vendor, name),
            source="wmi",
            pci_id=pnp,
        ))

    # Discrete first, then the adapter with the most VRAM.
    gpus.sort(key=lambda g: (not g.is_discrete, -g.vram_gb, g.name.lower()))
    return gpus


def probe(log: LogBus | None = None) -> HardwareProfile:
    log = log or LogBus()
    inventory = _cim_inventory()
    cpu_name, phys, logi = _detect_cpu(inventory)
    mem = psutil.virtual_memory()
    gpus = _detect_gpus(log, inventory)

    model_dir = Path(os.environ.get("LOCALFORGE_MODEL_DIR") or os.path.expanduser("~"))
    try:
        usage = shutil.disk_usage(model_dir)
        disk_free = usage.free / (1024 ** 3)
    except Exception:
        disk_free = 0.0

    prof = HardwareProfile(
        cpu_name=cpu_name,
        physical_cores=phys,
        logical_cores=logi,
        ram_total_gb=round(mem.total / (1024 ** 3), 2),
        ram_available_gb=round(mem.available / (1024 ** 3), 2),
        disk_free_gb=round(disk_free, 2),
        gpus=gpus,
        os_name=f"{platform.system()} {platform.release()} ({platform.machine()})",
    )

    vram = sum(
        g.vram_gb for g in gpus if g.is_discrete and not g.is_software
    )
    if vram == 0:
        vram = sum(g.vram_gb for g in gpus if not g.is_software)
    prof.vram_gb = round(vram, 2)

    # Bandwidth heuristic for the CPU path.
    bw = 20.0
    if prof.physical_cores >= 8:
        bw = 32.0
    if prof.ram_total_gb >= 32:
        bw = max(bw, 40.0)
    prof.ram_bandwidth_gbs = bw

    # Leave headroom for Windows, the UI, and KV cache growth.
    prof.usable_ram_gb = round(max(1.0, prof.ram_total_gb * 0.62), 2)
    fast = vram * 0.90 if vram >= 2 else 0.0
    prof.fast_budget_gb = round(fast, 2)
    prof.max_budget_gb = round(min(fast + prof.usable_ram_gb, prof.ram_total_gb * 0.80), 2)

    log.info("hardware", prof.summary())
    for g in gpus:
        log.debug("hardware", f"gpu: {g.name} vram={g.vram_gb} backend={g.backend} src={g.source}")
    return prof


def live_stats(model_dir: Path | None = None) -> dict[str, float]:
    mem = psutil.virtual_memory()
    cpu = psutil.cpu_percent(interval=None)
    stats = {
        "cpu": float(cpu),
        "ram_used_gb": round((mem.total - mem.available) / (1024 ** 3), 2),
        "ram_total_gb": round(mem.total / (1024 ** 3), 2),
        "ram_pct": float(mem.percent),
        "disk_free_gb": 0.0,
    }
    try:
        usage = shutil.disk_usage(model_dir or Path.home())
        stats["disk_free_gb"] = round(usage.free / (1024 ** 3), 2)
    except Exception:
        pass
    return stats


def recommend_backend(prof: HardwareProfile) -> str:
    gpu = prof.primary_gpu()
    if gpu is None or gpu.is_software:
        return "cpu"
    if gpu.vendor == "nvidia":
        return "cuda"
    if gpu.vendor == "amd":
        # ROCm/HIP Windows builds are optional; Vulkan works on every AMD GPU.
        return "vulkan"
    if gpu.vendor == "intel":
        # Vulkan runs on Intel integrated and Arc; OpenVINO is an optional extra.
        return "vulkan"
    if gpu.vendor == "apple":
        return "metal"
    # OEM rebrands and unknown adapters: Vulkan is the portable choice.
    return "vulkan"
