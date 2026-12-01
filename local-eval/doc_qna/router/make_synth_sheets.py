"""Synthetic spreadsheets (xlsx / csv) of very different sizes, plus questions on them, for the router.

Real data has only 5 workbooks, and the router misses most real spreadsheet sandbox cases ("how many rows
in the Asset Master sheet", "distinct Risk_Level values", "what charts are embedded"). The same question
can need code on a 30,000-row sheet and not on a 12-row one, so every file gets one count / aggregate /
distinct question whatever its size; Fable labels each question with the file's row counts in view.

    python make_synth_sheets.py --files 160 --workers 2      # files -> data/synth_sheets/files/, raw.jsonl
    python make_synth_sheets.py --cases-only                  # raw.jsonl -> ../cases_synth_sheets.json
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import random
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from gen_sandbox_questions import BANNED, DOC_QNA, OPENAI_MODEL, ROUTER, ContentFiltered, call_openai, parse_json

OUT_DIR = ROUTER / "data/synth_sheets"
FILES = OUT_DIR / "files"
RAW = OUT_DIR / "raw.jsonl"
CASES_OUT = DOC_QNA / "cases_synth_sheets.json"

FIRST = ["Ana", "Ben", "Chen", "Dev", "Eva", "Femi", "Gus", "Hana", "Ivan", "Jia", "Kofi", "Lea", "Mo", "Nia",
         "Omar", "Priya", "Raj", "Sara", "Tom", "Uma", "Vik", "Wen", "Yuki", "Zoe"]
LAST = ["Patel", "Smith", "Garcia", "Kim", "Nguyen", "Okafor", "Rossi", "Silva", "Tanaka", "Weber", "Khan", "Lopez"]
SITES = ["London", "Austin", "Pune", "Singapore", "Dublin", "Toronto", "Sydney", "Frankfurt", "Hyderabad"]
GROUPS = ["Service Desk", "Network Ops", "Database Team", "Cloud Platform", "Security Ops", "App Support"]


def _name(r):
    return f"{r.choice(FIRST)} {r.choice(LAST)}"


def _date(r, start=dt.date(2023, 1, 1), days=900):
    return start + dt.timedelta(days=r.randrange(days))


def _w(r, items, weights):
    return r.choices(items, weights)[0]


# domain -> (main sheet name, base file name, columns: (name, generator(r, i)))
DOMAINS = {
    "tickets": ("Ticket Log", "ticket_log", [
        ("Ticket_ID", lambda r, i: f"INC{1000000 + i:07d}"), ("Opened", lambda r, i: _date(r)),
        ("Priority", lambda r, i: _w(r, ["P1", "P2", "P3", "P4"], [5, 15, 45, 35])),
        ("Category", lambda r, i: r.choice(["Network", "Hardware", "Software", "Access", "Email"])),
        ("Assigned_Group", lambda r, i: r.choice(GROUPS)),
        ("Status", lambda r, i: _w(r, ["Open", "In Progress", "Resolved", "Closed"], [10, 15, 30, 45])),
        ("Resolution_Hours", lambda r, i: round(r.lognormvariate(2, 1), 1)),
        ("SLA_Met", lambda r, i: _w(r, ["Yes", "No"], [82, 18]))]),
    "assets": ("Asset Master", "asset_master", [
        ("Asset_Tag", lambda r, i: f"AST-{50000 + i}"),
        ("Asset_Type", lambda r, i: r.choice(["Laptop", "Desktop", "Monitor", "Server", "Phone", "Printer"])),
        ("Model", lambda r, i: r.choice(["X1 Carbon", "Latitude 7440", "EliteBook 840", "PowerEdge R650", "iPhone 14", "U2723QE"])),
        ("Location", lambda r, i: r.choice(SITES)), ("Owner", lambda r, i: _name(r)),
        ("Purchase_Date", lambda r, i: _date(r, dt.date(2019, 1, 1), 2000)),
        ("Cost_USD", lambda r, i: round(r.uniform(150, 9000), 2)),
        ("Risk_Level", lambda r, i: _w(r, ["Low", "Medium", "High", "Critical"], [50, 30, 15, 5]))]),
    "orders": ("Orders", "sales_orders", [
        ("Order_ID", lambda r, i: f"SO-{200000 + i}"), ("Order_Date", lambda r, i: _date(r)),
        ("Region", lambda r, i: r.choice(["EMEA", "NA", "LATAM", "APAC"])),
        ("Customer", lambda r, i: r.choice(["Acme Corp", "Globex", "Initech", "Umbrella", "Stark Ltd", "Wayne plc", "Hooli"])),
        ("Product", lambda r, i: r.choice(["Widget A", "Widget B", "Gizmo Pro", "Gizmo Lite", "Service Pack"])),
        ("Quantity", lambda r, i: r.randint(1, 250)), ("Unit_Price", lambda r, i: round(r.uniform(5, 400), 2)),
        ("Discount_Pct", lambda r, i: r.choice([0, 0, 0, 5, 10, 15]))]),
    "hr": ("Employees", "employee_roster", [
        ("Employee_ID", lambda r, i: f"E{10000 + i}"), ("Name", lambda r, i: _name(r)),
        ("Department", lambda r, i: r.choice(["Finance", "Engineering", "Sales", "HR", "Legal", "Operations"])),
        ("Title", lambda r, i: r.choice(["Analyst", "Engineer", "Manager", "Director", "Specialist", "Associate"])),
        ("Hire_Date", lambda r, i: _date(r, dt.date(2010, 1, 1), 5000)), ("Location", lambda r, i: r.choice(SITES)),
        ("Salary", lambda r, i: r.randrange(42000, 210000, 500)),
        ("Status", lambda r, i: _w(r, ["Active", "On Leave", "Terminated"], [88, 4, 8]))]),
    "changes": ("Changes", "change_requests", [
        ("Change_ID", lambda r, i: f"CHG{3000000 + i}"), ("Requested", lambda r, i: _date(r)),
        ("Type", lambda r, i: _w(r, ["Standard", "Normal", "Emergency"], [55, 38, 7])),
        ("Risk", lambda r, i: _w(r, ["Low", "Moderate", "High"], [60, 30, 10])),
        ("Service", lambda r, i: r.choice(["Email", "ERP", "VPN", "HR Portal", "Payments", "CRM"])),
        ("CAB_Approved", lambda r, i: _w(r, ["Yes", "No"], [90, 10])),
        ("Outcome", lambda r, i: _w(r, ["Successful", "Failed", "Rolled back"], [88, 5, 7]))]),
    "contracts": ("Contracts", "vendor_contracts", [
        ("Contract_ID", lambda r, i: f"CT-{7000 + i}"),
        ("Vendor", lambda r, i: r.choice(["Northwind", "Contoso", "Fabrikam", "Tailspin", "Litware", "Proseware"])),
        ("Category", lambda r, i: r.choice(["Software", "Hardware", "Consulting", "Facilities", "Telecom"])),
        ("Start", lambda r, i: _date(r, dt.date(2021, 1, 1), 1200)),
        ("Annual_Value", lambda r, i: round(r.uniform(2000, 900000), 2)),
        ("Renewal", lambda r, i: r.choice(["Auto", "Manual"])), ("Owner", lambda r, i: _name(r))]),
    "metrics": ("Daily Metrics Log", "daily_metrics", [
        ("Date", lambda r, i: dt.date(2022, 1, 1) + dt.timedelta(days=i // 6)),
        ("Service", lambda r, i: ["Email", "ERP", "VPN", "HR Portal", "Payments", "CRM"][i % 6]),
        ("Availability_Pct", lambda r, i: round(min(100, r.gauss(99.6, 0.5)), 2)),
        ("Incidents", lambda r, i: r.choice([0, 0, 0, 1, 1, 2, 3])),
        ("MTTR_Min", lambda r, i: r.randint(5, 240)), ("Breaches", lambda r, i: _w(r, [0, 1, 2], [85, 12, 3]))]),
    "claims": ("Claims", "expense_claims", [
        ("Claim_ID", lambda r, i: f"EXP-{90000 + i}"), ("Employee", lambda r, i: _name(r)),
        ("Date", lambda r, i: _date(r)),
        ("Category", lambda r, i: r.choice(["Travel", "Meals", "Lodging", "Software", "Training"])),
        ("Amount", lambda r, i: round(r.lognormvariate(4.5, 0.9), 2)),
        ("Currency", lambda r, i: _w(r, ["USD", "EUR", "GBP", "INR"], [50, 20, 15, 15])),
        ("Approved", lambda r, i: _w(r, ["Yes", "No", "Pending"], [75, 10, 15]))]),
    "cmdb": ("CI List", "cmdb_export", [
        ("CI_ID", lambda r, i: f"CI{400000 + i}"),
        ("CI_Class", lambda r, i: r.choice(["Server", "Database", "Application", "Network Gear", "Storage"])),
        ("Environment", lambda r, i: _w(r, ["Prod", "Test", "Dev"], [50, 25, 25])),
        ("OS", lambda r, i: r.choice(["RHEL 8", "RHEL 9", "Windows 2019", "Windows 2022", "Ubuntu 22.04", "n/a"])),
        ("Owner_Group", lambda r, i: r.choice(GROUPS)),
        ("Criticality", lambda r, i: _w(r, ["1 - Most", "2 - Some", "3 - Less", "4 - Not"], [10, 30, 40, 20])),
        ("Last_Discovered", lambda r, i: _date(r, dt.date(2024, 1, 1), 400))]),
    "risks": ("Risk Register", "risk_register", [
        ("Risk_ID", lambda r, i: f"R-{100 + i}"),
        ("Title", lambda r, i: r.choice(["Vendor lock-in", "Key person dependency", "Data breach", "Budget overrun",
                                        "Schedule slip", "Regulatory change", "Capacity shortfall", "Integration failure"])),
        ("Likelihood", lambda r, i: r.randint(1, 5)), ("Impact", lambda r, i: r.randint(1, 5)),
        ("Owner", lambda r, i: _name(r)), ("Status", lambda r, i: _w(r, ["Open", "Mitigating", "Closed"], [45, 35, 20]))]),
}

# (low, high, weight): many small sheets and many large ones, so size has to be read from the file
ROW_BUCKETS = [(6, 20, 25), (21, 80, 20), (81, 600, 20), (601, 5000, 20), (5001, 40000, 15)]


def plan(idx: int) -> dict:
    r = random.Random(1000 + idx)
    domain = list(DOMAINS)[idx % len(DOMAINS)]
    lo, hi, _ = _w(r, ROW_BUCKETS, [b[2] for b in ROW_BUCKETS])
    rows = int(round(lo * (hi / lo) ** r.random()))
    is_csv = r.random() < 0.2
    extras = [] if is_csv else [s for s, p in [("Summary", 0.55), ("Lookup", 0.3), ("Notes", 0.4), ("Archive", 0.2)]
                                if r.random() < p]
    return {"idx": idx, "domain": domain, "rows": rows, "csv": is_csv, "extras": extras,
            "chart": (not is_csv) and "Summary" in extras and r.random() < 0.6,
            "highlight": (not is_csv) and r.random() < 0.3,
            "formula": (not is_csv) and r.random() < 0.35,
            "name": f"{DOMAINS[domain][1]}_{r.choice(['2023', '2024', 'q3', 'emea', 'apac', 'export', 'final', 'v2'])}_s{idx:03d}"
                    + (".csv" if is_csv else ".xlsx")}


def build(p: dict) -> dict:
    """Write the file; return what GPT-5.4 is shown about it."""
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import PatternFill

    r = random.Random(p["idx"])
    sheet, _, cols = DOMAINS[p["domain"]]
    header = [c for c, _ in cols]
    data = [[g(r, i) for _, g in cols] for i in range(p["rows"])]
    path = FILES / p["name"]
    info = {"file": p["name"], "sheets": [], "notes": []}
    cat_col = next((j for j, (c, _) in enumerate(cols) if c in ("Priority", "Category", "Region", "Department", "Type",
                                                                   "CI_Class", "Asset_Type", "Status", "Service")), 1)
    if p["csv"]:
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(data)
        info["sheets"].append({"name": None, "rows": p["rows"], "columns": header, "sample": data[:4]})
        return info

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    num = [j for j, v in enumerate(data[0]) if isinstance(v, (int, float))] if data else []
    formula = p["formula"] and len(num) >= 2
    ws.append(header + (["Score" if p["domain"] == "risks" else "Line_Total"] if formula else []))
    for k, row in enumerate(data, 2):
        extra = []
        if formula:
            a, b = (chr(65 + num[0]), chr(65 + num[1]))
            extra = [f"={a}{k}*{b}{k}"]
        ws.append(row + extra)
    info["sheets"].append({"name": sheet, "rows": p["rows"], "columns": header, "sample": data[:4]})
    if formula:
        info["notes"].append(f"the last column of '{sheet}' is a formula ({header[num[0]]} x {header[num[1]]})")
    if p["highlight"]:
        flag = next((j for j, (c, _) in enumerate(cols) if c in ("SLA_Met", "Risk_Level", "Outcome", "Approved", "Status", "Risk", "Breaches")), None)
        bad = {"SLA_Met": "No", "Risk_Level": "Critical", "Outcome": "Failed", "Approved": "No", "Status": "Terminated",
               "Risk": "High", "Breaches": 2}
        if flag is not None:
            fill = PatternFill("solid", fgColor="FFC7CE")
            target = bad.get(header[flag])
            n = 0
            for k, row in enumerate(data, 2):
                if row[flag] == target:
                    n += 1
                    for c in range(1, len(header) + 1):
                        ws.cell(k, c).fill = fill
            info["notes"].append(f"rows of '{sheet}' where {header[flag]} = {target} are filled light red")
    counts = Counter(row[cat_col] for row in data)
    if "Summary" in p["extras"]:
        s = wb.create_sheet("Summary")
        s.append([header[cat_col], "Count"])
        for k, v in sorted(counts.items()):
            s.append([k, v])
        s.append(["Total", p["rows"]])
        info["sheets"].append({"name": "Summary", "rows": len(counts) + 2, "columns": [header[cat_col], "Count"],
                               "sample": [[k, v] for k, v in sorted(counts.items())][:4]})
        if p["chart"]:
            ch = BarChart()
            title = f"{sheet} by {header[cat_col]}"
            ch.title = title
            ch.add_data(Reference(s, min_col=2, min_row=1, max_row=len(counts) + 1), titles_from_data=True)
            ch.set_categories(Reference(s, min_col=1, min_row=2, max_row=len(counts) + 1))
            s.add_chart(ch, "D2")
            info["notes"].append(f"'Summary' has an embedded bar chart titled '{title}'")
    if "Lookup" in p["extras"]:
        s = wb.create_sheet("Lookup")
        s.append([header[cat_col], "Owner", "Target_Days"])
        for k in sorted(counts):
            s.append([k, _name(r), r.choice([1, 2, 3, 5, 10])])
        info["sheets"].append({"name": "Lookup", "rows": len(counts) + 1, "columns": [header[cat_col], "Owner", "Target_Days"], "sample": []})
    if "Notes" in p["extras"]:
        s = wb.create_sheet("Notes")
        lines = [f"Purpose: tracks {sheet.lower()} for the {r.choice(SITES)} team.",
                 f"Owner: {_name(r)}", f"Last updated: {_date(r, dt.date(2024, 6, 1), 300)}",
                 "Do not edit the ID column.", f"Source system: {r.choice(['ServiceNow', 'SAP', 'Workday', 'Jira', 'manual entry'])}"]
        for line in lines:
            s.append([line])
        info["sheets"].append({"name": "Notes", "rows": len(lines), "columns": [], "sample": [[l] for l in lines]})
    if "Archive" in p["extras"]:
        s = wb.create_sheet("Archive")
        s.append(header)
        n_arch = max(5, int(p["rows"] * r.uniform(0.3, 1.5)))
        for i in range(n_arch):
            s.append([g(r, p["rows"] + i) for _, g in cols])
        info["sheets"].append({"name": "Archive", "rows": n_arch, "columns": header, "sample": []})
    wb.save(path)
    return info


SYSTEM = """You write questions that a user of a document question-answering assistant could ask about one
attached spreadsheet. They will train a router that decides whether a question needs code run on the file
(a "sandbox") or can be answered by a model that is given the raw file and reads it.

