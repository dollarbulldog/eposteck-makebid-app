"""MakeBid pricing rules. All costs in THB."""
from collections.abc import Mapping
import csv
import io
import json
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ITEMS = json.loads((ROOT / "items.json").read_text()) + [["derived", "Bar chair", "kg"]]
import streamlit as st
RATES = json.loads(st.secrets["private"]["freight_json"])
WEIGHTS = [1,.063,.308,.308,.235,.235,50,5.38,4.12,3.36,2.12,.034,.034,.02,.02,.25,.2,.15,.1,1.72,.9,.0525,1]


def number(value):
    n = float(str(value).strip())
    if not math.isfinite(n) or not 0 <= n <= 1e10:
        raise ValueError(f"Invalid quantity or rate {value}")
    return n


def units(data):
    lines = data.decode("utf-8-sig").strip().splitlines()
    if len(lines) != 25:
        raise ValueError("unit.txt needs 23 material rates, freight and labor (25 lines).")
    return list(map(number, lines))


def rows(data):
    return [r for r in csv.reader(io.StringIO(data.decode("utf-8-sig"))) if any(r)]


def normalize(s):
    return re.sub(r"\s+", "", s.lower())


def read_bom(data):
    table = rows(data)
    if len(table) < 3 or [s.strip().upper() for s in table[1][:4]] != ["ITEM","LIST","QTY","UNIT"]:
        raise ValueError("Expected a title followed by ITEM,LIST,QTY,UNIT.")
    lookup = {code: (i,name,u) for i,(code,name,u) in enumerate(ITEMS[:-1])}
    q = [None]*22
    for r in table[2:]:
        if r[0].strip().upper() == "EOF":
            continue
        if len(r) < 4:
            raise ValueError("Incomplete BOM row.")
        code, name, qty, unit = map(str.strip, r[:4])
        if code in ("9","9.0","10.0") and "hdpe" in name.lower():
            code = "10"
        if code not in lookup:
            raise ValueError(f"Unknown item {code} {name}")
        i, expected, u = lookup[code]
        if normalize(name) != normalize(expected) or unit.lower() != u or q[i] is not None:
            raise ValueError(f"Check duplicate, description or unit for {code} · expected {expected} ({u})")
        q[i] = number(qty)
    if None in q:
        raise ValueError(f"Missing {ITEMS[q.index(None)][1]}")
    return q


def area_rows(data):
    """Read story IDs above areas, or explicit story/area pairs in a text file."""
    table = []
    for line in data.decode("utf-8-sig").splitlines():
        if not line.strip():
            continue
        row = re.split(r"[,;\t]",line) if re.search(r"[,;\t]",line) else line.split()
        if any(not x.strip() for x in row):
            raise ValueError("Blank area or story number. Enter 0 for an unused story.")
        table.append([x.strip() for x in row])
    if table and table[0][0].lower() in {"story","storey","zone"}:
        table = table[1:]
        if not table or any(len(r)!=2 for r in table):
            raise ValueError("Expected one story number and one area on each line.")
        return list(zip(*table))
    if len(table)!=2 and table and all(len(r)==2 for r in table):
        return list(zip(*table))
    return table


