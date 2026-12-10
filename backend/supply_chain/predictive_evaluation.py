"""Chronological, reproducible evaluation for ARES advisory prediction models."""

import hashlib
import json
import logging
import math
import time
from collections import defaultdict
from datetime import timedelta

import numpy as np
import pandas as pd
from django.utils import timezone
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import Pipeline

from .demand_forecast import (
    LOOKBACK_DAYS,
    MIN_HISTORY_DAYS,
    MIN_ISSUE_DAYS,
    MODEL_VERSION as DEMAND_MODEL_VERSION,
    _fit_and_forecast,
    _series_for_material,
)
from .models import InventoryMovement, PredictiveEvaluationRun, Shipment
from .predictive_risk import (
    FEATURE_COLUMNS,
    MIN_LATE_ROWS_FOR_DURATION,
    MIN_ROWS_PER_CLASS,
    MIN_TRAINING_ROWS,
    MODEL_VERSION as SHIPMENT_MODEL_VERSION,
    _conditional_delay,
    _delay_days,
    _features_for,
    _fit_delay_regressor,
    _order_date,
    _preprocessor,
    _verified_deliveries,
)


LOGGER = logging.getLogger("ares.models")
EVALUATION_VERSION = "ARES chronological evaluation v2"
SHIPMENT_TRAIN_FRACTION = 0.8
MIN_HOLDOUT_ROWS_PER_CLASS = 5
DEMAND_HOLDOUT_DAYS = 90
DEMAND_ROLLING_ORIGIN_OFFSETS = (150, 120, 90)
DEMAND_ROLLING_MIN_FOLDS = 2
MIN_DEMAND_MATERIALS = 3
DEMAND_HORIZONS = (7, 30, 90)


def _fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _round(value, digits=4):
    return round(float(value), digits)


def _binary_metrics(labels, probabilities):
    """Return discrimination and calibration diagnostics without hiding small samples."""
    y = np.asarray(labels, dtype=int)
    probabilities = np.clip(np.asarray(probabilities, dtype=float), 1e-6, 1 - 1e-6)
    predicted = (probabilities >= 0.5).astype(int)
    positives = int(np.sum(y == 1))
    negatives = int(np.sum(y == 0))
    true_positive = int(np.sum((y == 1) & (predicted == 1)))
    true_negative = int(np.sum((y == 0) & (predicted == 0)))
    false_positive = int(np.sum((y == 0) & (predicted == 1)))
    false_negative = int(np.sum((y == 1) & (predicted == 0)))
    precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0
    recall = true_positive / positives if positives else None
    specificity = true_negative / negatives if negatives else None
    f1 = 2 * precision * recall / (precision + recall) if recall is not None and precision + recall else 0.0

    bins = []
    ece = 0.0
    for index in range(5):
        lower, upper = index / 5, (index + 1) / 5
        mask = (probabilities >= lower) & ((probabilities < upper) if index < 4 else (probabilities <= upper))
        count = int(mask.sum())
        if not count:
            continue
        mean_predicted = float(probabilities[mask].mean())
        observed = float(y[mask].mean())
        ece += count / len(y) * abs(mean_predicted - observed)
        bins.append({
            "lower_bound": lower,
            "upper_bound": upper,
            "count": count,
            "mean_predicted_probability": _round(mean_predicted),
            "observed_late_rate": _round(observed),
        })

    return {
        "sample_count": int(len(y)),
        "late_count": positives,
        "on_time_count": negatives,
        "accuracy": _round(float(np.mean(predicted == y))),
        "balanced_accuracy": _round((recall + specificity) / 2) if recall is not None and specificity is not None else None,
        "precision": _round(precision),
        "recall": _round(recall) if recall is not None else None,
        "f1": _round(f1),
        "roc_auc": _round(roc_auc_score(y, probabilities)) if len(np.unique(y)) == 2 else None,
        "brier_score": _round(float(np.mean((probabilities - y) ** 2))),
        "log_loss": _round(float(-np.mean(y * np.log(probabilities) + (1 - y) * np.log(1 - probabilities)))),
        "expected_calibration_error": _round(ece),
        "calibration_bins": bins,
        "confusion_matrix": {
            "true_on_time": true_negative,
            "false_late_alarm": false_positive,
            "missed_late": false_negative,
            "correctly_predicted_late": true_positive,
        },
    }


