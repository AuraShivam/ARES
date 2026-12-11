"""Outcome-backed evaluation of ARES disruption exposure classifications."""

from collections import defaultdict

from .models import DisruptionImpactOutcome


POSITIVE_CLASSIFICATIONS = {
    "confirmed_operational_disruption",
    "confirmed_geographical_intersection",
    "potential_geographical_exposure",
    "indirect_supply_chain_dependency",
}
NEGATIVE_CLASSIFICATIONS = {"unaffected"}


def impact_validation_report():
    rows = list(DisruptionImpactOutcome.objects.select_related("disruption"))
    groups = defaultdict(list)
    for row in rows:
        groups[row.disruption.disruption_type or "unspecified"].append(row)

    by_hazard = []
    totals = {"true_positive": 0, "false_positive": 0, "false_negative": 0,
              "true_negative": 0, "unverified": 0, "insufficient_exposure_evidence": 0}
    for hazard, hazard_rows in sorted(groups.items()):
        counts = {key: 0 for key in totals}
        for row in hazard_rows:
            if row.outcome not in {"disrupted", "partially_disrupted", "not_disrupted"}:
                counts["unverified"] += 1
                continue
            if row.predicted_classification not in POSITIVE_CLASSIFICATIONS | NEGATIVE_CLASSIFICATIONS:
                counts["insufficient_exposure_evidence"] += 1
                continue
            predicted_positive = row.predicted_classification in POSITIVE_CLASSIFICATIONS
            observed_positive = row.outcome in {"disrupted", "partially_disrupted"}
            if predicted_positive and observed_positive:
                counts["true_positive"] += 1
            elif predicted_positive:
                counts["false_positive"] += 1
            elif observed_positive:
                counts["false_negative"] += 1
            else:
                counts["true_negative"] += 1
        for key in totals:
            totals[key] += counts[key]
        by_hazard.append({"hazard_type": hazard, **_metrics(counts)})

    return {
        "label": "VERIFIED IMPACT VALIDATION",
        "methodology_version": "ARES-GDACS-impact-validation-v1",
        "count": len(rows),
        **_metrics(totals),
        "by_hazard_type": by_hazard,
        "definitions": {
            "predicted_positive": sorted(POSITIVE_CLASSIFICATIONS),
            "predicted_negative": sorted(NEGATIVE_CLASSIFICATIONS),
            "observed_positive": ["disrupted", "partially_disrupted"],
            "observed_negative": ["not_disrupted"],
            "unknown_and_insufficient_records_excluded_from_precision_recall": True,
        },
        "limitations": [
            "These metrics use only approver-entered outcome records with source evidence.",
            "An unrecorded or unknown outcome is not treated as an unaffected facility.",
            "Exposure means ARES identified a geographic, dependency, or explicitly linked relationship; it does not prove hazard causation.",
            "Metrics should not be interpreted as validated until the labelled sample is representative for the hazard and geography.",
        ],
    }


def _metrics(counts):
    tp, fp = counts["true_positive"], counts["false_positive"]
    fn, tn = counts["false_negative"], counts["true_negative"]

    def ratio(numerator, denominator):
        return round(numerator / denominator, 4) if denominator else None

    known = tp + fp + fn + tn
    return {
        **counts,
        "labelled_comparable_outcomes": known,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "specificity": ratio(tn, tn + fp),
        "accuracy": ratio(tp + tn, known),
        "status": "measured" if known else "insufficient_verified_outcomes",
    }