def project(files):
    names = set(files) & {"area.csv","area.txt"}
    if not names:
        raise ValueError("Area required. Upload area.txt or area.csv together with the story BOM files.")
    if len(names)>1:
        raise ValueError("Choose only one area file, either area.txt or area.csv.")
    area_name = names.pop()
    table = area_rows(files[area_name]) if area_name=="area.txt" else rows(files[area_name])
    if len(table) != 2 or len(table[0]) != len(table[1]):
        raise ValueError(f"{area_name} needs matching rows of story numbers and areas.")
    areas = {}
    for label, value in zip(*table):
        story = int(label)
        if story in areas:
            raise ValueError(f"Duplicate story {story}")
        areas[story] = number(value)
    result = {}
    for filename, data in files.items():
        if filename == area_name:
            continue
        match = re.fullmatch(r"(\d+)-bom\.(?:csv|txt)",filename)
        if not match:
            raise ValueError(f"Expected N-bom.csv, received {filename}")
        story = int(match[1])
        if story not in areas or story in result:
            raise ValueError(f"Duplicate story or missing area column for {filename}")
        try:
            q = read_bom(data)
        except ValueError as e:
            raise ValueError(f"{filename} · {e}") from e
        if not areas[story] and not any(q):
            continue
        if not areas[story] or not round(q[0]) or not round(q[1]):
            raise ValueError(f"{filename} needs positive area, strand and wedges.")
        result[story] = (areas[story],q)
    missing = [str(s) for s,a in areas.items() if a and s not in result]
    if missing:
        raise ValueError("Missing BOM for stories " + ", ".join(missing))
    if not result:
        raise ValueError("No billable stories.")
    return dict(sorted(result.items()))


def prepare(raw, hardware=False):
    q = list(map(round,raw))
    for i in (2,4):
        q[i] = math.ceil((q[i]+q[i+1])/6)*6
        q[i+1] = 0
    if hardware:
        q[6] = 0
    return q + [q[0]*.05]


def trucks(kg):
    large, rem = divmod(kg,11500)
    return int(0 < rem <= 6000), large + int(rem > 6000)


def deliveries(stories, max_zones, small, large):
    """Cheapest consecutive batches, retaining MakeBid's strand-based truck rules."""
    keys = sorted(stories)
    best = [(0, [])]
    for end in range(1, len(keys)+1):
        choices = []
        weight = 0
        for start in range(end-1, max(0, end-max_zones)-1, -1):
            weight += stories[keys[start]][1][0]
            n6,n10 = trucks(weight)
            subtotal = n6*small+n10*large
            cost, batches = best[start]
            batch = {"Zones":", ".join(map(str,keys[start:end])), "Strand kg":weight,
                     "6-wheel trips":n6,"10-wheel trips":n10,"Base THB":subtotal}
            choices.append((cost+subtotal, batches+[batch]))
        best.append(min(choices,key=lambda item:(item[0],len(item[1]))))
    return best[-1][1]

def plan_building_freight(groups, limits, small, large, factor=1.0):
    """Plan dispatches separately per building; allocate each dispatch to its own floors."""
    if set(groups) != set(limits) or not groups:
        raise ValueError("Specify one shipment option for every building")
    factor = number(factor)
    if factor <= 0:
        raise ValueError("Positive freight multiplier required")
    small,large = number(small),number(large)
    plan, allocations, summary = [], {}, []
    for building, group in groups.items():
        limit = limits[building]
        if not group or type(limit) is not int or not 1<=limit<=len(group):
            raise ValueError("Invalid building shipment grouping")
        separate = deliveries(group,1,small,large)
        batches = deliveries(group,limit,small,large)
        baseline = sum(b["Base THB"] for b in separate)*factor
        for batch in batches:
            ids = [int(s) for s in batch["Zones"].split(", ")]
            total = batch["Base THB"]*factor
            per_floor = total/len(ids)
            for i,s in enumerate(ids):
                if s not in group or s in allocations:
                    raise ValueError("Shipment crosses buildings or duplicates a floor")
                allocations[s] = per_floor if i<len(ids)-1 else total-per_floor*(len(ids)-1)
            plan.append({"Building":building,**batch})
        adjusted = sum(allocations[s] for s in group)
        summary.append({"Building":building,"Floors":len(group),"Max floors/dispatch":limit,
                        "Dispatches":len(batches),"Separate freight THB":baseline,
                        "Freight THB":adjusted,"Savings THB":baseline-adjusted})
    return plan,allocations,summary


TIERS = ["Hardest · 5", "Competitive · 6", "Standard · 7", "Favorable / small · 8–10",
         "Tiny · over 10 + ฿50k minimum", "Monthly volume", "Custom"]