def _relative_improvement(baseline, model):
    if baseline is None or model is None or baseline <= 0:
        return None
    return _round((baseline - model) / baseline * 100)


def _shipment_evaluation(as_of_date):
    deliveries = []
    for shipment in _verified_deliveries():
        order_date = _order_date(shipment)
        verified_date = timezone.localtime(shipment.delivery_outcome_verified_at).date()
        if (
            verified_date > as_of_date
            or shipment.actual_delivery_date > as_of_date
            or shipment.eta > as_of_date
            or shipment.eta < order_date
            or shipment.actual_delivery_date < order_date
        ):
            continue
        deliveries.append(shipment)

    deliveries.sort(key=lambda item: (_order_date(item), item.actual_delivery_date, item.reference, str(item.pk)))
    feature_rows = {item.pk: _features_for(item, deliveries) for item in deliveries}
    fingerprint_rows = [{
        "id": str(item.pk),
        "supplier_id": str(item.purchase_order.supplier_id),
        "order_date": _order_date(item).isoformat(),
        "eta": item.eta.isoformat(),
        "actual_delivery_date": item.actual_delivery_date.isoformat(),
        "verified_at": item.delivery_outcome_verified_at.isoformat(),
        "late": item.actual_delivery_date > item.eta,
        "features": feature_rows[item.pk],
    } for item in deliveries]
    parameters = {
        "evaluation_version": EVALUATION_VERSION,
        "split": "80% chronological order-date boundary; training labels must be verified before the first holdout order date",
        "training_fraction_target": SHIPMENT_TRAIN_FRACTION,
        "minimum_training_rows": MIN_TRAINING_ROWS,
        "minimum_training_rows_per_class": MIN_ROWS_PER_CLASS,
        "minimum_holdout_rows_per_class": MIN_HOLDOUT_ROWS_PER_CLASS,
        "classifier": "class-weighted logistic regression using the current shipment feature pipeline",
        "baselines": ["training-set late prevalence", "point-in-time supplier late rate with prevalence fallback"],
        "calibration": "Brier score, log loss, five probability bins, and expected calibration error; no post-hoc calibration transform is fitted",
        "duration_interval": "random-forest tree 20th-80th percentile; interval coverage is measured on late holdout rows",
    }
    data_fingerprint = _fingerprint({"model": SHIPMENT_MODEL_VERSION, "rows": fingerprint_rows})

    if not deliveries:
        return {
            "status": "insufficient_data", "sample_count": 0, "holdout_start_date": None,
            "holdout_end_date": as_of_date, "data_fingerprint": data_fingerprint,
            "parameters": parameters,
            "metrics": {"readiness": {"reason": "No consistent, approver-verified delivered shipments were available by the selected as-of date."}},
        }

    order_dates = sorted({_order_date(item) for item in deliveries})
    if len(order_dates) < 2:
        cutoff = None
        training_shipments, holdout_shipments = [], []
    else:
        split_index = max(1, min(len(order_dates) - 1, math.floor(len(order_dates) * SHIPMENT_TRAIN_FRACTION)))
        cutoff = order_dates[split_index]
        training_shipments = [
            item for item in deliveries
            if _order_date(item) < cutoff
            and item.actual_delivery_date < cutoff
            and timezone.localtime(item.delivery_outcome_verified_at).date() < cutoff
        ]
        holdout_shipments = [item for item in deliveries if _order_date(item) >= cutoff]

    training_rows = [{
        "shipment": item,
        "features": feature_rows[item.pk],
        "late": item.actual_delivery_date > item.eta,
        "delay_days": _delay_days(item),
    } for item in training_shipments]
    holdout_rows = [{
        "shipment": item,
        "features": feature_rows[item.pk],
        "late": item.actual_delivery_date > item.eta,
        "delay_days": _delay_days(item),
    } for item in holdout_shipments]
    training_labels = [int(row["late"]) for row in training_rows]
    holdout_labels = [int(row["late"]) for row in holdout_rows]
    training_late = sum(training_labels)
    training_on_time = len(training_labels) - training_late
    holdout_late = sum(holdout_labels)
    holdout_on_time = len(holdout_labels) - holdout_late
    readiness = {
        "verified_shipments_by_as_of_date": len(deliveries),
        "training_rows_with_labels_available_at_cutoff": len(training_rows),
        "holdout_rows": len(holdout_rows),
        "training_late_count": training_late,
        "training_on_time_count": training_on_time,
        "holdout_late_count": holdout_late,
        "holdout_on_time_count": holdout_on_time,
        "cutoff_date": cutoff.isoformat() if cutoff else None,
    }
    if (
        len(training_rows) < MIN_TRAINING_ROWS
        or min(training_late, training_on_time) < MIN_ROWS_PER_CLASS
        or min(holdout_late, holdout_on_time) < MIN_HOLDOUT_ROWS_PER_CLASS
    ):
        reasons = []
        if len(training_rows) < MIN_TRAINING_ROWS:
            reasons.append(f"need at least {MIN_TRAINING_ROWS} training shipments whose labels were known before the holdout cutoff")
        if min(training_late, training_on_time) < MIN_ROWS_PER_CLASS:
            reasons.append(f"training data needs at least {MIN_ROWS_PER_CLASS} late and {MIN_ROWS_PER_CLASS} on-time examples")
        if min(holdout_late, holdout_on_time) < MIN_HOLDOUT_ROWS_PER_CLASS:
            reasons.append(f"holdout needs at least {MIN_HOLDOUT_ROWS_PER_CLASS} late and {MIN_HOLDOUT_ROWS_PER_CLASS} on-time examples")
        return {
            "status": "insufficient_data", "sample_count": len(holdout_rows),
            "holdout_start_date": cutoff, "holdout_end_date": as_of_date,
            "data_fingerprint": data_fingerprint, "parameters": parameters,
            "metrics": {"readiness": {**readiness, "reason": "; ".join(reasons)}},
        }

    prevalence = float(np.mean(training_labels))
    classifier = Pipeline([
        ("features", _preprocessor()),
        ("classifier", LogisticRegression(class_weight="balanced", max_iter=1000, random_state=42)),
    ])
    training_frame = pd.DataFrame([row["features"] for row in training_rows], columns=FEATURE_COLUMNS)
    holdout_frame = pd.DataFrame([row["features"] for row in holdout_rows], columns=FEATURE_COLUMNS)
    classifier.fit(training_frame, training_labels)
    model_probabilities = classifier.predict_proba(holdout_frame)[:, list(classifier.classes_).index(1)]
    global_probabilities = np.full(len(holdout_rows), prevalence, dtype=float)
    supplier_probabilities = np.asarray([
        row["features"]["supplier_prior_late_rate"]
        if row["features"]["supplier_prior_delivery_count"] > 0
        else prevalence
        for row in holdout_rows
    ], dtype=float)

    model_metrics = _binary_metrics(holdout_labels, model_probabilities)
    global_metrics = _binary_metrics(holdout_labels, global_probabilities)
    supplier_metrics = _binary_metrics(holdout_labels, supplier_probabilities)
    delay_model = _fit_delay_regressor(training_rows, [row["late"] for row in training_rows])
    duration = {"available": False, "reason": f"At least {MIN_LATE_ROWS_FOR_DURATION} late training outcomes are required."}
    late_holdout = [row for row in holdout_rows if row["late"]]
    if delay_model and late_holdout:
        estimates = [_conditional_delay(delay_model, row["features"]) for row in late_holdout]
        actual = np.asarray([row["delay_days"] for row in late_holdout], dtype=float)
        predicted = np.asarray([item["expected_delay_days"] for item in estimates], dtype=float)
        intervals = [item["delay_range_days"] for item in estimates]
        median_baseline = float(np.median([row["delay_days"] for row in training_rows if row["late"]]))
        baseline_mae = float(np.mean(np.abs(actual - median_baseline)))
        coverage = float(np.mean([
            low <= observed <= high
            for (low, high), observed in zip(intervals, actual)
        ]))
        duration = {
            "available": True,
            "sample_count": len(actual),
            "mae_days": _round(float(np.mean(np.abs(actual - predicted))), 2),
            "rmse_days": _round(float(np.sqrt(np.mean((actual - predicted) ** 2))), 2),
            "training_median_baseline_mae_days": _round(baseline_mae, 2),
            "mae_improvement_percent_vs_training_median": _relative_improvement(
                baseline_mae, float(np.mean(np.abs(actual - predicted)))
            ),
            "tree_interval_nominal_coverage_percent": 60,
            "tree_interval_observed_coverage_percent": _round(coverage * 100, 1),
            "mean_tree_interval_width_days": _round(float(np.mean([high - low for low, high in intervals])), 2),
            "interval_warning": "Tree percentile ranges are not calibrated prediction intervals; coverage is empirical on this holdout only.",
        }

    global_brier = global_metrics["brier_score"]
    supplier_brier = supplier_metrics["brier_score"]
    model_brier = model_metrics["brier_score"]
    metrics = {
        "readiness": readiness,
        "classification": {
            "model": model_metrics,
            "baselines": {
                "training_late_prevalence": global_metrics,
                "point_in_time_supplier_rate": supplier_metrics,
            },
            "brier_improvement_percent_vs_training_prevalence": _relative_improvement(global_brier, model_brier),
            "brier_improvement_percent_vs_supplier_rate": _relative_improvement(supplier_brier, model_brier),
            "probability_interpretation": "Brier, log loss, and reliability bins describe this chronological holdout; the model probabilities have not been independently calibrated.",
        },
        "delay_duration": duration,
    }
    return {
        "status": "completed", "sample_count": len(holdout_rows),
        "holdout_start_date": cutoff, "holdout_end_date": as_of_date,
        "data_fingerprint": data_fingerprint, "parameters": parameters, "metrics": metrics,
    }


