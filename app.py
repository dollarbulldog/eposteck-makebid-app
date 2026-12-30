import io
import zipfile
import pandas as pd
import streamlit as st
from access import require_owner

st.set_page_config(page_title="POSTECK · MakeBid", layout="wide")
require_owner()

from engine import TIERS, tier_target
from engine import deliveries
import rate_store
import diesel
import httpx
from datetime import datetime
from engine import ROOT, ITEMS, RATES, WEIGHTS, project, units, prepare, trucks, estimate, number

example = "Demo project"
previous = st.session_state.pop("priced_inputs",None)
st.caption("POSTECK    /    PRESTRESSING    /    INTERNAL ESTIMATE")
heading, action = st.columns([3,1],vertical_alignment="center")
heading.title("MakeBid")
run_slot = action.empty()
run_slot.button("Run proposal", type="primary", width="stretch", disabled=True, key="waiting")
inputs = st.container()
status = st.empty()

def pause(message):
    status.info(message)
    st.stop()

with st.sidebar:
    st.title("MakeBid")
    source = inputs.radio("Project data", [example, "Upload project"], horizontal=True)
    demo = source == example
    label = "Example · Three stories"
    name = st.text_input("Project", label if demo else "New proposal")
    bundled_rates = None
    try:
        if demo:
            from demo import demo_files
            files = demo_files(ITEMS)
        else:
            uploads = inputs.file_uploader("Select area.txt and all N-bom.csv files together",
                                           ["csv","txt"], accept_multiple_files=True,
                                           help="One area.txt or area.csv is required. You can include unit.txt in the same selection.")
            inputs.caption("Area format · story numbers on line 1, corresponding m² on line 2. Use commas or tabs. For one story per row, start with Story,Area.")
            if not uploads:
                pause("Run requires one area file and one BOM for every positive-area story.")
            files = {p.name.lower():p.getvalue() for p in uploads}
            if len(files) != len(uploads):
                raise ValueError("Duplicate filenames. Upload one project at a time.")
            bundled_rates = files.pop("unit.txt",None)
        raw = project(files)
        ratefile = None if bundled_rates is not None else st.file_uploader("Unit prices · unit.txt", "txt")
        saved = rate_store.read_default()
        using_saved = False
        if bundled_rates is not None:
            data = bundled_rates
            st.caption("Using unit.txt from the project upload.")
        elif ratefile:
            data = ratefile.getvalue()
        elif saved and (not demo or st.checkbox("Use saved unit.txt for this example",value=False)):
            data = saved
            using_saved = True
            st.caption("Using your saved unit.txt default.")
        elif demo:
            from demo import DEMO_RATES
            data = DEMO_RATES
        else:
            pause("Add your 25-line unit.txt to the upload to supply private material rates.")
        base = units(data)
    except (ValueError, OverflowError, OSError) as err:
        status.error(str(err))
        st.stop()
    if not using_saved and bundled_rates is None and not ratefile:
        st.warning("Illustrative quantities and rates. Upload your project and unit.txt for a real estimate.")
    span = (min(raw),max(raw))
    if len(raw)>1:
        span = st.select_slider("Story range",list(raw),value=span)
    scope = st.selectbox("Scope",["All work","Supply only","Hardware only"])
    stories = {s:(a,prepare(q,scope=="Hardware only")) for s,(a,q) in raw.items() if span[0]<=s<=span[1]}
    if scope != "All work":
        st.caption("Labor excluded." + (" Cement excluded." if scope=="Hardware only" else ""))
    st.subheader("Transportation")
    route = st.selectbox("Province or Bangkok district",sorted(RATES),index=sorted(RATES).index("Krabi") if demo else None,
                         format_func=lambda s:"Khon Kaen (Khonkan)" if s=="Khonkan" else s)
    mode = st.radio("Freight source",["Truck rates","Saved unit.txt rate"],horizontal=True)
    if mode == "Truck rates" and not route:
        pause("Choose a province or district in the sidebar to enable Run proposal.")
    with st.spinner("Checking today's regular diesel in Thailand…"):
        try:
            fuel, checked = diesel.check_today()
            fuel_source = diesel.FEED
        except (httpx.HTTPError, ValueError, KeyError, TypeError, OverflowError):
            checked = datetime.now(diesel.ICT)
            st.warning("Current diesel could not be verified. Pricing paused.")
            st.link_button("Check Bangchak Hi Diesel S",diesel.WIDGET)
            st.button("Retry live check")
            fuel = st.number_input("Today's verified Hi Diesel S · ฿/L",0.01,199.99,value=None,
                                   key=f"manual-{checked.date()}")
            if not fuel or not st.checkbox("I checked today's regular diesel",key=f"confirm-{checked.date()}-{fuel}"):
                pause("Verify the diesel price in the sidebar before running the proposal.")
            fuel_source = "Manual verification · "+diesel.WIDGET
    st.caption(f"Regular diesel · ฿{fuel:.2f}/L vs Excel ฿{diesel.BASE:.2f}/L")
    transport = {"Freight source":mode,"Diesel source":fuel_source,
                 "Checked ICT":checked.isoformat(timespec="seconds"),"Excel form base THB/L":diesel.BASE,"Diesel change %":(fuel/diesel.BASE-1)*100,
                 "Diesel THB/L":fuel,"Diesel ratio":fuel/diesel.BASE}
    plan = []
    if mode == "Truck rates":
        c,d = st.columns(2)
        r6 = c.number_input("Base ฿ / 6-wheel",0.,value=float(RATES[route]["6"]),key=route+"6")
        r10 = d.number_input("Base ฿ / 10-wheel",0.,value=float(RATES[route]["10"]),key=route+"10")
        method = st.selectbox("Diesel adjustment",["Proportional","Legacy Excel VBA"])
        factor = diesel.multiplier(fuel,method=="Legacy Excel VBA")
        combined = len(stories)>1 and st.checkbox("Combine zones in one delivery")
        limit = st.number_input("Maximum zones per dispatch",2,len(stories),2) if combined else 1
        separate = deliveries(stories,1,r6,r10)
        plan = deliveries(stories,limit,r6,r10) if combined else separate
        baseline = sum(x["Base THB"] for x in separate)*factor
        n6,n10 = (sum(x[k] for x in plan) for k in ["6-wheel trips","10-wheel trips"])
        t6,t10 = n6,n10
        manual_trips = st.checkbox("Override trip counts") if not combined else False
        if manual_trips:
            c,d = st.columns(2)
            t6 = c.number_input("6-wheel trips",0,value=n6,key=f"s{span}{n6}{demo}")
            t10 = d.number_input("10-wheel trips",0,value=n10,key=f"l{span}{n10}{demo}")
            plan = []
        raw_total = t6*r6+t10*r10
        freight = raw_total*factor/len(stories)
        transport.update({"6-wheel trips":t6,"10-wheel trips":t10,"6-wheel rate":r6,"10-wheel rate":r10,
                          "Adjusted 6-wheel THB":r6*factor,"Adjusted 10-wheel THB":r10*factor,
                          "Adjustment":method,"Multiplier":factor,"Base freight THB":raw_total,
                          "Adjusted freight THB":raw_total*factor,"Separate freight THB":baseline,
                          "Maximum zones":limit,"Manual trips":manual_trips,"Savings THB":baseline-raw_total*factor})
        st.caption(f"{t6} × 6-wheel · {t10} × 10-wheel. Freight split equally across {len(stories)} stories.")
    else:
        freight = st.number_input("Freight ฿ / story",0.,value=base[23])
        transport.update({"Adjustment":"Already priced · no second adjustment","Adjusted freight THB":freight*len(stories)})
        st.caption("Destination rates and fuel adjustment are bypassed.")
    st.write(f"**฿{freight:,.2f}** per story")
    st.subheader("Pricing")
    kg = sum(q[0] for a,q in stories.values())
    tier = st.selectbox("Project tier · THB/kg", TIERS,index=2)
    value = 9.
    if tier == TIERS[3]:
        value = st.number_input("Favorable target ฿/kg",8.,10.,9.,.25)
    elif tier == TIERS[4]:
        value = st.number_input("Tiny project minimum ฿/kg",10.01,value=10.01,step=.5)
        st.caption("Minimum profit ฿50,000 across selected stories.")
    elif tier == TIERS[5]:
        value = st.number_input("Monthly volume incl. project (assumed tonnes)",0.,value=100.)
    elif tier == TIERS[6]:
        value = st.number_input("Custom target ฿/kg",5.,value=7.,step=.25)
    target = tier_target(tier,kg,value)
    st.caption(f"Required profit ฿{kg*target:,.2f} · ฿{target:,.3f}/kg")
    policy = st.selectbox("Quote method",["GD · round up to ฿5","GD · nearest ฿5","Manual"])
    manual = st.number_input("Quote ฿ / m²",0.,value=350.) if policy=="Manual" else None
    margin = st.selectbox("Story reference margin (%)",[15,20,25,30,35],index=2)

