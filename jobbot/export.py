"""Export the application tracker to Excel (one row per application, JD included)."""
from __future__ import annotations

import io

import pandas as pd

from . import geo

EXCEL_CELL_LIMIT = 32000  # Excel's hard cap is 32,767 characters per cell


def application_rows(apps: list[dict]) -> list[dict]:
    rows = []
    for a in apps:
        snap = a.get("snapshot") or {}
        cc = snap.get("country") or a.get("country") or geo.infer_country(a.get("location"))
        hist = a.get("stage_history") or []
        rows.append({
            "Applied on": (a.get("applied_at") or a.get("updated_at") or "")[:10],
            "Company": a.get("company") or "",
            "Title": a.get("title") or "",
            "Location": a.get("location") or "",
            "Country": geo.CATALOG[cc].name if cc in geo.CATALOG else "",
            "Stage": a.get("stage") or "applied",
            "Last update": (hist[-1]["at"][:10] if hist else ""),
            "Follow up": a.get("follow_up") or "",
            "Overall": snap.get("overall"),
            "AI fit": snap.get("fit"),
            "Role": snap.get("role"),
            "Skills": snap.get("skills"),
            "Seniority": snap.get("seniority"),
            "Geo fit": snap.get("geo"),
            "Why it fits": "; ".join(snap.get("reasons") or []),
            "Gaps": "; ".join(snap.get("gaps") or []),
            "CV version": a.get("cv_label") or "",
            "Notes": a.get("notes") or "",
            "Link": a.get("url") or "",
            "Stage history": " → ".join(f"{h['stage']} ({h['at'][:10]})" for h in hist),
            "JD (as applied)": (a.get("jd") or "")[:EXCEL_CELL_LIMIT],
        })
    return rows


def to_xlsx(apps: list[dict]) -> bytes:
    df = pd.DataFrame(application_rows(apps))
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, index=False, sheet_name="Applications")
        ws = xw.sheets["Applications"]
        widths = {"Company": 24, "Title": 36, "Why it fits": 50, "Gaps": 50, "Notes": 40, "Link": 40,
                  "Stage history": 40, "JD (as applied)": 80}
        for i, col in enumerate(df.columns, start=1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = widths.get(col, 13)
        ws.freeze_panes = "D2"
    return buf.getvalue()