def _regression_metrics(actual_by_material, forecast_by_material):
    errors = np.asarray(forecast_by_material, dtype=float) - np.asarray(actual_by_material, dtype=float)
    actual = np.asarray(actual_by_material, dtype=float)
    forecast = np.asarray(forecast_by_material, dtype=float)
    actual_total = float(actual.sum())
    return {
        "material_count": int(len(actual)),
        "actual_total_units": _round(actual_total, 2),
        "forecast_total_units": _round(float(forecast.sum()), 2),
        "mae_units_per_material": _round(float(np.mean(np.abs(errors))), 2) if len(errors) else None,
        "rmse_units_per_material": _round(float(np.sqrt(np.mean(errors ** 2))), 2) if len(errors) else None,
        "wape_percent": _round(float(np.abs(errors).sum() / actual_total * 100), 2) if actual_total > 0 else None,
        "mean_bias_units_per_material": _round(float(errors.mean()), 2) if len(errors) else None,
    }


def _demand_evaluation(as_of_date):
    max_offset = max(DEMAND_ROLLING_ORIGIN_OFFSETS)
    history_start = as_of_date - timedelta(days=LOOKBACK_DAYS + max_offset - 1)
    movement_rows = list(
        InventoryMovement.objects.filter(
            movement_type="issue",
            occurred_at__gte=history_start,
            occurred_at__lte=as_of_date,
        )
        .values("id", "inventory__material_id", "inventory__warehouse_id", "occurred_at", "quantity_delta", "created_at")
        .order_by("inventory__material_id", "inventory__warehouse_id", "occurred_at", "created_at", "id")
    )
    histories = {"network": defaultdict(list), "warehouse": defaultdict(list)}
    canonical_movements = []
    for row in movement_rows:
        material_id = row["inventory__material_id"]
        warehouse_id = row["inventory__warehouse_id"]
        quantity = abs(float(row["quantity_delta"] or 0))
        recorded_at = timezone.localtime(row["created_at"])
        if recorded_at.date() > as_of_date:
            continue
        canonical_movements.append({
            "id": str(row["id"]),
            "material_id": str(material_id),
            "warehouse_id": str(warehouse_id) if warehouse_id else None,
            "occurred_at": row["occurred_at"].isoformat(),
            "recorded_at": recorded_at.isoformat(),
            "quantity": format(quantity, ".8f"),
        })
        history_row = {
            "occurred_at": row["occurred_at"],
            "recorded_at": recorded_at,
            "quantity": quantity,
        }
        histories["network"][(material_id, None)].append(history_row)
        if warehouse_id:
            histories["warehouse"][(material_id, warehouse_id)].append(history_row)

    parameters = {
        "evaluation_version": EVALUATION_VERSION,
        "split": "three rolling origins 150, 120, and 90 days before as_of_date; training issues must have occurred and been recorded by each origin",
        "training_window_days": LOOKBACK_DAYS,
        "holdout_days": DEMAND_HOLDOUT_DAYS,
        "rolling_origin_offsets_days": list(DEMAND_ROLLING_ORIGIN_OFFSETS),
        "minimum_eligible_folds": DEMAND_ROLLING_MIN_FOLDS,
        "minimum_training_coverage_days": MIN_HISTORY_DAYS,
        "minimum_distinct_issue_dates": MIN_ISSUE_DAYS,
        "minimum_materials_for_aggregate_metrics": MIN_DEMAND_MATERIALS,
        "model": DEMAND_MODEL_VERSION,
        "models": ["ARES random forest", "weekly seasonal naive", "28-day moving average"],
        "baseline": "Weekly seasonal naive repeats the final seven observed daily quantities; moving average repeats the trailing 28-day mean.",
        "horizons_days": list(DEMAND_HORIZONS),
        "scopes": ["network", "material_and_warehouse"],
    }
    fingerprint = _fingerprint({"model": DEMAND_MODEL_VERSION, "movements": canonical_movements})
    observations = {
        scope: {key: sorted(rows, key=lambda item: (item["occurred_at"], item["recorded_at"])) for key, rows in groups.items()}
        for scope, groups in histories.items()
    }
    cases_by_scope = {
        scope: {horizon: {"actual": [], "model": [], "weekly": [], "moving_average": []} for horizon in DEMAND_HORIZONS}
        for scope in histories
    }
    folds_by_scope = {scope: [] for scope in histories}
    eligible_material_ids = {scope: set() for scope in histories}
    fold_summaries = []

    for offset in DEMAND_ROLLING_ORIGIN_OFFSETS:
        origin = as_of_date - timedelta(days=offset)
        fold_summary = {"origin_date": origin.isoformat(), "holdout_end_date": as_of_date.isoformat()}
        for scope, groups in observations.items():
            fold_cases = {horizon: {"actual": [], "model": [], "weekly": [], "moving_average": []} for horizon in DEMAND_HORIZONS}
            eligible_keys = []
            for key, rows in groups.items():
                training_history = [
                    row for row in rows
                    if row["occurred_at"] <= origin and row["recorded_at"].date() <= origin
                ]
                daily, start, issue_days = _series_for_material(training_history, origin)
                coverage_days = (origin - start).days + 1 if start else 0
                if daily is None or coverage_days < MIN_HISTORY_DAYS or issue_days < MIN_ISSUE_DAYS:
                    continue
                forecast = _fit_and_forecast(daily)
                if forecast is None:
                    continue
                values = daily.to_numpy(dtype=float)
                weekly = [float(values[-7 + index % 7]) for index in range(DEMAND_HOLDOUT_DAYS)]
                moving_average_value = float(np.mean(values[-28:]))
                moving_average = [moving_average_value] * DEMAND_HOLDOUT_DAYS
                eligible_keys.append(key)
                eligible_material_ids[scope].add(key[0])
                rows_by_day = defaultdict(float)
                for row in rows:
                    if origin < row["occurred_at"] <= as_of_date:
                        rows_by_day[row["occurred_at"]] += float(row["quantity"])
                for horizon in DEMAND_HORIZONS:
                    actual_total = sum(
                        rows_by_day[origin + timedelta(days=day)]
                        for day in range(1, horizon + 1)
                    )
                    fold_cases[horizon]["actual"].append(actual_total)
                    fold_cases[horizon]["model"].append(sum(forecast[:horizon]))
                    fold_cases[horizon]["weekly"].append(sum(weekly[:horizon]))
                    fold_cases[horizon]["moving_average"].append(sum(moving_average[:horizon]))

            for horizon in DEMAND_HORIZONS:
                for metric_name in fold_cases[horizon]:
                    cases_by_scope[scope][horizon][metric_name].extend(fold_cases[horizon][metric_name])
            folds_by_scope[scope].append({
                "origin_date": origin.isoformat(),
                "holdout_end_date": as_of_date.isoformat(),
                "eligible_scope_count": len(eligible_keys),
                "eligible_material_count": len({key[0] for key in eligible_keys}),
                "horizons": {
                    str(horizon): {
                        "sample_count": len(fold_cases[horizon]["actual"]),
                        "actual_total_units": round(sum(fold_cases[horizon]["actual"]), 2),
                        "model_forecast_total_units": round(sum(fold_cases[horizon]["model"]), 2),
                        "weekly_seasonal_naive_total_units": round(sum(fold_cases[horizon]["weekly"]), 2),
                        "moving_average_total_units": round(sum(fold_cases[horizon]["moving_average"]), 2),
                    }
                    for horizon in DEMAND_HORIZONS
                },
            })
            fold_summary[f"{scope}_eligible_materials"] = len({key[0] for key in eligible_keys})
        fold_summaries.append(fold_summary)

    scope_metrics = {}
    for scope, fold_records in folds_by_scope.items():
        horizons = {}
        for horizon in DEMAND_HORIZONS:
            cases = cases_by_scope[scope][horizon]
            model_metrics = _regression_metrics(cases["actual"], cases["model"])
            weekly_metrics = _regression_metrics(cases["actual"], cases["weekly"])
            moving_metrics = _regression_metrics(cases["actual"], cases["moving_average"])
            horizons[str(horizon)] = {
                "model": model_metrics,
                "baseline": weekly_metrics,
                "baselines": {
                    "weekly_seasonal_naive": weekly_metrics,
                    "moving_average_28d": moving_metrics,
                },
                "mae_improvement_percent_vs_weekly_seasonal_naive": _relative_improvement(
                    weekly_metrics["mae_units_per_material"], model_metrics["mae_units_per_material"]
                ),
                "mae_improvement_percent_vs_moving_average_28d": _relative_improvement(
                    moving_metrics["mae_units_per_material"], model_metrics["mae_units_per_material"]
                ),
            }
        eligible_folds = sum(1 for record in fold_records if record["eligible_scope_count"] > 0)
        material_count = len(eligible_material_ids[scope])
        completed = material_count >= MIN_DEMAND_MATERIALS and eligible_folds >= DEMAND_ROLLING_MIN_FOLDS
        reason = None if completed else (
            f"Need at least {MIN_DEMAND_MATERIALS} materials with {MIN_HISTORY_DAYS} training days and "
            f"{MIN_ISSUE_DAYS} distinct issue dates in at least {DEMAND_ROLLING_MIN_FOLDS} rolling origins."
        )
        scope_metrics[scope] = {
            "status": "completed" if completed else "insufficient_data",
            "eligible_material_count": material_count,
            "eligible_rolling_fold_count": eligible_folds,
            "folds": fold_records,
            "horizons": horizons,
            "reason": reason,
        }

    network = scope_metrics["network"]
    status_value = "completed" if network["status"] == "completed" else "insufficient_data"
    readiness = {
        "network_materials_with_eligible_training_history": network["eligible_material_count"],
        "warehouse_materials_with_eligible_training_history": scope_metrics["warehouse"]["eligible_material_count"],
        "issue_movement_rows_available_by_as_of_date": len(canonical_movements),
        "rolling_origin_fold_count": len(DEMAND_ROLLING_ORIGIN_OFFSETS),
        "minimum_eligible_folds": DEMAND_ROLLING_MIN_FOLDS,
        "training_window_days": LOOKBACK_DAYS,
        "minimum_training_coverage_days": MIN_HISTORY_DAYS,
        "minimum_distinct_issue_dates": MIN_ISSUE_DAYS,
        "training_cutoff_date": (as_of_date - timedelta(days=min(DEMAND_ROLLING_ORIGIN_OFFSETS))).isoformat(),
        "reason": network["reason"],
    }
    metrics = {
        "readiness": readiness,
        "rolling_origin": {
            "folds": fold_summaries,
            "method": "Each fold trains only on issue records that occurred and were recorded by its origin, then evaluates the next 7, 30, and 90 calendar days.",
        },
        "scope_metrics": scope_metrics,
        "horizons": network["horizons"],
        "forecast_interpretation": "Metrics compare cumulative demand across material-fold samples for network and material/warehouse scopes. They are rolling-origin measurements for this dataset, not a guarantee of future accuracy.",
        "coverage_limit": "Days without a recorded issue are treated as zero demand; incomplete movement imports can bias model and baseline metrics. The random-forest model remains active regardless of benchmark winner; evaluation does not change live forecast behavior.",
    }
    return {
        "status": status_value,
        "sample_count": network["eligible_material_count"],
        "holdout_start_date": as_of_date - timedelta(days=max_offset) + timedelta(days=1),
        "holdout_end_date": as_of_date,
        "data_fingerprint": fingerprint,
        "parameters": parameters,
        "metrics": metrics,
    }