heading.subheader(name)
area = sum(a for a,q in stories.values())
st.caption(f"{route or 'Saved freight'}   ·   {scope}   ·   {len(stories)} stories   ·   {area:,.2f} m²   ·   {kg:,} kg strand   ·   {kg/area:.2f} kg/m²")
header = st.container()
with st.container(border=True):
    st.subheader("Diesel & delivery check")
    st.caption(f"[Bangchak · Hi Diesel S]({diesel.WIDGET}) · Bangkok reference excluding provincial tax · "
               f"{checked:%d %b %Y · %H:%M:%S} ICT · {'Live feed' if fuel_source==diesel.FEED else 'Manually verified'}")
    st.write(f"Regular diesel **฿{fuel:.2f}/L** ÷ Excel form base **฿{diesel.BASE:.2f}/L** "
             f"= **{fuel/diesel.BASE:.6f}×** ({fuel/diesel.BASE-1:+.2%})")
    if mode=="Truck rates":
        if method=="Legacy Excel VBA":
            st.write(f"Legacy Excel VBA factor = 1.01 / 0.89 × (1.01 + ({fuel:.2f} − 34) × 0.03) = **{factor:.6f}×**")
        st.write(f"{method} freight · ฿{raw_total:,.2f} × {factor:.6f} = **฿{raw_total*factor:,.2f}** "
                 f"({factor-1:+.2%}) · **฿{freight:,.2f} per story**")
        st.caption(f"6-wheel ฿{r6:,.2f} → ฿{r6*factor:,.2f} × {t6} trips   |   "
                   f"10-wheel ฿{r10:,.2f} → ฿{r10*factor:,.2f} × {t10} trips")
        if combined:
            st.success(f"Separate deliveries ฿{baseline:,.2f} → combined ฿{raw_total*factor:,.2f} · "
                       f"Save ฿{baseline-raw_total*factor:,.2f}")
            st.caption("Each story BOM is one zone. Grouping uses consecutive selected zones and strand kg only. Confirm actual payload and site storage before dispatch.")
        if plan:
            for batch in plan:
                batch["Adjusted THB"] = batch["Base THB"]*factor
                batch["Material kg"] = sum(sum(q*w for q,w in zip(stories[int(s)][1],WEIGHTS))
                                           for s in batch["Zones"].split(", "))
                batch["Capacity kg"] = batch["6-wheel trips"]*6000+batch["10-wheel trips"]*11500
            if any(b["Material kg"]>b["Capacity kg"] for b in plan):
                st.warning("Estimated material weight exceeds the strand-based truck capacity on at least one dispatch. Reduce zones or revise truck counts before quoting.")
            with st.expander("Delivery schedule",expanded=combined):
                st.dataframe(pd.DataFrame(plan).round(2),hide_index=True,width="stretch")
    else:
        st.info(f"Saved freight ฿{freight:,.2f}/story is treated as already adjusted. No additional diesel charge.")
