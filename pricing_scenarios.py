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

def helix_charge_per_m2(helix_cost,area,uplift=1):
    """Round a nonzero helix material component up to a whole THB, then add uplift."""
    cost,area,uplift=map(_num,(helix_cost,area,uplift))
    if area<=0:raise ValueError("Positive area required")
    return math.ceil(round(cost/area,10))+uplift if cost else 0.0

def _row(building,a,k,c,price,helix=0.0,helix_charge=None,uplift=1):
    revenue=a*price
    hh=helix_charge_per_m2(helix,a,uplift) if helix_charge is None else _num(helix_charge)
    gain=revenue-c
    return {"Building":building,"Area m²":a,"Strand kg":k,"Strand kg/m²":k/a,
            "Cost THB":c,"Quote/m²":price,"Helix cost THB":helix,
            "Base quote/m²":price-hh,"Helix component/m²":hh,"Helix uplift/m²":hh-helix/a,
            "Base quote/kg strand":(revenue-hh*a)/k,"Helix component/kg strand":hh*a/k,"Bid THB":revenue,"Profit THB":gain,
            "Profit THB/kg":gain/k,"Margin %":100*gain/revenue if revenue else None}

def compare(details,building_for_story,targets,*,separate=False,helix_uplift=1,gd_prices=None):
    groups=_groups(details,building_for_story)
    ta,tk,tc,th=(sum(g[i] for g in groups.values()) for i in range(4))
    reports=[]
    for goal in targets:
        goal=_num(goal)
        if not 5<=goal<=1000: raise ValueError("Target must be 5–1000 THB/kg")
        common=_round_quote((tc+goal*tk)/ta)
        rows=[_row(b,a,k,c,_num(gd_prices[goal][b]) if gd_prices is not None else (_round_quote((c+goal*k)/a) if separate else common),h,uplift=helix_uplift)
              for b,(a,k,c,h) in groups.items()]
        sales=sum(r["Bid THB"] for r in rows)
        total_helix=sum(r["Helix component/m²"]*r["Area m²"] for r in rows)/ta
        total=_row("Project total",ta,tk,tc,sales/ta,th,helix_charge=total_helix)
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
                 _num(proposed_prices[old["Building"]]),_num(old.get("Helix cost THB",0)),
                 helix_charge=_num(old["Helix component/m²"]) if "Helix component/m²" in old else None)
        new["Change in profit THB"]=new["Profit THB"]-old["Profit THB"]
        new["Change in profit THB/kg"]=new["Profit THB/kg"]-old["Profit THB/kg"]
        result.append(new)
    return result

def reply_preview(rows):
    """Client-safe area-weighted unit quote: PT work + helix = total per m²."""
    if not rows:return []
    def display(label,area,kg,sales,helix_sales):
        if area<=0:raise ValueError("Positive quoted area required")
        total=round(sales/area,2)
        helix=round(helix_sales/area,2)
        pt=round(total-helix,2)
        return {"Building":label,"Area (m²)":round(area,2),
                "PT work (THB/m²)":pt,"Helix (THB/m²)":helix,
                "Total price (THB/m²)":total,"Average strand weight (kg/m²)":round(kg/area,2)}
    result=[]
    areas,weights,sales,helix_sales=0.,0.,0.,0.
    for row in rows:
        area,kg,bid=map(_num,(row["Area m²"],row["Strand kg"],row["Bid THB"]))
        hs=_num(row["Helix component/m²"])*area
        result.append(display(row["Building"],area,kg,bid,hs))
        areas+=area;weights+=kg;sales+=bid;helix_sales+=hs
    # Each building is quoted separately; project aggregates are internal only.
    return result

def floor_profit_rows(floors,prices):
    """Compute floor profit using one quoted average rate per building; never optimize by floor."""
    rows=[]
    for floor in floors:
        building=floor["Building"]
        if building not in prices:raise ValueError("No building-average price for floor")
        area,cost=_num(floor["Area m²"]),_num(floor["Cost THB"])
        rate=_num(prices[building])
        if area<=0:raise ValueError("Positive floor area required")
        rows.append({"Floor":floor["Floor"],"Profit THB":area*rate-cost})
    return rows

def gd_split_rate(details,target,solver,helix_uplift=1):
    """GD on the building's complete scope, with rounded helix charge separated.
    Round PT component up to ฿5/m²; its sum with helix meets the total target.
    """
    area=sum(_num(r["Area m²"]) for r in details)
    kg=sum(_num(r["Strand kg"]) for r in details)
    cost=sum(_num(r["Cost"]) for r in details)
    helix_cost=sum(_num(r.get("Helix cost",0)) for r in details)
    if area<=0 or kg<=0:raise ValueError("Positive building area and strand weight required")
    helix=helix_charge_per_m2(helix_cost,area,helix_uplift)
    exact,_=solver(cost-helix*area,area,kg,_num(target))
    pt=max(0.0,_round_quote(exact))
    return pt+helix

def compact_reply_rows(rows):
    """Compact client-visible line: individually quoted building, PT + helix."""
    def fmt(v):
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    return [{"Building":r["Building"],"Area (m²)":r["Area (m²)"],
             "PT + helix (THB/m²)":fmt(r["PT work (THB/m²)"])+" + "+fmt(r["Helix (THB/m²)"]),
             "Average strand (kg/m²)":r["Average strand weight (kg/m²)"]} for r in reply_preview(rows)]

def select_building_rows(variants, choices):
    if not variants:raise ValueError("No GD scenarios")
    buildings={r["Building"] for r in variants[0]["buildings"]}
    if set(choices)!=buildings:raise ValueError("Choose exactly one GD target for every building")
    result=[]
    for r in variants[0]["buildings"]:
        b=r["Building"]
        v=next((v for v in variants if v["target"]==choices[b]),None)
        if v is None:raise ValueError("Unknown GD target")
        selected=next((row for row in v["buildings"] if row["Building"]==b),None)
        if selected is None:raise ValueError("Missing building in GD scenario")
        result.append(selected)
    return result
