from datetime import date
from typing import Literal, TypedDict

from .sqlite_tools import QueryError, query, quote


class PlanError(ValueError):
    pass


class AnalysisPlan(TypedDict, total=False):
    table: str
    metric: dict
    group: dict
    filters: list[dict]
    period: dict
    join: list[str]
    top: Literal["highest", "lowest"]


def _quarter_before(day):
    month = ((day.month - 1) // 3) * 3 + 1
    end = date(day.year, month, 1)
    start = date(day.year - 1, 10, 1) if month == 1 else date(day.year, month - 3, 1)
    return start.isoformat(), end.isoformat()


def compile_plan(path, schema, plan: AnalysisPlan, confirmed=()):
    """Validate the proposed grain and compile SQL from known components."""
    if not isinstance(plan, dict) or plan.keys() - AnalysisPlan.__annotations__.keys():
        raise PlanError("Use only supported analysis-plan fields.")
    tables = schema["tables"]
    base = plan.get("table")
    if not isinstance(base, str) or base not in tables:
        raise PlanError("The requested source table is missing.")
    source = quote(base)
    checks = ["Source table, referenced columns, and metric types checked against the profile."]
    joined = plan.get("join")
    if joined is not None:
        if not isinstance(joined, list) or len(joined) != 4 or any(not isinstance(key, str) for key in joined):
            raise PlanError("Join must contain the fact table, fact key, dimension table and dimension key.")
        left, key, right, target = joined
        if left != base or left == right or right not in tables or key not in tables[left]["columns"] or target not in tables[right]["columns"]:
            raise PlanError("Join tables or key columns are missing.")
        if joined not in [*schema["links"], *confirmed]:
            raise PlanError("Join relationship is unconfirmed. Confirm the table and key mapping first.")
        li, ri = tables[left]["columns"][key], tables[right]["columns"][target]
        if li["type"] != ri["type"]:
            raise PlanError("Join key types differ.")
        dimension = quote(right)
        lcol, rcol = f'{quote(left)}.{quote(key)}', f'{dimension}.{quote(target)}'
        on = f"{lcol} = {rcol}"
        source += f" LEFT JOIN {dimension} ON {on}"
        audit = query(path, tables, (
            f"SELECT (SELECT COUNT(*) FROM {quote(left)}), COUNT(*), "
            f"COUNT(*) - COUNT({rcol}) FROM {source}"
        ))["rows"][0]
        if audit[0] != audit[1]:
            raise PlanError(f"Join would duplicate base rows ({audit[0]:,} to {audit[1]:,}). Use a unique dimension key.")
        if ri["missing"] or ri["distinct"] != tables[right]["rows"]:
            raise PlanError("The dimension key must be unique and non-null.")
        if audit[2] == audit[0]:
            raise PlanError("No base rows match the proposed dimension key.")
        checks.append(f"LEFT JOIN preserves {audit[0]:,} base rows. {audit[2]:,} have no matching dimension key.")

    def column(ref, required_type=None):
        if not isinstance(ref, dict):
            raise PlanError("Column reference must specify a table and column.")
        table, col = ref.get("table"), ref.get("column")
        allowed = [base] if joined is None else [base, joined[2]]
        if not isinstance(table, str) or not isinstance(col, str) or table not in allowed or col not in tables[table]["columns"]:
            raise PlanError("A referenced column is missing or its table is outside the approved join.")
        kind = tables[table]["columns"][col]["type"]
        if required_type and kind != required_type:
            raise PlanError(f"{table}.{col} must be {required_type}; found {kind}.")
        return f"{quote(table)}.{quote(col)}", tables[table]["columns"][col]

    metric = plan.get("metric", {})
    op = metric.get("op") if isinstance(metric, dict) else None
    if op == "count":
        measure = "COUNT(*)"
        definition = "Count of source rows after filtering."
    elif op in ("count_nonnull", "count_distinct", "missing"):
        col, _ = column(metric.get("field"))
        measure = {
            "count_nonnull": f"COUNT({col})",
            "count_distinct": f"COUNT(DISTINCT {col})",
            "missing": f"COUNT(*) - COUNT({col})",
        }[op]
        definition = f"{op.replace('_', ' ').capitalize()} of {col}."
    elif op in ("sum", "avg", "min", "max"):
        col, _ = column(metric.get("field"), "number")
        measure = f"{op.upper()}({col})"
        definition = f"{op.upper()} of {col}, excluding null values."
    elif op == "ratio":
        num, _ = column(metric.get("field"), "number")
        den, _ = column(metric.get("denominator"), "number")
        paired = f"{num} IS NOT NULL AND {den} IS NOT NULL"
        measure = f"1.0 * SUM(CASE WHEN {paired} THEN {num} END) / NULLIF(SUM(CASE WHEN {paired} THEN {den} END), 0)"
        definition = f"SUM({num}) divided by SUM({den}) over paired non-null rows. A zero denominator gives a null result."
        checks.append("The ratio uses paired non-null rows, floating-point division, and a zero-denominator guard.")
    else:
        raise PlanError("Unsupported metric. Use a count, sum, average, min, max, or ratio of sums.")

    conditions = []
    bindings = []
    filters = plan.get("filters", [])
    if not isinstance(filters, list) or len(filters) > 8:
        raise PlanError("Use at most eight filters.")
    operators = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
    for rule in filters:
        if not isinstance(rule, dict):
            raise PlanError("Invalid filter.")
        field, info = column(rule.get("field"))
        operator = rule.get("op")
        if operator in ("is_null", "not_null"):
            conditions.append(f"{field} IS " + ("NULL" if operator == "is_null" else "NOT NULL"))
            continue
        value = rule.get("value")
        if not isinstance(operator, str) or operator not in operators or type(value) not in (str, int, float):
            raise PlanError("Use a supported comparison and a scalar filter value.")
        if info["type"] == "number" and type(value) not in (int, float):
            raise PlanError("Numeric comparisons require numeric filter values.")
        if info["type"] != "number" and not isinstance(value, str):
            raise PlanError("Text and date comparisons require text filter values.")
        if isinstance(value, float) and not float("-inf") < value < float("inf"):
            raise PlanError("Numeric filter values must be finite.")
        if info["type"] == "date":
            _iso_date(value)
        conditions.append(f"{field} {operators[operator]} ?")
        bindings.append(value)

    period = plan.get("period")
    dates = None
    if period is not None:
        if not isinstance(period, dict):
            raise PlanError("Invalid date range.")
        field, info = column(period.get("field"), "date")
        if period.get("preset") == "last_quarter":
            start, end = _quarter_before(date.fromisoformat(info["max"]))
            source_note = f"Quarter before the latest observed date ({info['max']})."
        else:
            start, end = _iso_date(period.get("start")), _iso_date(period.get("end"))
            source_note = "Explicit date bounds."
        if start >= end:
            raise PlanError("Date bounds must be increasing.")
        conditions.append(f"{field} >= ? AND {field} < ?")
        bindings.extend([start, end])
        dates = {"column": field, "start_inclusive": start, "end_exclusive": end, "basis": source_note}
        checks.append("Date column and inclusive-start, exclusive-end bounds checked.")
    if filters:
        checks.append(f"{len(filters)} typed filter(s) checked and bound as parameters.")
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    group = plan.get("group")
    top = plan.get("top")
    if top is not None and (top not in ("highest", "lowest") or group is None):
        raise PlanError("Ranking needs a grouping column and highest or lowest.")
    if group is None:
        sql = f'SELECT {measure} AS value FROM {source}{where}'
    else:
        grain = group.get("grain", "category") if isinstance(group, dict) else None
        if grain not in ("category", "day", "month", "year"):
            raise PlanError("Use category, day, month or year grouping.")
        axis, _ = column(group, "date" if grain != "category" else None)
        if grain in ("month", "year"):
            axis = f"SUBSTR({axis}, 1, {7 if grain == 'month' else 4})"
        grouped = f'SELECT {axis} AS label, {measure} AS value FROM {source}{where} GROUP BY {axis}'
        if top:
            direction = "DESC" if top == "highest" else "ASC"
            sql = (
                f'WITH grouped AS ({grouped}), ranked AS (SELECT label, value, '
                f'DENSE_RANK() OVER (ORDER BY value {direction}) AS position FROM grouped WHERE value IS NOT NULL) '
                'SELECT label, value FROM ranked WHERE position = 1 ORDER BY label'
            )
        else:
            sql = grouped + " ORDER BY label"
        checks.append("One output row per group. Null labels remain visible, and rankings return all ties.")
    return {
        "sql": sql, "params": bindings, "checks": checks,
        "applied": {"source": base, "metric": definition, "group": group, "filters": filters,
                    "date_range": dates, "join": joined, "ranking": top},
    }


def _iso_date(raw):
    try:
        day = date.fromisoformat(raw)
        if day.isoformat() == raw:
            return raw
    except (TypeError, ValueError):
        pass
    raise PlanError("Use calendar dates in YYYY-MM-DD format.")


def validate_result(compiled, result):
    rows, headers = result["rows"], result["columns"]
    group = compiled["applied"]["group"]
    expected = ["label", "value"] if group else ["value"]
    if headers != expected or (not group and len(rows) != 1):
        raise PlanError("Result shape disagrees with the planned aggregation.")
    if group and len({row[0] for row in rows}) != len(rows):
        raise PlanError("Result has duplicate grouping labels.")
    if any(value is not None and (type(value) not in (int, float) or not float("-inf") < value < float("inf"))
           for *_, value in rows):
        raise PlanError("The metric returned a nonnumeric or nonfinite value.")
    checks = [*compiled["checks"], "Result headers, aggregation grain and finite numeric values checked."]
    if any(row[-1] is None for row in rows):
        checks.append("A null metric indicates no usable values or, for a ratio, a zero denominator.")
    return checks