summary,editor,storytab,calc = st.tabs(["Proposal","Unit prices","Story costs","GD & assumptions"])
with editor:
    st.write("Edit the **THB/unit** column, commit the cell, then select **Run proposal**.")
    labor = st.number_input("Labor ฿ / kg strand",0.,value=base[24],disabled=scope!="All work")
    qty = [sum(col) for col in zip(*(q for a,q in stories.values()))]
    table = pd.DataFrame({"Material":[i[1] for i in ITEMS],"Unit":[i[2] for i in ITEMS],"Quantity":qty,"THB/unit":base[:23]})
    edited = st.data_editor(table.drop(columns="Quantity"),hide_index=True,width="stretch",disabled=["Material","Unit"],
        column_config={"THB/unit":st.column_config.NumberColumn(required=True,min_value=0.,format="%.4f")},key=str(data))
    edited["Quantity"] = qty
    rates = [number(x) for x in edited["THB/unit"]]
    unit_data = ("\n".join(map(str,rates+[freight,labor]))+"\n").encode()
    st.caption("Line 24 stores current freight per story. Uploading a file overrides your saved default for that project.")
    a,b,c = st.columns(3)
    if a.button("Overwrite saved unit.txt" if saved else "Save as default unit.txt",
                type="primary",key="save_rates",width="stretch"):
        try:
            rate_store.save_default(unit_data)
            st.success("Saved for future projects. Your original uploaded file is unchanged.")
        except (ValueError,OSError):
            st.error("Could not save the default. Download a copy instead.")
    b.download_button("Download unit.txt", unit_data,"unit.txt",width="stretch")
    backup = rate_store.read_default("unit.previous.txt")
    if backup:
        c.download_button("Previous version",backup,"unit.previous.txt",width="stretch")
    st.caption("Download to keep a permanent copy or replace the file on your computer via Save As. Cloud defaults can reset on redeploy or restart.")
