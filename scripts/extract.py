import re, json
import pandas as pd
from scripts.tablestools import read_tables, to_number, detect_unit, clean_label, UNIT_TO_CRORE
from scripts.autodetect import find_statements

# ---------- CONFIG: edit this part ----------
COMPANIES = {
    # basis = "standalone" or "consolidated". Tables, fiscal years and units are detected automatically.
    # Optional manual override if detection ever picks the wrong table:
    #   "tables": {"profit_loss": [128], "balance_sheet": [113], "cash_flow": [218, 219]},
    #   "fy": ("FY2025", "FY2024"),  "unit": "thousand",
    "SBI":   {"md": "parsed_reports/SBI_AR_25.md",   "source_file": "SBI_AR_25.pdf",   "basis": "standalone"},
    "ICICI": {"md": "parsed_reports/ICICI_AR_25.md", "source_file": "ICICI_AR_25.pdf", "basis": "standalone"},
    "HDFC":  {"md": "parsed_reports/HDFC_AR_25.md",  "source_file": "HDFC_AR_25.pdf",  "basis": "standalone"},
}


FIELDS = {  # field: (statement, [label variants, lowercase])

    # Profit & Loss Statement
    "interest_earned": (
        "profit_loss",
        ["interest earned", "interest income"]
    ),
    "interest_expended": (
        "profit_loss",
        ["interest expended", "interest expense"]
    ),
    "net_interest_income": (
        "profit_loss",
        ["net interest income"]
    ),
    "other_income": (
        "profit_loss",
        ["other income", "non-interest income"]
    ),
    "operating_expenses": (
        "profit_loss",
        ["operating expenses"]
    ),
    "operating_profit": (
        "profit_loss",
        ["operating profit"]
    ),
    "profit_before_tax": (
        "profit_loss",
        ["profit before tax", "profit before taxation"]
    ),
    "provisions": (
        "profit_loss",
        [
            "provisions and contingencies",
            "provisions (other than tax) and contingencies",
            "provisions and contingencies (refer note 18.42)"
        ]
    ),
    "net_profit": (
        "profit_loss",
        [
            "net profit",
            "profit after tax",
            "profit for the year",
            "net profit/(loss) for the year",
            "net profit for the year"
        ]
    ),

    # Balance Sheet
    "deposits": (
        "balance_sheet",
        ["deposits"]
    ),
    "borrowings": (
        "balance_sheet",
        ["borrowings"]
    ),
    "investments": (
        "balance_sheet",
        ["investments"]
    ),
    "advances": (
        "balance_sheet",
        ["advances"]
    ),

    # Cash Flow Statement
    "cash_from_operations": (
        "cash_flow",
        [
            "net cash generated from used in operating activities",
            "net cash generated from operating activities",
            "net cash flow from/(used in) operating activities",
            "net cash flows from operating activities",
            "net cash flow from/(used in) operating activities (i)+(ii)+(iii)"
        ]
    ),
    "cash_from_investing": (
        "cash_flow",
        [
            "net cash generated from used in investing activities",
            "net cash generated from investing activities",
            "net cash flow from/(used in) investing activities",
            "net cash flow (used in) / from investing activities"
        ]
    ),
    "cash_from_financing": (
        "cash_flow",
        [
            "net cash generated from used in financing activities",
            "net cash generated from financing activities",
            "net cash flow from/(used in) financing activities",
            "net cash flow used in financing activities"
        ]
    )

}

# --------------------------------------------




def get_row_values(table, variants):

    def normalise(text):
        text = clean_label(text)
        text = re.sub(r"\([^)]*(?:note|refer)[^)]*\)", " ", text)   # drop "(refer note 18.42)"
        text = re.sub(r"[^a-z0-9 ]", " ", text)
        text = re.sub(r"\s+", " ", text).strip()

        # Remove cash-flow section markers A, B or C
        text = re.sub(r"\s+[abc]$", "", text)

        return text

    accepted_labels = {normalise(v) for v in variants}

    for row in table["rows"]:

        idx = next(
            (i for i, c in enumerate(row)
             if len(re.findall(r"[A-Za-z]", clean_label(c))) >= 3),
            None
        )

        if idx is None:
            continue

        label = clean_label(row[idx])

        if normalise(label) not in accepted_labels:
            continue

        nums = [
            n for n in (to_number(c) for c in row[idx + 1:])
            if n is not None
        ]

        if len(nums) >= 2:
            return label, nums[-2], nums[-1]

    return None


