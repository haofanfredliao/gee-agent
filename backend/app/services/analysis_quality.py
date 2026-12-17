"""Quality assessment for supervised classification outputs."""

from backend.app.models.analysis_plan import AssessStep
from backend.app.models.workbench import ClassificationQuality, ClassSupport


def assess_quality(
    base: ClassificationQuality, criteria: AssessStep, counts: dict[int, int],
    accuracy: float | None, kappa: float | None,
) -> ClassificationQuality:
    limits = {key: value for key, value in criteria.model_dump().items()
              if key in {"min_accuracy", "min_kappa", "min_validation_per_class"} and value is not None}
    support = [ClassSupport(code=row.code, training=row.training, held_out=counts.get(row.code, 0))
               for row in base.class_support]
    findings = list(base.findings)
    coverage = limits.get("min_validation_per_class", 1)
    missing = [str(row.code) for row in support if row.held_out < coverage]
    if missing:
        findings.append(f"留出点不足的地类：{', '.join(missing)}。")
    if kappa is None and "min_kappa" in limits:
        findings.append("当前验证数据无法计算 Kappa。")

    if accuracy is None or missing or (kappa is None and "min_kappa" in limits):
        status = "insufficient_evidence"
    elif not limits:
        status = "measured"
    elif accuracy < limits.get("min_accuracy", 0) or (
        kappa is not None and kappa < limits.get("min_kappa", -1)
    ):
        status = "below_threshold"
    else:
        status = "pass"
    return base.model_copy(update={"status": status, "overall_accuracy": accuracy, "kappa": kappa,
                                   "thresholds": limits, "class_support": support, "findings": findings})