current = (name,source,raw,span,scope,route,rates,labor,freight,tier,target,value,policy,manual,margin,
           checked.date(),{k:v for k,v in transport.items() if k!="Checked ICT"})
clicked = run_slot.button("Run proposal",type="primary",width="stretch",key="run_proposal")
if not clicked and current != previous:
    status.info("Review the diesel check and unit prices, then select Run proposal." if previous is None
                else "Inputs changed. Select Run proposal to refresh the quote and downloads.")
    st.stop()
st.session_state.priced_inputs = current
details, exact, trace = estimate(stories,rates,freight,labor if scope=="All work" else 0.,target,margin/100,manual,"nearest" in policy)
df = pd.DataFrame(details)
quote = details[0]["Quote/m²"]
cost, revenue, profit = (df[k].sum() for k in ["Cost","Revenue","Profit"])
materials = edited.copy()
materials["Amount THB"] = materials.Quantity*materials["THB/unit"]
materials["kg/unit"] = WEIGHTS
materials["Weight kg"] = materials.Quantity*materials["kg/unit"]
with header:
    for c,(label,metric_value) in zip(st.columns(4),[
        ("Quote / m²",f"฿{quote:,.2f}"),("Total bid",f"฿{revenue:,.2f}"),("Profit",f"฿{profit:,.2f}"),("Profit / kg",f"฿{profit/kg:.2f}")]):
        c.metric(label,metric_value,border=True)
    st.caption(f"Target ฿{target:.2f}/kg   ·   Unrounded rate ฿{exact:.4f}/m²   ·   Break-even ฿{cost/area:,.2f}/m²")
    blocked = profit < 5*kg-1e-7 or (tier==TIERS[4] and (profit<50000-1e-7 or profit/kg<=10))
    if blocked:
        st.error("Below the ฿5/kg limit or tiny project minimum. Preview only. Raise the quote or use GD round up.")
    elif profit/kg < target-1e-8:
        st.warning(f"Below target by ฿{target*kg-profit:,.2f} at the selected price.")
    if any(x and not y for x,y in zip(qty,rates)) or not freight or (scope=="All work" and not labor):
        st.warning("A used material, freight or applicable labor rate is zero. Review cost inputs.")
