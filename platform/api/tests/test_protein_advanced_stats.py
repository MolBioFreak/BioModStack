"""Schema-strict tests for the BMS Advanced Protein Statistics Pack (Lane E).

Tests all four endpoints (capabilities, ensemble-inference, paired-compare,
calibration-screening) via both a mounted FastAPI router and direct service calls,
verifying:
- Exact conformance to the live Stats Toolkit v1.3.0 JSON input schemas for all 11 tools
- Zero duplicate local statistical math imports in the service and router modules
- Partial-skip degradation on StatsToolkitValidationError
- Honest HTTP 200 stats_toolkit_status='unavailable' on StatsToolkitUnavailableError
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import jsonschema
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, Design, Job, get_session
from routers.protein_stats import get_toolkit_client, router as protein_stats_router
from services.protein_advanced_stats import (
    CalibrationRecordInput,
    CalibrationScreeningRequest,
    EnsembleInferenceRequest,
    FactorialCellSpec,
    FactorialMatrixRequest,
    PROTEIN_STATS_REQUIRED_TOOLS,
    PairedCompareEntry,
    PairedCompareRequest,
    discover_capabilities,
    extract_design_cluster_key,
    extract_design_metric,
    run_calibration_screening,
    run_ensemble_inference,
    run_factorial_matrix,
    run_paired_compare,
)
from services.stats_toolkit_client import (
    StatsToolkitUnavailableError,
    StatsToolkitValidationError,
)

# ---------------------------------------------------------------------------
# Exact live Stats Toolkit (v1.3.0) JSON input schemas (11 tools + descriptive.summary)
# Captured directly from GET http://127.0.0.1:18181/api/v1/tools/:tool_id
# ---------------------------------------------------------------------------

LIVE_TOOL_REQUEST_SCHEMAS: dict[str, dict[str, Any]] = {
    "descriptive.summary": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "columns": {
                "type": "object",
                "minProperties": 1,
                "additionalProperties": {
                    "type": "array",
                    "items": {"type": ["number", "null"]},
                    "minItems": 1,
                },
            },
            "histogram_bins": {"type": "integer", "minimum": 1},
            "shared_bins": {"type": "boolean"},
            "histogram_range": {"type": "array", "minItems": 2, "maxItems": 2},
        },
        "required": ["columns"],
    },
    "models.linear_mixed_effects": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "response": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 10000},
            "numeric_predictors": {
                "type": "array",
                "minItems": 2,
                "maxItems": 10000,
                "items": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 31,
                    "additionalProperties": {"type": "number"},
                },
            },
            "categorical_predictors": {
                "type": "array",
                "minItems": 2,
                "maxItems": 10000,
                "items": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 8,
                    "additionalProperties": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
            "interactions": {
                "type": "array",
                "minItems": 0,
                "maxItems": 31,
                "items": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                    "minItems": 2,
                    "maxItems": 2,
                },
            },
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
            "level_orders": {
                "type": "object",
                "maxProperties": 8,
                "additionalProperties": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                    "minItems": 2,
                    "maxItems": 100,
                },
            },
            "reference_levels": {
                "type": "object",
                "maxProperties": 8,
                "additionalProperties": {"type": "string", "minLength": 1, "maxLength": 200},
            },
            "group_ids": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 6,
                "maxItems": 10000,
            },
            "random_slope_predictors": {
                "type": "array",
                "minItems": 2,
                "maxItems": 10000,
                "items": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 4,
                    "additionalProperties": {"type": "number"},
                },
            },
            "fit_method": {"type": "string", "enum": ["reml", "ml"]},
            "covariance_structure": {"type": "string", "enum": ["independent", "unstructured"]},
            "max_iterations": {"type": "integer", "minimum": 1, "maximum": 1000},
        },
        "required": ["response", "group_ids"],
    },
    "inference.bootstrap_interval": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "sample1": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "sample2": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "paired": {"type": "boolean"},
            "statistic": {
                "type": "string",
                "enum": ["mean", "median", "mean_difference", "median_difference"],
            },
            "interval_method": {"type": "string", "enum": ["bca", "percentile", "basic"]},
            "n_resamples": {"type": "integer", "minimum": 2, "maximum": 50000},
            "seed": {"type": "integer", "minimum": 0, "maximum": 4294967295},
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
        },
        "required": ["sample1", "statistic", "n_resamples", "seed"],
    },
    "inference.permutation_test": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "sample1": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "sample2": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "paired": {"type": "boolean"},
            "statistic": {
                "type": "string",
                "enum": ["mean", "median", "mean_difference", "median_difference"],
            },
            "alternative": {"type": "string", "enum": ["two_sided", "less", "greater"]},
            "n_resamples": {"type": "integer", "minimum": 1, "maximum": 50000},
            "seed": {"type": "integer", "minimum": 0, "maximum": 4294967295},
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
        },
        "required": ["sample1", "statistic", "n_resamples", "seed"],
    },
    "inference.distribution_comparison": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "mode": {"type": "string", "enum": ["continuous", "discrete"]},
            "sample_a": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "sample_b": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "counts_a": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "counts_b": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "histogram_bins": {"type": "integer", "minimum": 2, "maximum": 200},
            "log_base": {"type": "string", "enum": ["bits", "nats"]},
            "alpha": {"type": "number", "exclusiveMinimum": 0.0, "exclusiveMaximum": 1.0},
        },
        "required": [],
    },
    "inference.wilcoxon_signed_rank": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "before": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "after": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "pair_labels": {
                "type": ["array", "null"],
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 2,
                "maxItems": 10000,
            },
            "alternative": {"type": "string", "enum": ["two_sided", "less", "greater"]},
            "zero_method": {"type": "string", "enum": ["wilcox", "pratt"]},
            "method": {"type": "string", "enum": ["auto", "exact", "asymptotic"]},
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
        },
        "required": ["before", "after"],
    },
    "inference.paired_t": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "before": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "after": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
        },
        "required": ["before", "after"],
    },
    "inference.adjust_p_values": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "p_values": {
                "type": "array",
                "items": {"type": "number", "minimum": 0, "maximum": 1},
                "minItems": 2,
                "maxItems": 10000,
            },
            "method": {"type": "string", "enum": ["holm", "benjamini_hochberg", "bonferroni"]},
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
            "labels": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 2,
                "maxItems": 10000,
            },
        },
        "required": ["p_values", "method"],
    },
    "ranking.classification_metrics": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "labels": {
                "type": "array",
                "items": {"type": "integer", "minimum": 0, "maximum": 1},
                "minItems": 4,
                "maxItems": 50000,
            },
            "scores": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 50000},
            "score_label": {"type": ["string", "null"], "minLength": 1, "maxLength": 200},
            "comparison_series": {
                "type": ["object", "null"],
                "minProperties": 1,
                "maxProperties": 12,
                "additionalProperties": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 4,
                    "maxItems": 50000,
                },
            },
            "enrichment_fractions": {
                "type": "array",
                "items": {"type": "number", "exclusiveMinimum": 0.0, "maximum": 1.0},
                "minItems": 1,
                "maxItems": 20,
            },
            "top_k": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1},
                "minItems": 1,
                "maxItems": 20,
            },
            "alpha": {"type": "number", "exclusiveMinimum": 0.0, "exclusiveMaximum": 1.0},
        },
        "required": ["labels", "scores"],
    },
    "inference.factorial_anova": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "values": {"type": "array", "items": {"type": "number"}, "minItems": 8, "maxItems": 10000},
            "factor_a": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 8,
                "maxItems": 10000,
            },
            "factor_b": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 8,
                "maxItems": 10000,
            },
            "include_interaction": {"type": "boolean"},
            "sum_of_squares": {"type": "string", "enum": ["type_2", "type_3"]},
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
            "factor_a_level_order": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 2,
                "maxItems": 20,
            },
            "factor_b_level_order": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 2,
                "maxItems": 20,
            },
            "factor_a_reference": {"type": "string", "minLength": 1, "maxLength": 200},
            "factor_b_reference": {"type": "string", "minLength": 1, "maxLength": 200},
        },
        "required": ["values", "factor_a", "factor_b"],
    },
    "inference.mann_whitney_u": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "group1": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "group2": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 10000},
            "alternative": {"type": "string", "enum": ["two_sided", "less", "greater"]},
            "method": {"type": "string", "enum": ["auto", "exact", "asymptotic"]},
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
        },
        "required": ["group1", "group2"],
    },
    "multivariate.pca": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "matrix": {
                "type": "array",
                "minItems": 2,
                "maxItems": 5000,
                "items": {"type": "array", "items": {"type": "number"}, "minItems": 1, "maxItems": 2000},
            },
            "n_components": {"type": "integer", "minimum": 1, "maximum": 50},
            "standardize": {"type": "boolean"},
            "feature_names": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
                "maxItems": 2000,
            },
            "sample_labels": {
                "type": ["array", "null"],
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 2,
                "maxItems": 5000,
            },
            "group_labels": {
                "type": ["array", "null"],
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 2,
                "maxItems": 5000,
            },
        },
        "required": ["matrix"],
    },
    "multivariate.distance_clustering": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "distance_matrix": {
                "type": "array",
                "minItems": 3,
                "maxItems": 1000,
                "items": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 1000},
            },
            "method": {"type": "string", "enum": ["hierarchical", "dbscan"]},
            "linkage": {"type": "string", "enum": ["average", "complete", "single", "ward_approx"]},
            "n_clusters": {"type": "integer", "minimum": 1, "maximum": 1000},
            "distance_threshold": {"type": "number", "minimum": 0.0},
            "min_samples": {"type": "integer", "minimum": 1, "maximum": 1000},
            "mds_components": {"type": "integer", "minimum": 0, "maximum": 5},
        },
        "required": ["distance_matrix"],
    },
    "inference.hypergeometric_enrichment": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "population_size": {"type": "integer", "minimum": 1},
            "population_successes": {"type": "integer", "minimum": 0},
            "sample_size": {"type": "integer", "minimum": 1},
            "observed_successes": {"type": "integer", "minimum": 0},
            "alternative": {"type": "string", "enum": ["greater", "less", "two-sided"]},
            "alpha": {"type": "number", "exclusiveMinimum": 0.0, "exclusiveMaximum": 1.0},
        },
        "required": [
            "population_size",
            "population_successes",
            "sample_size",
            "observed_successes",
        ],
    },
    "models.logistic_regression": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "x": {
                "type": "array",
                "minItems": 10,
                "maxItems": 10000,
                "items": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 1,
                    "maxItems": 30,
                },
            },
            "y": {
                "type": "array",
                "items": {"type": "integer", "minimum": 0, "maximum": 1},
                "minItems": 10,
                "maxItems": 10000,
            },
            "feature_names": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
                "maxItems": 30,
            },
            "fit_intercept": {"type": "boolean"},
            "alpha": {"type": "number", "exclusiveMinimum": 0.0, "exclusiveMaximum": 1.0},
        },
        "required": ["x", "y"],
    },
    "models.robust_linear": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "response": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 10000},
            "numeric_predictors": {
                "type": "array",
                "minItems": 2,
                "maxItems": 10000,
                "items": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 31,
                    "additionalProperties": {"type": "number"},
                },
            },
            "categorical_predictors": {
                "type": "array",
                "minItems": 2,
                "maxItems": 10000,
                "items": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 8,
                    "additionalProperties": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
            "interactions": {
                "type": "array",
                "minItems": 0,
                "maxItems": 31,
                "items": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                    "minItems": 2,
                    "maxItems": 2,
                },
            },
            "include_intercept": {"type": "boolean"},
            "alpha": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
            "reference_levels": {
                "type": "object",
                "maxProperties": 8,
                "additionalProperties": {"type": "string", "minLength": 1, "maxLength": 200},
            },
            "categorical_level_order": {
                "type": "object",
                "maxProperties": 8,
                "additionalProperties": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                    "minItems": 2,
                    "maxItems": 100,
                },
            },
            "estimator": {"type": "string", "enum": ["huber_t", "tukey_biweight"]},
            "scale_estimator": {"type": "string", "enum": ["mad", "huber"]},
            "tuning_constant": {"type": "number", "exclusiveMinimum": 0.1, "maximum": 20},
            "max_iterations": {"type": "integer", "minimum": 1, "maximum": 1000},
        },
        "required": ["response"],
    },
}


class SchemaStrictFakeStatsToolkitClient:
    """Schema-strict stand-in for StatsToolkitClient validating every live tool payload."""

    def __init__(
        self,
        *,
        workspace_id: str = "ws_test_bms",
        health_status: str = "ready",
        available_tools: list[str] | None = None,
        unavailable_on: set[str] | None = None,
        validation_errors: dict[str, str] | None = None,
        classification_auc_by_first_score: dict[float, float] | None = None,
    ) -> None:
        self.workspace_id = workspace_id
        self.health_status = health_status
        self.available_tools = (
            list(available_tools)
            if available_tools is not None
            else [*PROTEIN_STATS_REQUIRED_TOOLS, "descriptive.summary"]
        )
        self.unavailable_on = set(unavailable_on or ())
        self.validation_errors = dict(validation_errors or {})
        self.classification_auc_by_first_score = dict(classification_auc_by_first_score or {})
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self._counter = 0

    def health_ready(self) -> dict[str, Any]:
        if "health_ready" in self.unavailable_on:
            raise StatsToolkitUnavailableError("Stats Toolkit offline during health probe")
        return {"status": self.health_status, "service": "BioModStack Stats Toolkit"}

    def list_tools(self) -> dict[str, Any]:
        if "list_tools" in self.unavailable_on:
            raise StatsToolkitUnavailableError("Stats Toolkit offline during tool listing")
        return {
            "api_version": "v1",
            "registry_version": "1.3.0",
            "tools": [{"id": tid, "version": "1.0.0"} for tid in self.available_tools],
        }

    def resolve_workspace_id(self) -> str:
        if "resolve_workspace_id" in self.unavailable_on:
            raise StatsToolkitUnavailableError("Stats Toolkit offline during workspace resolve")
        return self.workspace_id

    def run_tool(
        self,
        workspace_id: str,
        tool_id: str,
        inputs: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if tool_id in self.unavailable_on or "run_tool" in self.unavailable_on:
            raise StatsToolkitUnavailableError(f"Stats Toolkit unavailable executing {tool_id}")
        assert tool_id in LIVE_TOOL_REQUEST_SCHEMAS, f"Unexpected tool_id: {tool_id}"
        schema = LIVE_TOOL_REQUEST_SCHEMAS[tool_id]
        validator = jsonschema.Draft202012Validator(schema)
        errors = sorted(validator.iter_errors(inputs), key=lambda e: list(e.path))
        if errors:
            first = errors[0]
            # Distinguish schema contract bugs (unknown/missing keys) from domain validation errors
            if first.validator in {"additionalProperties", "required", "type", "enum"}:
                raise AssertionError(f"Schema mismatch for {tool_id}: {first.message} ({inputs})")
            raise StatsToolkitValidationError(f"{tool_id}: {first.message}")

        self.calls.append((workspace_id, tool_id, inputs))
        if tool_id in self.validation_errors:
            raise StatsToolkitValidationError(self.validation_errors[tool_id])

        self._counter += 1
        run_ref = {
            "run_id": f"run_test_{self._counter:04d}",
            "workspace_id": workspace_id,
            "tool_id": tool_id,
            "tool_version": "1.0.0",
            "method_version": "1.0.0",
        }
        return run_ref, self._build_output(tool_id, inputs)

    def _build_output(self, tool_id: str, inputs: dict[str, Any]) -> dict[str, Any]:
        if tool_id == "descriptive.summary":
            cols_out = {}
            for col_name, vals in inputs["columns"].items():
                sorted_v = sorted(float(v) for v in vals if v is not None)
                mid = sorted_v[len(sorted_v) // 2]
                cols_out[col_name] = {"n": len(sorted_v), "median": mid, "mean": mid}
            return {"columns": cols_out}

        if tool_id == "inference.bootstrap_interval":
            s1 = inputs["sample1"]
            est = float(s1[len(s1) // 2])
            return {
                "point_estimate": est,
                "confidence_interval": [round(est - 0.03, 4), round(est + 0.03, 4)],
                "statistic_name": inputs["statistic"],
                "n_resamples": inputs["n_resamples"],
            }

        if tool_id == "models.linear_mixed_effects":
            return {
                "n": len(inputs["response"]),
                "group_count": len(set(inputs["group_ids"])),
                "fixed_effects": [
                    {"term": "intercept", "estimate": 0.84, "p_value": 0.0001},
                    {"term": "job[T.j-b]", "estimate": -0.10, "p_value": 0.004},
                ],
                "random_covariance": [
                    {"term_a": "random_intercept", "term_b": "random_intercept", "covariance": 0.0016}
                ],
                "residual_variance": 0.0002,
                "intraclass_correlation": 0.8889,
            }

        if tool_id == "inference.permutation_test":
            diff = round(float(inputs["sample1"][0]) - float(inputs["sample2"][0]), 4)
            return {
                "observed_statistic": diff,
                "p_value": 0.015 if abs(diff) > 0.05 else 0.042,
                "n_resamples": inputs["n_resamples"],
            }

        if tool_id == "inference.distribution_comparison":
            return {
                "wasserstein_distance": 0.061,
                "ks_statistic": 0.55,
                "ks_p_value": 0.021,
                "js_divergence": 0.24,
            }

        if tool_id == "inference.adjust_p_values":
            pvals = inputs["p_values"]
            return {
                "method": inputs["method"],
                "adjusted_p_values": [min(1.0, round(float(p) * 1.5, 4)) for p in pvals],
                "rejected": [float(p) * 1.5 <= float(inputs.get("alpha", 0.05)) for p in pvals],
            }

        if tool_id == "inference.wilcoxon_signed_rank":
            before = inputs["before"]
            after = inputs["after"]
            p_labels = inputs.get("pair_labels")
            plot_pairs = [
                {
                    "label": p_labels[i] if isinstance(p_labels, list) and i < len(p_labels) else f"Pair {i + 1}",
                    "before": float(before[i]),
                    "after": float(after[i]),
                    "delta": float(after[i]) - float(before[i]),
                }
                for i in range(len(before))
            ]
            return {
                "statistic": 0.0,
                "p_value": 0.03125,
                "n_pairs": len(before),
                "plot_pairs": plot_pairs,
                "plot_pairs_delta_convention": "after minus before",
            }

        if tool_id == "inference.paired_t":
            return {
                "statistic": 6.42,
                "p_value": 0.0013,
                "confidence_interval": [0.09, 0.19],
                "mean_difference": 0.14,
            }

        if tool_id == "ranking.classification_metrics":
            first_score = float(inputs["scores"][0])
            roc = self.classification_auc_by_first_score.get(first_score, 0.88)
            comparison_results = None
            comp_series = inputs.get("comparison_series")
            if isinstance(comp_series, dict) and comp_series:
                comparison_results = []
                for label, vec in comp_series.items():
                    c_roc = self.classification_auc_by_first_score.get(float(vec[0]), 0.80)
                    comparison_results.append(
                        {
                            "label": label,
                            "roc_auc": c_roc,
                            "roc_auc_ci_low": round(max(0.0, c_roc - 0.08), 4),
                            "roc_auc_ci_high": round(min(1.0, c_roc + 0.06), 4),
                            "pr_auc": round(c_roc - 0.02, 4),
                            "youden_j": 0.65,
                            "youden_threshold": 0.70,
                            "roc_curve": [{"fpr": 0.0, "tpr": 0.0, "threshold": 1.0}, {"fpr": 1.0, "tpr": 1.0, "threshold": 0.0}],
                            "pr_curve": [{"recall": 0.0, "precision": 1.0, "threshold": 1.0}, {"recall": 1.0, "precision": 0.5, "threshold": 0.0}],
                        }
                    )
            return {
                "roc_auc": roc,
                "roc_auc_ci_low": round(max(0.0, roc - 0.08), 4),
                "roc_auc_ci_high": round(min(1.0, roc + 0.06), 4),
                "pr_auc": round(roc - 0.02, 4),
                "youden_j": 0.72,
                "youden_threshold": 0.77,
                "score_label": inputs.get("score_label"),
                "comparison_results": comparison_results,
                "enrichment_factors": [
                    {"fraction": frac, "ef": round(2.2 - frac, 3)}
                    for frac in inputs.get("enrichment_fractions", [0.2])
                ],
            }

        if tool_id == "inference.factorial_anova":
            fa_levels = inputs.get("factor_a_level_order") or list(dict.fromkeys(inputs["factor_a"]))
            fb_levels = inputs.get("factor_b_level_order") or list(dict.fromkeys(inputs["factor_b"]))
            n_obs = len(inputs["values"])
            df_resid = max(1, n_obs - len(fa_levels) * len(fb_levels))
            return {
                "method": "statsmodels_ols_factorial_anova",
                "anova_table": [
                    {"term": "factor_a", "degrees_of_freedom": float(len(fa_levels) - 1), "sum_of_squares": 1.2, "mean_square": 0.6, "f_statistic": 15.0, "p_value": 0.001, "partial_eta_squared": 0.65, "reject": True},
                    {"term": "factor_b", "degrees_of_freedom": float(len(fb_levels) - 1), "sum_of_squares": 0.8, "mean_square": 0.4, "f_statistic": 10.0, "p_value": 0.005, "partial_eta_squared": 0.52, "reject": True},
                    {"term": "factor_a:factor_b", "degrees_of_freedom": float((len(fa_levels) - 1) * (len(fb_levels) - 1)), "sum_of_squares": 0.4, "mean_square": 0.2, "f_statistic": 5.0, "p_value": 0.03, "partial_eta_squared": 0.35, "reject": True},
                    {"term": "residual", "degrees_of_freedom": float(df_resid), "sum_of_squares": 0.3, "mean_square": 0.04, "f_statistic": None, "p_value": None, "partial_eta_squared": None, "reject": None},
                ],
                "cell_summaries": [
                    {"factor_a_level": a, "factor_b_level": b, "n": 3, "mean": 0.75, "std": 0.04, "se": 0.023}
                    for a in fa_levels
                    for b in fb_levels
                ],
                "marginal_summaries": [
                    {"factor": "factor_a", "level": a, "n": 6, "mean": 0.75, "std": 0.05, "se": 0.02}
                    for a in fa_levels
                ],
                "residual_degrees_of_freedom": df_resid,
            }

        if tool_id == "inference.mann_whitney_u":
            g1 = inputs["group1"]
            g2 = inputs["group2"]
            return {
                "statistic": float(len(g1) * len(g2)),
                "p_value": 0.028,
                "alpha": float(inputs.get("alpha", 0.05)),
                "significant": True,
                "rank_biserial_correlation": 0.85,
                "cliffs_delta": 0.85,
                "group1": {"n": len(g1), "median": float(sorted(g1)[len(g1) // 2]), "iqr": 0.04},
                "group2": {"n": len(g2), "median": float(sorted(g2)[len(g2) // 2]), "iqr": 0.04},
            }

        if tool_id == "multivariate.pca":
            mat = inputs["matrix"]
            n_samples = len(mat)
            n_features = len(mat[0])
            k = min(int(inputs.get("n_components", 2)), n_samples, n_features)
            return {
                "n_samples": n_samples,
                "n_features": n_features,
                "n_components": k,
                "feature_names": inputs.get("feature_names") or [f"feature_{j}" for j in range(n_features)],
                "scores": [[round(float(i) * 0.25 + j * 0.1, 4) for j in range(k)] for i in range(n_samples)],
                "loadings": [[round(0.5 / (j + 1), 4) for j in range(n_features)] for _ in range(k)],
                "explained_variance_ratio": [round(1.0 / k, 4) for _ in range(k)],
                "sample_labels": inputs.get("sample_labels"),
                "group_labels": inputs.get("group_labels"),
                "group_summaries": (
                    [{"group": g, "count": 1, "centroid_pc1": 0.1, "centroid_pc2": 0.2} for g in dict.fromkeys(inputs["group_labels"])]
                    if inputs.get("group_labels")
                    else None
                ),
            }

        if tool_id == "multivariate.distance_clustering":
            n = len(inputs["distance_matrix"])
            k = min(int(inputs.get("n_clusters", 2)), n)
            labels = [(i % k) + 1 for i in range(n)]
            clusters = []
            for cid in range(1, k + 1):
                members = [idx for idx, lbl in enumerate(labels) if lbl == cid]
                clusters.append(
                    {
                        "cluster_id": cid,
                        "size": len(members),
                        "medoid_index": members[0],
                        "mean_intra_distance": 0.05,
                        "member_indices": members,
                    }
                )
            return {
                "n_items": n,
                "method": inputs.get("method", "hierarchical"),
                "linkage": inputs.get("linkage", "average"),
                "n_clusters": k,
                "noise_count": 0,
                "labels": labels,
                "clusters": clusters,
                "silhouette_mean": 0.62,
                "mds_coordinates": [[float(i) * 0.2, float(i % 2) * 0.3] for i in range(n)],
            }

        if tool_id == "inference.hypergeometric_enrichment":
            return {
                "p_value": 0.012,
                "fold_enrichment": 2.15,
                "expected_successes": 2.5,
            }

        if tool_id == "models.logistic_regression":
            feats = inputs.get("feature_names") or [f"x{i}" for i in range(len(inputs["x"][0]))]
            coefs = [{"name": "intercept", "estimate": -5.1, "odds_ratio": 0.006, "p_value": 0.04}]
            for name in feats:
                coefs.append({"name": name, "estimate": 7.2, "odds_ratio": 1339.4, "p_value": 0.01})
            return {"coefficients": coefs, "converged": True}

        if tool_id == "models.robust_linear":
            pred_key = next(iter(inputs["numeric_predictors"][0].keys()))
            return {
                "coefficients": [
                    {"term": "intercept", "estimate": -2.45, "p_value": 0.002},
                    {"term": pred_key, "estimate": 5.12, "p_value": 0.0001},
                ],
                "scale": 0.08,
                "converged": True,
            }

        raise AssertionError(f"Unhandled mock tool_id: {tool_id}")


# ---------------------------------------------------------------------------
# Test DB & FastAPI App Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'protein_stats_test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def _build_test_app(session: AsyncSession, toolkit_client: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(protein_stats_router)

    async def _override_session():
        yield session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_toolkit_client] = lambda: toolkit_client
    return app


async def _seed_ensemble_jobs(session: AsyncSession) -> None:
    session.add_all(
        [
            Job(id="j-ref", name="22_Ba", model_id="boltz2", mode="complex", status="completed", params={}),
            Job(id="j-b", name="24_Bb", model_id="boltz2", mode="complex", status="completed", params={}),
            Job(
                id="j-b-child",
                parent_job_id="j-b",
                name="24_Bb_seed3",
                model_id="boltz2",
                mode="complex",
                status="completed",
                params={},
            ),
            Job(id="j-c", name="26_Bc", model_id="boltz2", mode="complex", status="completed", params={}),
        ]
    )
    # Reference job: 3 seeds x 2 samples
    for seed_idx, base in ((1, 0.82), (2, 0.85), (3, 0.88)):
        for sample_idx, eps in ((0, -0.01), (1, 0.01)):
            val = round(base + eps, 4)
            session.add(
                Design(
                    id=f"ref-s{seed_idx}-{sample_idx}",
                    job_id="j-ref",
                    parent_design_id=f"bb_{seed_idx}",
                    name=f"ba_seed_{seed_idx}_sample_{sample_idx}",
                    pdb_path=f"/tmp/j-ref/seed_{seed_idx}/m{sample_idx}.cif",
                    iptm=val,
                    ptm=round(val - 0.03, 4),
                    conf_score=round(val - 0.01, 4),
                )
            )
    # Job B: 2 seeds directly + 1 seed on child job (tests include_children=True)
    for seed_idx, base, owner_jid in ((1, 0.72, "j-b"), (2, 0.75, "j-b"), (3, 0.78, "j-b-child")):
        for sample_idx, eps in ((0, -0.01), (1, 0.01)):
            val = round(base + eps, 4)
            session.add(
                Design(
                    id=f"jb-s{seed_idx}-{sample_idx}",
                    job_id=owner_jid,
                    parent_design_id=f"bb_{seed_idx}",
                    name=f"bb_model_{sample_idx}",
                    pdb_path=f"/tmp/{owner_jid}/model_{sample_idx}.cif",
                    provenance={"native_sample": {"seed": seed_idx, "sample_index": sample_idx}},
                    iptm=val,
                    ptm=round(val - 0.03, 4),
                    conf_score=round(val - 0.02, 4),
                )
            )
    # Job C: 3 seeds x 2 samples
    for seed_idx, base in ((1, 0.64), (2, 0.67), (3, 0.70)):
        for sample_idx, eps in ((0, -0.01), (1, 0.01)):
            val = round(base + eps, 4)
            session.add(
                Design(
                    id=f"jc-s{seed_idx}-{sample_idx}",
                    job_id="j-c",
                    parent_design_id=f"bb_{seed_idx}",
                    name=f"bc_seed_{seed_idx}_sample_{sample_idx}",
                    pdb_path=f"/tmp/j-c/seed_{seed_idx}/m{sample_idx}.cif",
                    iptm=val,
                    ptm=round(val - 0.02, 4),
                    conf_score=round(val - 0.01, 4),
                )
            )
    await session.commit()


# ---------------------------------------------------------------------------
# Static Guard & Helper Unit Tests
# ---------------------------------------------------------------------------


def test_zero_local_duplicate_stats_math_imports() -> None:
    """Ensure neither service nor router imports scipy/numpy/statsmodels/statistics/sklearn."""
    api_root = Path(__file__).resolve().parents[1]
    forbidden = {"scipy", "numpy", "statsmodels", "statistics", "sklearn", "pandas"}
    for rel in ("services/protein_advanced_stats.py", "routers/protein_stats.py"):
        tree = ast.parse((api_root / rel).read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split(".")[0])
        assert not (found & forbidden), f"Forbidden local stats imports in {rel}: {found & forbidden}"


def test_extract_design_metric_columns_and_confidence_fallback() -> None:
    design = SimpleNamespace(
        iptm=None,
        protein_iptm=0.81,
        ptm=0.77,
        conf_score=None,
        mpnn_score=None,
        plddt_overall=float("nan"),
        complex_iplddt=89.5,
        rmsd_overall=1.24,
        pae_interaction=None,
        pae_overall=None,
        confidence_metrics={"confidence_score": 0.83, "i_pae": 4.2, "custom_ddg": -11.4},
    )
    assert extract_design_metric(design, "iptm") == pytest.approx(0.81)
    assert extract_design_metric(design, "ptm") == pytest.approx(0.77)
    assert extract_design_metric(design, "conf_score") == pytest.approx(0.83)
    assert extract_design_metric(design, "plddt") == pytest.approx(89.5)
    assert extract_design_metric(design, "rmsd") == pytest.approx(1.24)
    assert extract_design_metric(design, "pae") == pytest.approx(4.2)
    assert extract_design_metric(design, "custom_ddg") == pytest.approx(-11.4)


def test_extract_design_cluster_key_seed_and_parent_design() -> None:
    from_native = SimpleNamespace(native_sample={"seed": 42}, name="d0", pdb_path=None, parent_design_id="p-9")
    from_name = SimpleNamespace(native_sample=None, confidence_metrics=None, provenance=None, name="run_seed_7_sample_1", pdb_path=None)
    from_path = SimpleNamespace(native_sample=None, confidence_metrics=None, provenance=None, name="m0", pdb_path="/data/job/seed-19/model.cif")
    from_backbone = SimpleNamespace(parent_design_id=None, backbone_id=12, name="seq_0", pdb_path=None)

    assert extract_design_cluster_key(from_native, "seed") == "seed_42"
    assert extract_design_cluster_key(from_native, "parent_design") == "p-9"
    assert extract_design_cluster_key(from_native, "none") is None
    assert extract_design_cluster_key(from_name, "seed") == "seed_7"
    assert extract_design_cluster_key(from_path, "seed") == "seed_19"
    assert extract_design_cluster_key(from_backbone, "parent_design") == "backbone_12"


# ---------------------------------------------------------------------------
# 1. GET /api/analytics/protein-stats/capabilities
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capabilities_ready_partial_and_offline(db_session: AsyncSession) -> None:
    # Ready with all 11 tools
    ready_client = SchemaStrictFakeStatsToolkitClient()
    app = _build_test_app(db_session, ready_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp = await hc.get("/api/analytics/protein-stats/capabilities")
    assert resp.status_code == 200
    data = resp.json()
    assert data["stats_toolkit_status"] == "ready"
    assert data["reason"] is None
    assert data["available_tools"] == list(PROTEIN_STATS_REQUIRED_TOOLS)
    assert data["missing_tools"] == []

    # Ready with subset of tools
    subset = list(PROTEIN_STATS_REQUIRED_TOOLS[:6])
    partial_caps = discover_capabilities(SchemaStrictFakeStatsToolkitClient(available_tools=subset))
    assert partial_caps.stats_toolkit_status == "ready"
    assert partial_caps.available_tools == subset
    assert partial_caps.missing_tools == list(PROTEIN_STATS_REQUIRED_TOOLS[6:])

    # Offline returns HTTP 200 unavailable
    offline_client = SchemaStrictFakeStatsToolkitClient(unavailable_on={"health_ready"})
    app_offline = _build_test_app(db_session, offline_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_offline), base_url="http://test") as hc:
        resp_off = await hc.get("/api/analytics/protein-stats/capabilities")
    assert resp_off.status_code == 200
    off_data = resp_off.json()
    assert off_data["stats_toolkit_status"] == "unavailable"
    assert "offline" in (off_data["reason"] or "").lower()
    assert off_data["available_tools"] == []
    assert off_data["missing_tools"] == list(PROTEIN_STATS_REQUIRED_TOOLS)

    # Non-ready health payload
    degraded = discover_capabilities(SchemaStrictFakeStatsToolkitClient(health_status="degraded"))
    assert degraded.stats_toolkit_status == "unavailable"
    assert "degraded" in (degraded.reason or "")


# ---------------------------------------------------------------------------
# 2. POST /api/analytics/protein-stats/ensemble-inference
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ensemble_inference_full_flow_and_schema_compliance(db_session: AsyncSession) -> None:
    await _seed_ensemble_jobs(db_session)
    client = SchemaStrictFakeStatsToolkitClient()
    app = _build_test_app(db_session, client)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp = await hc.post(
            "/api/analytics/protein-stats/ensemble-inference",
            json={
                "job_ids": ["j-ref", "j-b", "j-c"],
                "reference_job_id": "j-ref",
                "metric": "iptm",
                "random_effect": "seed",
                "n_bootstrap": 250,
                "n_permutations": 250,
                "alpha": 0.05,
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["stats_toolkit_status"] == "ready"
    assert body["reason"] is None
    assert body["reference_job_id"] == "j-ref"
    assert set(body["tools_invoked"]) == {
        "inference.bootstrap_interval",
        "models.linear_mixed_effects",
        "inference.permutation_test",
        "inference.distribution_comparison",
        "inference.adjust_p_values",
    }

    # Groups include child job designs for j-b (6 observations, 3 seed clusters)
    by_job = {g["job_id"]: g for g in body["groups"]}
    assert by_job["j-ref"]["n_observations"] == 6
    assert by_job["j-b"]["n_observations"] == 6
    assert by_job["j-b"]["n_clusters"] == 3
    assert by_job["j-ref"]["bootstrap_ci"]["stats_run"]["run_id"].startswith("run_test_")

    # Mixed effects
    lme = body["mixed_effects"]
    assert lme["status"] == "completed"
    assert lme["random_effect_variance"] == pytest.approx(0.0016)
    assert lme["residual_variance"] == pytest.approx(0.0002)
    assert lme["icc"] == pytest.approx(0.8889)
    assert lme["stats_run"]["tool_id"] == "models.linear_mixed_effects"

    # Pairwise vs reference (j-b and j-c) with BH-FDR
    assert len(body["pairwise_vs_reference"]) == 2
    for pair in body["pairwise_vs_reference"]:
        assert pair["permutation_p"] is not None
        assert pair["permutation_fdr_q"] is not None
        assert pair["wasserstein_distance"] == pytest.approx(0.061)
        assert pair["ks_statistic"] == pytest.approx(0.55)
        assert pair["ks_p"] == pytest.approx(0.021)
        assert pair["js_divergence"] == pytest.approx(0.24)
        assert set(pair["stats_runs"].keys()) == {"permutation", "distribution", "fdr"}
        for run_meta in pair["stats_runs"].values():
            assert run_meta["workspace_id"] == "ws_test_bms"


@pytest.mark.asyncio
async def test_ensemble_inference_parent_design_none_partial_skip_and_offline(db_session: AsyncSession) -> None:
    await _seed_ensemble_jobs(db_session)

    # 1. random_effect='none' skips LME cleanly without degrading status
    c_none = SchemaStrictFakeStatsToolkitClient()
    res_none = await run_ensemble_inference(
        db_session,
        EnsembleInferenceRequest(job_ids=["j-ref", "j-b"], random_effect="none", n_bootstrap=50, n_permutations=50),
        client=c_none,
    )
    assert res_none.stats_toolkit_status == "ready"
    assert res_none.mixed_effects.status == "skipped"
    assert "models.linear_mixed_effects" not in res_none.tools_invoked

    # 2. random_effect='parent_design' uses parent_design_id clusters
    c_parent = SchemaStrictFakeStatsToolkitClient()
    res_parent = await run_ensemble_inference(
        db_session,
        EnsembleInferenceRequest(job_ids=["j-ref", "j-b"], random_effect="parent_design", n_bootstrap=50, n_permutations=50),
        client=c_parent,
    )
    assert res_parent.mixed_effects.status == "completed"
    lme_call = [inp for _w, tid, inp in c_parent.calls if tid == "models.linear_mixed_effects"][0]
    assert set(lme_call["group_ids"]) == {"bb_1", "bb_2", "bb_3"}

    # 3. Partial skip when LME raises StatsToolkitValidationError (too few clusters)
    c_partial = SchemaStrictFakeStatsToolkitClient(
        validation_errors={"models.linear_mixed_effects": "at least two groups with repeated observations are required"}
    )
    res_partial = await run_ensemble_inference(
        db_session,
        EnsembleInferenceRequest(job_ids=["j-ref", "j-b", "j-c"], random_effect="seed", n_bootstrap=50, n_permutations=50),
        client=c_partial,
    )
    assert res_partial.stats_toolkit_status == "partial"
    assert res_partial.mixed_effects.status == "skipped"
    assert "repeated observations" in (res_partial.mixed_effects.reason or "")
    assert len(res_partial.pairwise_vs_reference) == 2
    assert all(g.bootstrap_ci is not None for g in res_partial.groups)

    # 4. Offline returns HTTP 200 unavailable with zero fabricated stats
    c_offline = SchemaStrictFakeStatsToolkitClient(unavailable_on={"resolve_workspace_id"})
    app = _build_test_app(db_session, c_offline)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp_off = await hc.post(
            "/api/analytics/protein-stats/ensemble-inference",
            json={"job_ids": ["j-ref", "j-b"]},
        )
        resp_404 = await hc.post(
            "/api/analytics/protein-stats/ensemble-inference",
            json={"job_ids": ["does-not-exist"]},
        )
        resp_422 = await hc.post(
            "/api/analytics/protein-stats/ensemble-inference",
            json={"job_ids": ["j-ref", "j-b"], "reference_job_id": "j-c"},
        )
    assert resp_off.status_code == 200
    off = resp_off.json()
    assert off["stats_toolkit_status"] == "unavailable"
    assert off["mixed_effects"]["status"] == "unavailable"
    assert off["pairwise_vs_reference"] == []
    assert off["tools_invoked"] == []
    assert all(g["bootstrap_ci"] is None for g in off["groups"])
    assert resp_404.status_code == 404
    assert resp_422.status_code == 422


# ---------------------------------------------------------------------------
# 3. POST /api/analytics/protein-stats/paired-compare
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_paired_compare_explicit_and_job_backed(db_session: AsyncSession) -> None:
    await _seed_ensemble_jobs(db_session)
    client = SchemaStrictFakeStatsToolkitClient()
    app = _build_test_app(db_session, client)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp = await hc.post(
            "/api/analytics/protein-stats/paired-compare",
            json={
                "label_a": "Apo",
                "label_b": "Holo",
                "metric": "iptm",
                "pairs": [
                    {"pair_id": "p1", "job_id_a": "j-c", "job_id_b": "j-ref"},
                    {"pair_id": "p2", "job_id_a": "j-b", "job_id_b": "j-ref"},
                    {"pair_id": "p3", "value_a": 0.70, "value_b": 0.85},
                    {"pair_id": "p4", "value_a": 0.68, "value_b": 0.83},
                ],
                "n_bootstrap": 200,
                "alpha": 0.05,
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["stats_toolkit_status"] == "ready"
    assert data["n_pairs"] == 4
    assert len(data["pairs"]) == 4
    # Job medians resolved via Stats Toolkit descriptive.summary (zero local math)
    assert "descriptive.summary" in data["tools_invoked"]
    assert {
        "inference.wilcoxon_signed_rank",
        "inference.paired_t",
        "inference.bootstrap_interval",
    }.issubset(set(data["tools_invoked"]))
    assert data["wilcoxon"]["p_value"] == pytest.approx(0.03125)
    assert data["wilcoxon"]["stats_run"]["tool_id"] == "inference.wilcoxon_signed_rank"
    assert data["paired_t"]["ci_low"] == pytest.approx(0.09)
    assert data["paired_t"]["ci_high"] == pytest.approx(0.19)
    assert data["delta_bootstrap_ci"]["stats_run"]["tool_id"] == "inference.bootstrap_interval"


@pytest.mark.asyncio
async def test_paired_compare_partial_skip_and_offline(db_session: AsyncSession) -> None:
    # Partial skip on Wilcoxon validation error (e.g. all zero differences)
    c_partial = SchemaStrictFakeStatsToolkitClient(
        validation_errors={"inference.wilcoxon_signed_rank": "all paired differences are zero"}
    )
    res = await run_paired_compare(
        db_session,
        PairedCompareRequest(
            label_a="WT",
            label_b="Mut",
            metric="iptm",
            pairs=[
                PairedCompareEntry(pair_id="a", value_a=0.71, value_b=0.82),
                PairedCompareEntry(pair_id="b", value_a=0.69, value_b=0.80),
                PairedCompareEntry(pair_id="c", value_a=0.73, value_b=0.85),
            ],
            n_bootstrap=100,
        ),
        client=c_partial,
    )
    assert res.stats_toolkit_status == "partial"
    assert res.wilcoxon is not None and res.wilcoxon.status == "skipped"
    assert res.paired_t is not None and res.paired_t.status == "completed"
    assert res.delta_bootstrap_ci is not None and res.delta_bootstrap_ci.status == "completed"

    # Offline returns HTTP 200 unavailable
    c_offline = SchemaStrictFakeStatsToolkitClient(unavailable_on={"inference.wilcoxon_signed_rank"})
    app = _build_test_app(db_session, c_offline)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp_off = await hc.post(
            "/api/analytics/protein-stats/paired-compare",
            json={
                "pairs": [
                    {"pair_id": "a", "value_a": 0.7, "value_b": 0.8},
                    {"pair_id": "b", "value_a": 0.6, "value_b": 0.75},
                ]
            },
        )
        resp_404 = await hc.post(
            "/api/analytics/protein-stats/paired-compare",
            json={"pairs": [{"pair_id": "bad", "job_id_a": "missing", "value_b": 0.8}]},
        )
    assert resp_off.status_code == 200
    off = resp_off.json()
    assert off["stats_toolkit_status"] == "unavailable"
    assert off["wilcoxon"] is None
    assert off["paired_t"] is None
    assert off["delta_bootstrap_ci"] is None
    assert off["tools_invoked"] == []
    assert resp_404.status_code == 404


# ---------------------------------------------------------------------------
# 4. POST /api/analytics/protein-stats/calibration-screening
# ---------------------------------------------------------------------------


def _sample_calibration_records(n: int = 12) -> list[dict[str, Any]]:
    records = []
    for idx in range(n):
        is_pos = idx < (n // 2)
        records.append(
            {
                "record_id": f"r{idx}",
                "label_positive": is_pos,
                "assay_value": round(2.5 - idx * 0.18, 3),
                "category": "scaffold_A" if idx < (n // 2) + 1 else "scaffold_B",
                "metrics": {
                    "iptm": round(0.92 - idx * 0.03, 4),
                    "ptm": round(0.86 - idx * 0.025, 4),
                    "conf_score": round(0.81 - idx * 0.02, 4),
                },
            }
        )
    return records


@pytest.mark.asyncio
async def test_calibration_screening_full_flow_sorted_leaderboard(db_session: AsyncSession) -> None:
    # Force distinct ROC-AUCs by first score so we verify descending sort by roc_auc
    client = SchemaStrictFakeStatsToolkitClient(
        classification_auc_by_first_score={0.92: 0.94, 0.86: 0.78, 0.81: 0.89}
    )
    app = _build_test_app(db_session, client)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp = await hc.post(
            "/api/analytics/protein-stats/calibration-screening",
            json={
                "records": _sample_calibration_records(12),
                "metrics": ["ptm", "conf_score", "iptm"],
                "enrichment_category": "scaffold_A",
                "top_k_fraction": 0.2,
                "regression_metric": "iptm",
                "alpha": 0.05,
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["stats_toolkit_status"] == "ready"
    assert data["n_total"] == 12
    assert data["n_positive"] == 6
    assert data["n_negative"] == 6

    # Sorted strictly by roc_auc descending: iptm (0.94) > conf_score (0.89) > ptm (0.78)
    lb = data["classification_leaderboard"]
    assert [entry["metric"] for entry in lb] == ["iptm", "conf_score", "ptm"]
    assert lb[0]["roc_auc"] == pytest.approx(0.94)
    assert lb[0]["optimal_threshold"] == pytest.approx(0.77)
    assert "top_20%" in lb[0]["enrichment_factors"]
    assert lb[0]["stats_run"]["tool_id"] == "ranking.classification_metrics"

    assert data["enrichment"]["status"] == "completed"
    assert data["enrichment"]["category"] == "scaffold_A"
    assert data["enrichment"]["p_value"] == pytest.approx(0.012)
    assert data["enrichment"]["fold_enrichment"] == pytest.approx(2.15)

    # Logistic odds_ratios exclude intercept
    assert data["logistic_regression"]["status"] == "completed"
    or_names = [row["name"] for row in data["logistic_regression"]["odds_ratios"]]
    assert "intercept" not in or_names
    assert or_names == ["ptm", "conf_score", "iptm"]

    assert data["robust_linear"]["status"] == "completed"
    assert data["robust_linear"]["metric"] == "iptm"
    assert data["robust_linear"]["slope"] == pytest.approx(5.12)
    assert data["robust_linear"]["intercept"] == pytest.approx(-2.45)

    assert set(data["tools_invoked"]) == {
        "ranking.classification_metrics",
        "inference.hypergeometric_enrichment",
        "models.logistic_regression",
        "models.robust_linear",
    }


@pytest.mark.asyncio
async def test_calibration_screening_db_jobs_partial_skip_and_offline(db_session: AsyncSession) -> None:
    await _seed_ensemble_jobs(db_session)

    # 1. DB-backed positive/negative jobs (>=10 rows across j-ref + j-b)
    c_db = SchemaStrictFakeStatsToolkitClient()
    res_db = await run_calibration_screening(
        db_session,
        CalibrationScreeningRequest(
            positive_job_ids=["j-ref"],
            negative_job_ids=["j-b"],
            metrics=["iptm", "ptm"],
        ),
        client=c_db,
    )
    assert res_db.stats_toolkit_status == "ready"
    assert res_db.n_total == 12
    assert res_db.n_positive == 6
    assert res_db.n_negative == 6
    assert len(res_db.classification_leaderboard) == 2
    assert res_db.logistic_regression.status == "completed"
    assert res_db.enrichment.status == "skipped"
    assert res_db.robust_linear.status == "skipped"

    # 2. Fewer than 10 rows skips logistic regression without invoking it
    c_small = SchemaStrictFakeStatsToolkitClient()
    small_recs = [CalibrationRecordInput(**r) for r in _sample_calibration_records(6)]
    res_small = await run_calibration_screening(
        db_session,
        CalibrationScreeningRequest(records=small_recs, metrics=["iptm"]),
        client=c_small,
    )
    assert res_small.logistic_regression.status == "skipped"
    assert "models.logistic_regression" not in res_small.tools_invoked

    # 3. Partial skip when logistic_regression raises StatsToolkitValidationError
    c_partial = SchemaStrictFakeStatsToolkitClient(
        validation_errors={"models.logistic_regression": "quasi-complete separation detected"}
    )
    res_partial = await run_calibration_screening(
        db_session,
        CalibrationScreeningRequest(
            records=[CalibrationRecordInput(**r) for r in _sample_calibration_records(12)],
            metrics=["iptm"],
            enrichment_category="scaffold_A",
            regression_metric="iptm",
        ),
        client=c_partial,
    )
    assert res_partial.stats_toolkit_status == "partial"
    assert res_partial.logistic_regression.status == "skipped"
    assert "separation" in (res_partial.logistic_regression.reason or "")
    assert len(res_partial.classification_leaderboard) == 1
    assert res_partial.enrichment.status == "completed"
    assert res_partial.robust_linear.status == "completed"

    # 4. Offline returns HTTP 200 unavailable with zero fabricated stats
    c_offline = SchemaStrictFakeStatsToolkitClient(unavailable_on={"resolve_workspace_id"})
    app = _build_test_app(db_session, c_offline)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hc:
        resp_off = await hc.post(
            "/api/analytics/protein-stats/calibration-screening",
            json={"records": _sample_calibration_records(12), "enrichment_category": "scaffold_A"},
        )
        resp_404 = await hc.post(
            "/api/analytics/protein-stats/calibration-screening",
            json={"positive_job_ids": ["no-such-job"]},
        )
    assert resp_off.status_code == 200
    off = resp_off.json()
    assert off["stats_toolkit_status"] == "unavailable"
    assert off["classification_leaderboard"] == []
    assert off["enrichment"]["status"] == "unavailable"
    assert off["logistic_regression"]["status"] == "unavailable"
    assert off["robust_linear"]["status"] == "unavailable"
    assert off["tools_invoked"] == []
    assert resp_404.status_code == 404


@pytest.mark.asyncio
async def test_all_eleven_required_tools_schema_exercised(db_session: AsyncSession) -> None:
    """End-to-end guard proving all required protein-stats tools are invoked and schema-validated."""
    await _seed_ensemble_jobs(db_session)
    # Add one extra job so factorial-matrix has a complete 2x2 multi-seed grid
    session = db_session
    session.add(Job(id="j-d", name="28_Bd", model_id="boltz2", mode="complex", status="completed", params={}))
    for seed_idx, base in ((1, 0.58), (2, 0.61), (3, 0.64)):
        for sample_idx, eps in ((0, -0.01), (1, 0.01)):
            val = round(base + eps, 4)
            session.add(
                Design(
                    id=f"jd-s{seed_idx}-{sample_idx}",
                    job_id="j-d",
                    name=f"bd_seed_{seed_idx}_sample_{sample_idx}",
                    pdb_path=f"/tmp/j-d/seed_{seed_idx}/m{sample_idx}.cif",
                    iptm=val,
                    ptm=round(val - 0.02, 4),
                    conf_score=round(val - 0.01, 4),
                )
            )
    await session.commit()

    client = SchemaStrictFakeStatsToolkitClient()

    await run_ensemble_inference(
        db_session,
        EnsembleInferenceRequest(
            job_ids=["j-ref", "j-b", "j-c"],
            reference_job_id="j-ref",
            metric="iptm",
            random_effect="seed",
            n_bootstrap=100,
            n_permutations=100,
        ),
        client=client,
    )
    await run_paired_compare(
        db_session,
        PairedCompareRequest(
            pairs=[
                PairedCompareEntry(pair_id="p1", value_a=0.70, value_b=0.84),
                PairedCompareEntry(pair_id="p2", value_a=0.68, value_b=0.81),
                PairedCompareEntry(pair_id="p3", value_a=0.72, value_b=0.86),
            ],
            n_bootstrap=100,
        ),
        client=client,
    )
    await run_calibration_screening(
        db_session,
        CalibrationScreeningRequest(
            records=[CalibrationRecordInput(**r) for r in _sample_calibration_records(12)],
            metrics=["iptm", "ptm"],
            enrichment_category="scaffold_A",
            regression_metric="iptm",
        ),
        client=client,
    )
    await run_factorial_matrix(
        db_session,
        FactorialMatrixRequest(
            factor_rows=[
                FactorialCellSpec(job_id="j-ref", row_factor="T1", col_factor="B1"),
                FactorialCellSpec(job_id="j-b", row_factor="T1", col_factor="B2"),
                FactorialCellSpec(job_id="j-c", row_factor="T2", col_factor="B1"),
                FactorialCellSpec(job_id="j-d", row_factor="T2", col_factor="B2"),
            ],
            metric="iptm",
            aggregation_unit="seed_mean",
        ),
        client=client,
    )

    invoked = {tool_id for _ws, tool_id, _inp in client.calls}
    missing = set(PROTEIN_STATS_REQUIRED_TOOLS) - invoked
    assert not missing, f"Required tools never invoked: {sorted(missing)}"