def tier_target(tier, kg, value=9.):
    if tier == TIERS[4]:
        return max(10.01, value, 50000/kg)
    if tier == TIERS[5]:
        return 8+2*max(0,1-value/200)
    return dict(zip(TIERS[:3], (5.,6.,7.))).get(tier,value)


def solve_legacy(cost, area, kg, target):
    # Retained only for regression checks: original VBA fixed-step iteration.
    price = round(kg/area*10)*5
    step = min(.9, kg/area)
    trace = []
    for _ in range(10000):
        actual = (price*area-cost)/kg
        trace.append((price,actual))
        if abs(actual-target) < 1e-7:
            break
        price -= step*(actual-target)
    exact = (cost+target*kg)/area
    if abs(price-exact) > .0001:
        trace.append((exact,target))
    return exact, trace


def solve(cost, area, kg, target):
    """Exact analytical price for fixed costs and desired profit per kg.

    Retains the (price, trace) interface for existing callers. The single
    point represents the analytical result, not an iterative history.
    Cost can be negative after deducting separately priced helix revenue.
    """
    exact = (cost + target * kg) / area
    return exact, [(exact, target)]


LABOR_BANDS = ("0–999 kg","1,000–2,499 kg","2,500–3,499 kg","3,500–4,999 kg","5,000+ kg")

def labor_schedule(stories, band_rates, grout_rate=0.0):
    """Cost each floor independently. First band is lump sum, others THB/kg.
    A missing band uses the closest available rate, with ties going left.
    Preserve the donor band's original unit, so lump sums aren't treated as rates.
    """
    if len(band_rates)!=5:
        raise ValueError("Provide five labor weight bands")
    rates=[None if x is None else number(x) for x in band_rates]
    available=[i for i,x in enumerate(rates) if x is not None]
    if not available:
        raise ValueError("Enter at least one labor rate")
    grout_rate=number(grout_rate)
    costs,rows={},[]
    for s,(area,q) in stories.items():
        kg=number(q[0])
        if kg<=0: raise ValueError("Positive strand weight required")
        band=0 if kg<1000 else 1 if kg<2500 else 2 if kg<3500 else 3 if kg<5000 else 4
        donor=band if rates[band] is not None else min(available,key=lambda i:(abs(i-band),i))
        rate=rates[donor]
        subtotal=rate if donor==0 else rate*kg
        grout=grout_rate*kg
        costs[s]=subtotal+grout
        rows.append({"Story":s,"Strand kg":kg,"Weight band":LABOR_BANDS[band],
                     "Source band":LABOR_BANDS[donor],"Basis":"Lump sum THB/zone" if donor==0 else "THB/kg",
                     "Rate":rate,"Placement/stressing THB":subtotal,"Additional grout THB":grout,
                     "Labor THB":costs[s],"Effective THB/kg":costs[s]/kg,"Fallback":donor!=band})
    return costs,rows


def estimate(stories, rates, freight, labor, target, margin=.25, manual=None, nearest=False):
    area = sum(a for a,q in stories.values())
    kg = sum(q[0] for a,q in stories.values())
    details = []
    for s,(a,q) in stories.items():
        mat = sum(x*y for x,y in zip(q,rates,strict=True))
        lab = number(labor[s] if isinstance(labor,Mapping) else q[0]*labor)
        floor_freight = number(freight[s] if isinstance(freight,Mapping) else freight)
        cost = mat+lab+floor_freight
        details.append({"Story":s,"Area m²":a,"Strand kg":q[0],"Materials":mat,
                        "Helix cost":q[19]*rates[19]+q[20]*rates[20],
                        "Labor":lab,"Freight":floor_freight,"Cost":cost,"Cost/m²":cost/a,
                        "Suggested/m²":cost/a/(1-margin)})
    total = sum(r["Cost"] for r in details)
    exact, trace = solve(total,area,kg,target)
    price = manual if manual is not None else 5*(round if nearest else math.ceil)(round(exact/5,10))
    for row in details:
        sale = row["Area m²"]*price
        row.update({"Quote/m²":price,"Revenue":sale,"Profit":sale-row["Cost"]})
    return details, exact, trace
