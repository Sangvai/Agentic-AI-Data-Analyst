def chart_for(result, group=None):
    rows, columns = result["rows"], result["columns"]
    if len(columns) != 2 or not 2 <= len(rows) <= 50:
        return None
    if not all(type(row[1]) in (int, float) or row[1] is None for row in rows):
        return None
    import json
    import re
    import plotly.graph_objects as go

    labels, values = zip(*rows, strict=True)
    time_grain = group and group.get("grain") in ("day", "month", "year")
    if group is None:
        time_grain = all(isinstance(label, str) and re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", label) for label in labels)
    if time_grain:
        trace = go.Scatter(x=labels, y=values, mode="lines+markers", connectgaps=False)
    else:
        trace = go.Bar(x=["(missing)" if label is None else str(label) for label in labels], y=values)
    figure = go.Figure(trace)
    figure.update_layout(template="plotly_white", xaxis_title=(group or {}).get("column", columns[0]),
                         yaxis_title=columns[1], margin=dict(l=24, r=24, t=16, b=44), height=340)
    if not time_grain:
        figure.update_xaxes(type="category")
    return json.loads(figure.to_json())


def summarize(result):
    columns, rows = result["columns"], result["rows"]
    if not rows:
        return "No rows match the query."
    if len(columns) == 1 and len(rows) == 1:
        value = rows[0][0]
        return "No numeric result is available for this selection." if value is None else f"{columns[0].capitalize()} = {value:,}." if isinstance(value, (float, int)) else f"{columns[0]} = {value}."
    if len(rows) == 1:
        return " · ".join(f"{name} = {value if value is not None else 'missing'}" for name, value in zip(columns, rows[0], strict=True))
    return f"Returned {len(rows):,} result rows. The result table shows the values for each row."

