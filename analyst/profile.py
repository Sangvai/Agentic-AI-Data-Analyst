from datetime import date
from itertools import combinations
import re


def profile_frames(frames):
    profiles = {}
    for name, frame in frames.items():
        columns = {}
        for column, series in frame.items():
            present = series.dropna()
            kind = series.dtype.kind
            info = {
                "type": "number" if kind in "biuf" else "text",
                "missing": int(series.isna().sum()),
                "distinct": int(present.nunique()),
            }
            if info["type"] == "number" and len(present):
                info["min"] = float(present.min())
                info["max"] = float(present.max())
            if kind in "OUS" and len(present):
                values = present.astype(str).unique().tolist()
                try:
                    if all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in values):
                        days = [date.fromisoformat(value).isoformat() for value in values]
                        info.update(type="date", min=min(days), max=max(days))
                except ValueError:
                    pass
            columns[column] = info
        profiles[name] = {
            "rows": len(frame),
            "duplicate_rows": int(frame.duplicated().sum()),
            "columns": columns,
            "preview": frame.head(8).astype(object).where(frame.head(8).notna(), None).values.tolist(),
        }
    return profiles


def infer_links(profiles):
    links = []
    for left, right in combinations(profiles, 2):
        lc, rc = profiles[left]["columns"], profiles[right]["columns"]
        for key in sorted(lc.keys() & rc.keys()):
            if not key.lower().endswith("_id") or lc[key]["type"] != rc[key]["type"]:
                continue
            for fact, dim in ((left, right), (right, left)):
                info = profiles[dim]["columns"][key]
                if info["distinct"] == profiles[dim]["rows"] and not info["missing"]:
                    links.append([fact, key, dim, key])
    return links


def context(profile):
    """Model context contains schema and date ranges, with no uploaded cell text."""
    return {
        "tables": {
            name: {key: value for key, value in table.items() if key != "preview"}
            for name, table in profile["tables"].items()
        },
        "links": profile["links"],
    }

