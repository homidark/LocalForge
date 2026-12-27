"""Render the main window offscreen to a PNG for visual review."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if os.environ.get("LOCALFORGE_OFFSCREEN") == "1":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from localforge.config import Config  # noqa: E402
from localforge.logbus import BUS, attach_stdlib  # noqa: E402
from localforge.ui.context import AppContext  # noqa: E402
from localforge.ui.main_window import MainWindow  # noqa: E402
from localforge.ui.theme import apply_theme  # noqa: E402


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "assets" / "preview.png"
    tab = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    width = int(sys.argv[3]) if len(sys.argv) > 3 else 1600
    height = int(width * 0.6)
    app = QApplication(sys.argv[:1])
    apply_theme(app)
    log = BUS
    attach_stdlib(log, "python")
    config = Config()
    ctx = AppContext.bootstrap(config, log)
    # The hardware probe runs in the background - wait for it so the capture
    # shows real CPU / RAM / GPU numbers instead of zeroes.
    ctx.wait_for_profile(20.0)
    win = MainWindow(ctx, log)
    win.showNormal()
    win.resize(width, height)
    win.show()

    # Fake some data so the capture shows a populated workbench.
    win.inspector.tabs.setCurrentIndex(tab)
    from localforge.core.hf import HFModel, ModelFile
    from localforge.core.recommend import score_file, best_fit

    samples = [
        ("Qwen/Qwen2.5-3B-Instruct-GGUF", 3.1, 1_240_000, 980),
        ("bartowski/Llama-3.2-3B-Instruct-GGUF", 3.2, 880_000, 740),
        ("microsoft/Phi-3.5-mini-instruct-GGUF", 3.8, 610_000, 520),
        ("google/gemma-2-2b-it-GGUF", 2.6, 720_000, 430),
        ("TheBloke/Mistral-7B-Instruct-v0.2-GGUF", 7.2, 1_900_000, 1600),
    ]
    models: list[HFModel] = []
    for repo, params, dl, likes in samples:
        m = HFModel(id=repo, downloads=dl, likes=likes, params_b=params,
                    pipeline_tag="text-generation", license="apache-2.0")
        m.files = [
            ModelFile(name=f"model-{q}.gguf", size=int(params * bits / 8 * 1.06 * 1024**3),
                      quant=q, is_gguf=True)
            for q, bits in (("Q4_K_M", 4.85), ("Q5_K_M", 5.7), ("Q8_0", 8.5))
        ]
        models.append(m)
    win.explorer.models = models
    win.explorer._fill_table(models)
    win.explorer._fill_picks(models)

    m = models[0]
    win.explorer.current = m
    from localforge.core.recommend import rank_model
    win.explorer.fits = rank_model(m, ctx.profile)
    win.explorer.detail_title.setText(m.short_name)
    win.explorer.detail_meta.setText(
        f"{m.id}   ·   dl 1.2M   ·   ♥ 980   ·   apache-2.0"
    )
    win.explorer._fill_files(win.explorer.fits)
    top = win.explorer.fits[0]
    win.explorer.budget.set_model(top.file.size_gb)
    win.explorer.verdict.setText(
        f"↳ {top.badge} · {top.file.quant} · {top.file.size_gb:.1f} GB · "
        f"~{top.tok_s:.1f} tok/s · score {top.score * 100:.0f}/100"
    )

    win.chat.transcript.add_block("user", "Give me a shell one-liner that lists the "
                                          "five largest files under C:\\Users.")
    win.chat.transcript.start_block("assistant", "cpu · ctx 4096")
    win.chat.transcript.finalize_block(
        "Here is a PowerShell pipeline that walks the tree and sorts by size:\n\n"
        "```powershell\nGet-ChildItem C:\\Users -Recurse -File -ErrorAction SilentlyContinue |\n"
        "  Sort-Object Length -Descending |\n"
        "  Select-Object -First 5 FullName, @{n='GB';e={[math]::Round($_.Length/1GB,2)}}\n```\n"
        "**Note:** `-ErrorAction SilentlyContinue` suppresses the protected-folder "
        "errors you will otherwise hit under `AppData`."
    )
    win.chat.transcript.add_tool("shell", "[exit 0]\nD:\\media\\backup.iso   3.81 GB", ok=True, elapsed=0.42)

    for _ in range(3):
        app.processEvents()

    win._tick()
    win.chat.model_combo.clear()
    win.chat.model_combo.addItem("Qwen2.5-3B-Instruct-Q4_K_M.gguf   [2.0 GB]", "demo")
    win.chat.model_combo.setEnabled(True)
    win.chat._update_state()

    from PySide6.QtCore import QTimer
    QTimer.singleShot(500, lambda: (win.grab().save(str(out), "PNG"), app.quit()))
    app.exec()
    print(f"saved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
