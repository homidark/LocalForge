from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from localforge.cli import _control_command
from localforge.config import Config
from localforge.core.hardware import (
    GPUInfo,
    HardwareProfile,
    _backend_for,
    _vendor_from,
    recommend_backend,
)
from localforge.core.tools import ToolRuntime
from localforge import features


class GpuVendorTests(unittest.TestCase):
    def test_vendor_detection_covers_nvidia_amd_intel_and_oem(self):
        self.assertEqual(_vendor_from("NVIDIA GeForce RTX 4090"), "nvidia")
        self.assertEqual(_vendor_from("AMD Radeon RX 7900 XTX"), "amd")
        self.assertEqual(_vendor_from("Intel(R) Arc(TM) A770 Graphics"), "intel")
        self.assertEqual(_vendor_from("Dell OEM Display Adapter"), "oem")

    def test_pci_vendor_id_wins_over_the_marketing_name(self):
        self.assertEqual(
            _vendor_from("OEM Card", r"PCI\VEN_10DE&DEV_2684"), "nvidia"
        )
        self.assertEqual(
            _vendor_from("OEM Card", r"PCI\VEN_1002&DEV_744C"), "amd"
        )
        self.assertEqual(
            _vendor_from("OEM Card", r"PCI\VEN_8086&DEV_56A0"), "intel"
        )

    def test_backend_choice_and_discrete_detection(self):
        self.assertEqual(_backend_for("nvidia", "RTX 4090"), "cuda")
        self.assertEqual(_backend_for("amd", "Radeon RX 7800"), "vulkan")
        self.assertEqual(_backend_for("intel", "Arc A770"), "vulkan")
        self.assertEqual(_backend_for("oem", "OEM Graphics"), "vulkan")

        discrete = GPUInfo("NVIDIA GeForce RTX 4070", 12.0, "nvidia", "cuda")
        integrated = GPUInfo("Intel(R) UHD Graphics 770", 0.5, "intel", "vulkan")
        software = GPUInfo("Microsoft Basic Display Adapter", 0.0, "oem", "cpu")
        self.assertTrue(discrete.is_discrete)
        self.assertFalse(integrated.is_discrete)
        self.assertTrue(integrated.is_integrated)
        self.assertTrue(software.is_software)

    def test_primary_gpu_prefers_discrete_even_with_unknown_vram(self):
        integrated = GPUInfo("Intel UHD Graphics", 1.0, "intel", "vulkan")
        discrete = GPUInfo("OEM Radeon Card", 0.0, "oem", "vulkan")
        profile = HardwareProfile(gpus=[integrated, discrete])
        self.assertIs(profile.primary_gpu(), discrete)

    def test_recommendation_and_candidates_for_every_vendor(self):
        cases = {
            "nvidia": ("cuda", "cuda"),
            "amd": ("vulkan", "rocm"),
            "intel": ("vulkan", "vulkan"),
            "oem": ("vulkan", "vulkan"),
        }
        for vendor, (recommended, first_candidate) in cases.items():
            gpu = GPUInfo(f"{vendor} GPU", 8.0, vendor, _backend_for(vendor, ""))
            profile = HardwareProfile(gpus=[gpu])
            self.assertEqual(recommend_backend(profile), recommended)
            self.assertEqual(profile.backend_candidates()[0], first_candidate)

    def test_no_gpu_or_software_adapter_uses_cpu(self):
        self.assertEqual(recommend_backend(HardwareProfile()), "cpu")
        profile = HardwareProfile(
            gpus=[GPUInfo("Microsoft Basic Display", 0.0, "oem", "cpu")]
        )
        self.assertEqual(recommend_backend(profile), "cpu")


@unittest.skipUnless(
    features.elevation_enabled(),
    "the retro edition has no DANGEROUS! mode",
)
class DangerousModeTests(unittest.TestCase):
    def test_danger_mode_is_accepted_and_persisted(self):
        with TemporaryDirectory() as directory:
            config = Config(path=Path(directory) / "config.json")
            config.set("agent_control", "danger")
            self.assertEqual(
                Config(path=Path(directory) / "config.json").get("agent_control"),
                "danger",
            )

    def test_danger_unlocks_writes_outside_the_workspace(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            outside = root / "system-ish"
            tools = ToolRuntime(workspace, {}, control="auto")
            target = outside / "note.txt"

            blocked = tools.execute(
                "write_file", {"path": str(target), "content": "hello"}
            )
            self.assertIn("blocked", blocked.output.lower())
            self.assertFalse(target.exists())

            tools.set_control("danger")
            self.assertTrue(tools.danger)
            self.assertTrue(tools._gate("write_file", {}))
            allowed = tools.execute(
                "write_file", {"path": str(target), "content": "hello"}
            )
            self.assertNotIn("blocked", allowed.output.lower())
            self.assertEqual(target.read_text(encoding="utf-8"), "hello")

    def test_danger_write_inside_workspace_still_works(self):
        with TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()
            tools = ToolRuntime(workspace, {}, control="danger")
            result = tools.execute(
                "write_file", {"path": "inside.txt", "content": "ok"}
            )
            self.assertNotIn("error", result.output.lower())
            self.assertEqual(
                (workspace / "inside.txt").read_text(encoding="utf-8"), "ok"
            )

    def test_cli_control_accepts_danger(self):
        with TemporaryDirectory() as directory:
            tools = ToolRuntime(Path(directory), {}, control="ask")
            message = _control_command(tools, "danger")
            self.assertIn("DANGEROUS!", message)
            self.assertEqual(tools.control, "danger")


if __name__ == "__main__":
    unittest.main()