You get the file's sheets, their row counts, columns, a few sample rows and notes. Write exactly 4
questions, in plain, natural user wording, varied in length and style:
1. "size_dependent": a count, sum, average, top-N, or distinct-values question over the main table. Ask it
   the way a user would, whatever the number of rows: the same question is easy to read off a 12-row
   sheet and needs code on a 30,000-row one.
2. "needs_code": something that needs code whatever the size: produce a file (a chart image, a filtered
   CSV, a pivot table, a cleaned copy), change the workbook (sort, add a column, highlight rows, split
   sheets), or exact facts about the workbook's structure (formulas, fill colours, embedded charts,
   hidden content, number formats).
3. and 4. "reading": questions answered by reading the file: what a sheet is for, which columns it has,
   what the Notes say, one row looked up by its ID, a value stated in a small summary table, what the
   workbook tracks.

Use the real sheet names, column names and values you are given. Never mention code, Python, scripts,
formulas-in-code, a sandbox or tools; just ask for the result.

Reply with JSON only:
{"questions": [{"question": "...", "kind": "size_dependent" | "needs_code" | "reading", "why": "one sentence"}]}"""

_lock = threading.Lock()


def user_prompt(info: dict, size_mb: float) -> str:
    parts = [f"FILE: {info['file']} ({size_mb:.2f} MB)"]
    for s in info["sheets"]:
        parts.append((f"SHEET '{s['name']}'" if s["name"] else "CSV FILE (one table, no sheets)")
                     + f": {s['rows']} data rows; columns {s['columns']}"
                     + (f"\n  first rows: {json.dumps(s['sample'], default=str)}" if s["sample"] else ""))
    if info["notes"]:
        parts.append("NOTES:\n" + "\n".join(f"- {n}" for n in info["notes"]))
    return "\n\n".join(parts)


def one(p: dict) -> dict:
    path = FILES / p["name"]
    info = build(p)
    rec = {**p, "file_path": str(path.relative_to(DOC_QNA)), "size_mb": round(path.stat().st_size / 1e6, 3),
           "info_notes": info["notes"], "model": OPENAI_MODEL, "ts": time.time()}
    try:
        obj = parse_json(call_openai(SYSTEM, user_prompt(info, rec["size_mb"])))
    except ContentFiltered as e:
        return {**rec, "error": f"content_filtered: {e}"}
    qs, dropped, seen = [], [], set()
    for q in obj.get("questions", []):
        text = str(q.get("question", "")).strip()
        if not text or text.lower() in seen or BANNED.search(text) or q.get("kind") not in ("size_dependent", "needs_code", "reading"):
            dropped.append(q)
            continue
        seen.add(text.lower())
        qs.append({"question": text, "kind": q["kind"], "why": str(q.get("why", ""))})
    return {**rec, "questions": qs, "dropped": dropped}


def write_cases() -> None:
    raw = sorted((json.loads(l) for l in RAW.read_text(encoding="utf-8").splitlines() if l.strip()), key=lambda r: r["idx"])
    cases = []
    for r in raw:
        for j, q in enumerate(r.get("questions", []), 1):
            cases.append({
                "id": f"SynthSheets__w{r['idx']:03d}_q{j}", "category": "excel",
                "file_name": r["name"], "file_path": r["file_path"], "file_exists": True,
                "query_type": q["kind"], "test_query": q["question"], "gold_standard": "",
                "source": {"dataset": "SynthSheets", "generator": r["model"], "need": q["kind"], "why": q["why"],
                           "domain": r["domain"], "rows": r["rows"], "csv": r["csv"], "extras": r["extras"],
                           "chart": r["chart"], "highlight": r["highlight"], "formula": r["formula"],
                           "size_mb": r["size_mb"]},
            })
    CASES_OUT.write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"-> {CASES_OUT}  ({len(cases)} questions from {len(raw)} files)")
    print("  kinds:", dict(Counter(c["query_type"] for c in cases)))
    print("  rows buckets:", dict(Counter(min((b for b in (20, 80, 600, 5000, 40000) if r["rows"] <= b)) for r in raw)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=160)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--cases-only", action="store_true")
    a = ap.parse_args()
    FILES.mkdir(parents=True, exist_ok=True)
    if a.cases_only:
        return write_cases()
    done = {json.loads(l)["idx"] for l in RAW.read_text(encoding="utf-8").splitlines() if l.strip()} if RAW.exists() else set()
    todo = [plan(i) for i in range(a.files) if i not in done]
    print(f"{a.files} files, {len(done)} done, {len(todo)} to do, model {OPENAI_MODEL}")
    n_ok = n_fail = n_q = 0
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(one, p): p["name"] for p in todo}
        for fut in as_completed(futs):
            try:
                rec = fut.result()
            except Exception as e:  # noqa: BLE001
                n_fail += 1
                print(f"  failed {futs[fut]}: {type(e).__name__}: {str(e)[:200]}", flush=True)
                continue
            with _lock, RAW.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            n_ok += 1
            n_q += len(rec.get("questions", []))
            if (n_ok + n_fail) % 20 == 0 or n_ok + n_fail == len(todo):
                print(f"  {n_ok + n_fail}/{len(todo)} files, {n_q} questions, {n_fail} failed", flush=True)
    write_cases()


if __name__ == "__main__":
    main()
