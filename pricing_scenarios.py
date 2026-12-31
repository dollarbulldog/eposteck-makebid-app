"""Deterministic comparison and negotiation using the authoritative MakeBid cost rows."""
from collections import defaultdict
import math

def _num(x):
    y=float(x)
    if not math.isfinite(y) or y<0: raise ValueError("Invalid nonnegative amount")
    return y

def _groups(details, building_for_story):
    groups=defaultdict(lambda: [0.0,0.0,0.0,0.0])
    for row in details:
        building=building_for_story[row["Story"]]
        a,k,c=map(_num,(row["Area m²"],row["Strand kg"],row["Cost"]))
        if a<=0 or k<=0: raise ValueError("Positive area and strand weight required")
        group=groups[building]
        for i,x in enumerate((a,k,c,_num(row.get("Helix cost",0)))): group[i]+=x
    if not groups: raise ValueError("No priced buildings")
    return dict(groups)

def _round_quote(price):
    return 5*math.ceil(round(price/5,10))

def _row(building,a,k,c,price,helix=0.0):
    revenue=a*price
    gain=revenue-c
    return {"Building":building,"Area m²":a,"Strand kg":k,"Strand kg/m²":k/a,
            "Cost THB":c,"Quote/m²":price,"Helix cost THB":helix,
            "Base quote/m²":price-helix/a,"Helix component/m²":helix/a,
            "Base quote/kg strand":(revenue-helix)/k,"Helix component/kg strand":helix/k,"Bid THB":revenue,"Profit THB":gain,
            "Profit THB/kg":gain/k,"Margin %":100*gain/revenue if revenue else None}

def compare(details,building_for_story,targets,*,separate=False):
    groups=_groups(details,building_for_story)
    ta,tk,tc,th=(sum(g[i] for g in groups.values()) for i in range(4))
    reports=[]
    for goal in targets:
        goal=_num(goal)
        if not 5<=goal<=1000: raise ValueError("Target must be 5–1000 THB/kg")
        common=_round_quote((tc+goal*tk)/ta)
        rows=[_row(b,a,k,c,_round_quote((c+goal*k)/a) if separate else common,h)
              for b,(a,k,c,h) in groups.items()]
        sales=sum(r["Bid THB"] for r in rows)
        total=_row("Project total",ta,tk,tc,sales/ta,th)
        reports.append({"target":goal,"buildings":rows,"total":total})
    if not reports: raise ValueError("At least one target required")
    return reports

def negotiate(approved_rows, proposed_prices):
    """Do not change the approved baseline; return fresh comparison rows."""
    if set(proposed_prices)!={r["Building"] for r in approved_rows}:
        raise ValueError("Exactly one proposed rate per approved building required")
    result=[]
    for old in approved_rows:
        new=_row(old["Building"],old["Area m²"],old["Strand kg"],old["Cost THB"],
                 _num(proposed_prices[old["Building"]]),_num(old.get("Helix cost THB",0)))
        new["Change in profit THB"]=new["Profit THB"]-old["Profit THB"]
        new["Change in profit THB/kg"]=new["Profit THB/kg"]-old["Profit THB/kg"]
        result.append(new)
    return result

def reply_preview(rows):
    """Client-safe table only; owner must approve exact price before posting."""
    return [{"Building":r["Building"],"Area (m²)":r["Area m²"],
             "Approved price (THB/m²)":r["Quote/m²"],
             "Average strand weight (kg/m²)":r["Strand kg/m²"]} for r in rows]
