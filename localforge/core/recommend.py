"""Model fit scoring: match HF GGUF files against the local hardware budget."""

from __future__ import annotations

from dataclasses import dataclass, field

from .hardware import HardwareProfile
from .hf import HFModel, ModelFile, parse_quant

# Effective bits-per-weight incl. scale/min/max overhead, and quality retention
# relative to an FP16 baseline (empirical community numbers).
QUANT_PROFILE: dict[str, tuple[float, float]] = {
    "IQ1_S": (1.75, 0.55), "IQ1_M": (2.00, 0.62),
    "IQ2_XXS": (2.20, 0.70), "IQ2_XS": (2.40, 0.74), "IQ2_S": (2.55, 0.78), "IQ2_M": (2.70, 0.80),
    "Q2_K": (2.90, 0.82), "Q2_K_S": (2.80, 0.81),
    "IQ3_XXS": (3.05, 0.84), "IQ3_XS": (3.20, 0.86), "IQ3_S": (3.45, 0.88), "IQ3_M": (3.60, 0.89),
    "Q3_K_S": (3.40, 0.88), "Q3_K_M": (3.90, 0.90), "Q3_K_L": (4.25, 0.91),
    "IQ4_XS": (4.25, 0.93), "IQ4_NL": (4.50, 0.94),
    "Q4_0": (4.55, 0.93), "Q4_1": (5.00, 0.94),
    "Q4_K_S": (4.60, 0.94), "Q4_K_M": (4.85, 0.955),
    "Q5_0": (5.55, 0.965), "Q5_1": (6.00, 0.97),
    "Q5_K_S": (5.55, 0.965), "Q5_K_M": (5.70, 0.972),
    "Q6_K": (6.60, 0.985),
    "Q8_0": (8.50, 0.995),
    "F16": (16.0, 1.0), "BF16": (16.0, 1.0), "FP16": (16.0, 1.0),
    "F32": (32.0, 1.0), "FP32": (32.0, 1.0),
}

PREFERRED = ("Q4_K_M", "Q5_K_M", "Q4_K_S", "Q5_K_S", "Q6_K", "Q8_0")


def quant_bits(quant: str) -> float:
    return QUANT_PROFILE.get(quant.upper(), (4.85, 0.95))[0]


def quant_quality(quant: str) -> float:
    return QUANT_PROFILE.get(quant.upper(), (4.85, 0.95))[1]


def estimate_size_gb(params_b: float | None, quant: str) -> float:
    """Fallback size estimate when the hub does not report blob sizes."""
    if not params_b:
        return 0.0
    bits = quant_bits(quant)
    return params_b * bits / 8.0 * 1.06  # + tensor/metadata overhead


@dataclass
class Fit:
    model_id: str
    file: ModelFile
    verdict: str = "NO"          # FAST | HYBRID | CPU | NO
    score: float = 0.0
    quality: float = 0.0
    tok_s: float = 0.0
    size_gb: float = 0.0
    headroom_gb: float = 0.0
    reasons: list[str] = field(default_factory=list)

    @property
    def badge(self) -> str:
        return {
            "FAST": "GPU-FAST",
            "HYBRID": "GPU+CPU",
            "CPU": "CPU-FIT",
            "NO": "OVER BUDGET",
        }.get(self.verdict, self.verdict)


def score_file(model_id: str, f: ModelFile, prof: HardwareProfile,
               params_hint: float | None = None) -> Fit:
    quant = f.quant or parse_quant(f.name)
    size = f.size_gb or estimate_size_gb(params_hint, quant)
    fit = Fit(model_id=model_id, file=f, quality=quant_quality(quant),
              size_gb=round(size, 2))

    budget = prof.max_budget_gb if prof.max_budget_gb > 0 else 1.0
    headroom = budget - size
    fit.headroom_gb = round(headroom, 2)
    fit.tok_s = prof.tokens_per_second_estimate(size) if size > 0 else 0.0

    has_vram = prof.fast_budget_gb >= 0.5
    if has_vram and size <= prof.fast_budget_gb:
        fit.verdict = "FAST"
        fit.reasons.append(f"Resident in {prof.fast_budget_gb:.1f} GB VRAM")
    elif size <= prof.max_budget_gb:
        fit.verdict = "HYBRID" if has_vram else "CPU"
        if has_vram:
            fit.reasons.append(
                f"Spills to system RAM ({size:.1f} GB vs {prof.fast_budget_gb:.1f} GB VRAM)"
            )
        else:
            fit.reasons.append(
                f"CPU-resident in {size:.1f} GB of the {budget:.1f} GB RAM budget"
            )
    else:
        fit.verdict = "NO"
        fit.reasons.append(f"Needs {size:.1f} GB, budget is {budget:.1f} GB")

    # Speed normalised against a 20 tok/s reference.
    speed = max(0.0, min(1.0, fit.tok_s / 20.0))
    # Fit quality: full credit under 80% budget, decays to zero at 115%.
    ratio = size / budget if budget else 9.0
    if ratio <= 0.80:
        fit_score = 1.0
    elif ratio >= 1.15:
        fit_score = 0.0
    else:
        fit_score = 1.0 - (ratio - 0.80) / 0.35

    bonus = 0.06 if quant in PREFERRED else 0.0
    fit.score = 0.42 * fit.quality + 0.30 * speed + 0.28 * fit_score + bonus
    if fit.verdict == "NO":
        # When nothing fits, prefer the smallest overshoot over the prettiest quant.
        fit.score = max(0.0, 0.35 * fit.quality + 0.30 * speed - 0.10 * ratio)
    fit.score = round(fit.score, 4)

    fit.reasons.append(f"~{fit.tok_s:.1f} tok/s estimated decode on this machine")
    fit.reasons.append(f"{quant or 'unknown'} keeps ~{fit.quality * 100:.1f}% of FP16 quality")
    if f.size == 0:
        fit.reasons.append("size estimated from parameter count (hub did not report blob size)")
    return fit


def rank_model(model: HFModel, prof: HardwareProfile) -> list[Fit]:
    files = model.gguf_files
    if not files and model.params_b:
        # Search results carry no blob list: score a canonical quant ladder so the
        # explorer can still rank models before the file list is resolved.
        files = [
            ModelFile(name=f"{model.short_name}-{q}.gguf", size=0, quant=q, is_gguf=True)
            for q in ("Q4_K_M", "Q5_K_M", "Q6_K", "Q8_0")
        ]
    if not files:
        return []
    fits = [score_file(model.id, f, prof, model.params_b) for f in files]
    fits.sort(key=lambda x: x.score, reverse=True)
    return fits


def best_fit(model: HFModel, prof: HardwareProfile) -> Fit | None:
    ranked = rank_model(model, prof)
    usable = [f for f in ranked if f.verdict != "NO"]
    return (usable or ranked)[0] if ranked else None


def recommend_models(models: list[HFModel], prof: HardwareProfile,
                     limit: int = 12) -> list[tuple[HFModel, Fit]]:
    """Rank whole models by their best fitting quantization."""
    scored: list[tuple[HFModel, Fit]] = []
    for m in models:
        fit = best_fit(m, prof)
        if fit:
            scored.append((m, fit))
    scored.sort(key=lambda pair: pair[1].score, reverse=True)
    return scored[:limit]