records = []
for company, cfg in COMPANIES.items():
    tables = read_tables(open(cfg["md"], encoding="utf-8").read())
    basis = cfg.get("basis", "standalone")
    found = find_statements(tables, basis=basis)

    print(f"\n{company} ({basis}): detected statements")
    for name, info in found.items():
        print(f"  {name:14s} tables={info['indices']} score={info['score']} "
              f"fy={info['fy']} unit={info['unit']}")
        for w in info["warnings"]:
            print("     WARNING:", w)

    for field, (statement, variants) in FIELDS.items():
        info = found.get(statement, {})
        manual = cfg.get("tables", {}).get(statement)          # optional manual override
        indices = manual or info.get("indices", [])
        if not indices:
            print(f"NOT FOUND (statement not detected): {company} / {field}")
            continue

        for idx in indices:
            t = tables[idx]
            hit = get_row_values(t, variants)
            if not hit:
                continue
            label, cur, prev = hit
            unit = (cfg.get("unit") or detect_unit(" ".join(t["rows"][0]))
                    or detect_unit(t["context"]) or info.get("unit"))
            factor = UNIT_TO_CRORE.get(unit)
            fys = info.get("fy") or cfg.get("fy")
            if not fys:
                print(f"SKIPPED (fiscal year unknown): {company} / {field}")
                break
            for fy, v in zip(fys, (cur, prev)):
                records.append({
                    "company": company, "fiscal_year": fy, "basis": basis,
                    "field": field, "value": v, "unit": unit,
                    "value_crore": round(v * factor, 2) if factor else None,
                    "matched_label": label, "table_index": idx,
                    "source_file": cfg["source_file"], "method": "table_lookup",
                    "auto_detected": not manual,
                    "statement_score": info.get("score"),
                    "needs_review": bool(unit is None or info.get("ambiguous") or (manual is None and info.get("warnings"))),
                })
            break
        else:
            print(f"NOT FOUND: {company} / {field}")

if not records:
    raise SystemExit("No records extracted. Check the table indices in COMPANIES.")

df = pd.DataFrame(records)

# ---------- sanity checks ----------
def val(company, fy, field):
    r = df[(df.company == company) & (df.fiscal_year == fy) & (df.field == field)]
    if r.empty or pd.isna(r.iloc[0].value_crore):
        return None
    return float(r.iloc[0].value_crore)

def check(name, a, b, tol=0.005):
    if a is None or b is None:
        return f"SKIP  {name} (missing value)"
    ok = abs(a - b) <= tol * max(abs(a), abs(b), 1)
    return f"{'OK  ' if ok else 'FAIL'}  {name}: {a:,.1f} vs {b:,.1f}"

print("\nSanity checks")
for company, cfg in COMPANIES.items():
    for fy in sorted(df[df.company == company].fiscal_year.unique(), reverse=True):
        g = lambda f: val(company, fy, f)
        ie, ix, nii = g("interest_earned"), g("interest_expended"), g("net_interest_income")
        oi, ox, op = g("other_income"), g("operating_expenses"), g("operating_profit")
        pv, pbt = g("provisions"), g("profit_before_tax")
        print(company, fy)
        print("  ", check("NII = interest earned - expended", nii, None if None in (ie, ix) else ie - ix))
        print("  ", check("Op profit = NII + other income - opex", op, None if None in (nii, oi, ox) else nii + oi - ox))
        print("  ", check("PBT = op profit - provisions", pbt, None if None in (op, pv) else op - pv))

# ---------- save ----------
df.to_csv("extracted_data/extracted.csv", index=False)
json.dump(records, open("extracted_data/extracted.json", "w", encoding="utf-8"), indent=2, ensure_ascii=False)
print(f"\nSaved {len(records)} records to extracted_data/extracted.csv and extracted_data/extracted.json")