def run_predictive_evaluation(model_type, as_of_date=None, requested_by=None):
    """Create and persist an evaluation, including explicit insufficient/failed states."""
    if model_type not in {"shipment_delay", "material_demand"}:
        raise ValueError("model_type must be shipment_delay or material_demand")
    as_of_date = as_of_date or timezone.localdate()
    if as_of_date > timezone.localdate():
        raise ValueError("as_of_date cannot be in the future")
    model_version = SHIPMENT_MODEL_VERSION if model_type == "shipment_delay" else DEMAND_MODEL_VERSION
    run = PredictiveEvaluationRun.objects.create(
        requested_by=requested_by if getattr(requested_by, "is_authenticated", False) else None,
        model_type=model_type,
        status="running",
        model_version=model_version,
        as_of_date=as_of_date,
    )
    started = time.monotonic()
    try:
        result = _shipment_evaluation(as_of_date) if model_type == "shipment_delay" else _demand_evaluation(as_of_date)
        run.status = result["status"]
        run.holdout_start_date = result["holdout_start_date"]
        run.holdout_end_date = result["holdout_end_date"]
        run.sample_count = result["sample_count"]
        run.data_fingerprint = result["data_fingerprint"]
        run.parameters = result["parameters"]
        run.metrics = result["metrics"]
    except Exception:
        LOGGER.exception("Predictive evaluation failed (run_id=%s, model_type=%s)", run.pk, model_type)
        run.status = "failed"
        run.error_code = "evaluation_failed"
        run.error_message = "The evaluation failed. Check the application log for details; no operational records were changed."
    run.duration_ms = min(2**32 - 1, int((time.monotonic() - started) * 1000))
    run.save(update_fields=[
        "status", "holdout_start_date", "holdout_end_date", "sample_count", "data_fingerprint",
        "parameters", "metrics", "error_code", "error_message", "duration_ms", "updated_at",
    ])
    return run
