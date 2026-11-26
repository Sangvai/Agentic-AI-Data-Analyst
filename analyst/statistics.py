def describe(path, profile, table, field):
    from .sqlite_tools import query, quote

    info = profile["tables"].get(table, {}).get("columns", {}).get(field)
    if not info or info["type"] != "number":
        raise ValueError("Select an available numeric column.")
    col = quote(field)
    sql = f"SELECT COUNT({col}) AS count, MIN({col}) AS minimum, MAX({col}) AS maximum, AVG({col}) AS mean FROM {quote(table)}"
    result = query(path, profile["tables"], sql)
    return dict(zip(result["columns"], result["rows"][0], strict=True))


def anomalies(path, profile, table, field, group=None, minimum=8):
    import pandas as pd
    from .sqlite_tools import query, quote

    columns = profile["tables"].get(table, {}).get("columns", {})
    if field not in columns or columns[field]["type"] != "number" or (group is not None and group not in columns):
        raise ValueError("Choose a numeric value and an optional valid comparison column.")
    if not 4 <= minimum <= 1000:
        raise ValueError("Minimum group size must be between 4 and 1,000.")
    source = quote(table)
    axis = quote(group) if group is not None else "'All rows'"
    metric = quote(field)
    sql = f"SELECT {metric} AS value, {axis} AS comparison_group FROM {source} WHERE {metric} IS NOT NULL"
    result = query(path, profile["tables"], sql, max_rows=20000, seconds=4)
    frame = pd.DataFrame(result["rows"], columns=result["columns"])
    flags = []
    skipped = 0
    for key, rows in frame.groupby("comparison_group", dropna=False, sort=False):
        if len(rows) < minimum:
            skipped += 1
            continue
        q1, q3 = rows["value"].quantile([0.25, 0.75], interpolation="linear")
        spread = q3 - q1
        low, high = q1 - 1.5 * spread, q3 + 1.5 * spread
        for value in rows.loc[~rows["value"].between(low, high), "value"]:
            flags.append({"value": float(value), "group": None if pd.isna(key) else key,
                          "lower": float(low), "upper": float(high), "sample_size": len(rows)})
    return {"method": "Tukey 1.5×IQR fences using linear quartiles. Flags identify unusual observations.",
            "flags": flags[:500], "flag_count": len(flags), "skipped_small_groups": skipped,
            "minimum_group_size": minimum, "non_null_sample": len(frame)}