with summary:
    a,b = st.columns([3,2])
    parts = [df[k].sum() for k in ["Materials","Labor","Freight"]]+[cost,revenue,profit]
    breakdown = pd.DataFrame({"Component":["Materials","Labor","Freight","Total cost","Bid","Profit"],"THB":parts,
                              "THB/m²":[x/area for x in parts],"THB/kg strand":[x/kg for x in parts]})
    a.subheader("Cost breakdown")
    a.dataframe(breakdown.round(2),hide_index=True,width="stretch")
    b.subheader("Profit by story · THB")
    b.bar_chart(df.set_index("Story")["Profit"],height=235,color="#108477")
    losses = df.loc[df.Profit<0,"Story"].tolist()
    if losses:
        st.warning("Below cost at the common rate · stories " + ", ".join(map(str,losses)))
    pct = f"{profit/revenue:.2%}" if revenue else "—"
    st.write(f"Margin **{pct}**   ·   Material weight **{materials['Weight kg'].sum():,.1f} kg**   ·   Helix **฿{sum(materials['Amount THB'][19:21])/area:.2f}/m²**")
    with st.expander("Material totals and weights"):
        st.dataframe(materials.round(5),hide_index=True)
    comparisons = []
    for label, goal in zip(["Hardest","Competitive","Standard","Favorable 8","Favorable 9","Favorable 10","Tiny"],[5,6,7,8,9,10,tier_target(TIERS[4],kg,value if tier==TIERS[4] else 10.01)]):
        rate = estimate(stories,rates,freight,labor if scope=="All work" else 0.,goal)[0][0]["Quote/m²"]
        gain = rate*area-cost
        comparisons.append([label,goal,rate,rate*area,gain,gain/kg])
    scenarios = pd.DataFrame(comparisons,columns=["Tier","Target/kg","Quote/m²","Bid THB","Profit THB","Actual/kg"])
    with st.expander("Compare tiers · rounded up to ฿5/m²",expanded=True):
        st.dataframe(scenarios.round(2),hide_index=True,width="stretch")
    info = {"Project":name,"Tier":tier,"Destination":route,"Scope":scope,"Area m²":area,"Strand kg":kg,"Target THB/kg":target,
            "Method":policy,"Exact THB/m²":exact,"Quote THB/m²":quote,"Margin":pct,"Reference margin %":margin,**transport}
    out = io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:
        for filename,frame in [("proposal",pd.DataFrame([info])),("costs",breakdown),("stories",df),("summary",materials),("tiers",scenarios)]:
            if filename=="proposal" and name.lstrip().startswith(("=","+","-","@")):
                frame.at[0,"Project"]="'"+name
            z.writestr(filename+".csv",frame.to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
        if plan:
            z.writestr("deliveries.csv",pd.DataFrame(plan).to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
        z.writestr("unit.txt",unit_data)
    st.download_button("Download internal estimate · ZIP",out.getvalue(),"MakeBid.zip",type="primary",disabled=blocked)
with storytab:
    st.caption(f"Suggested/m² uses {margin}% margin. Quote/m² applies one selling rate to all selected stories.")
    st.dataframe(df.round(2),hide_index=True,width="stretch")
    s = st.selectbox("Review bill of materials",list(stories))
    st.dataframe(pd.DataFrame({"Material":table.Material,"CSV":raw[s][1]+[None],"Priced":stories[s][1],"Unit":table.Unit,
                               "THB":[x*y for x,y in zip(stories[s][1],rates)]}),hide_index=True)
with calc:
    st.write("GD starts at strand density × 50 rounded to ฿5. Each step adjusts the price using actual minus target profit/kg. The exact rate is (cost + target × strand kg) / area.")
    st.line_chart(pd.DataFrame(trace,columns=["Price","Profit/kg"])[["Profit/kg"]].assign(Target=target))
    st.write("Quantities round to whole units, ties to even. Ducts combine in pairs (75 + 60 and 47 + 42), each rounded up to 6 m lengths. Bar chairs use 5% of rounded strand kg.")
    st.write("Truck counts use strand alone per dispatch. Up to 6,000 kg uses a 6-wheel trip. Larger loads use 11,500 kg trucks plus any remainder. Proportional freight uses current diesel / 29.94. Legacy Excel VBA uses 1.01 / 0.89 × (1.01 + 0.03 × (fuel − 34)).")
    st.write("Monthly target = 8 + 2 × max(0, 1 − volume / 200). Profit covers the costs shown only. No additional overhead or tax is included.")


