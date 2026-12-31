import io
import zipfile
import hashlib
import pandas as pd
import streamlit as st
"""POSTECK MakeBid. Deployment is restricted by Streamlit Community Cloud private hosting."""
# from access import require_owner  # Retained for restoration of in-app Google authentication.

st.set_page_config(page_title="POSTECK · MakeBid", layout="wide")
# require_owner()  # Disabled 2026-12-31 only after verifying private hosting. RESTORE import and call before making this app public.
# Keep the Streamlit app private and restrict viewers to the authorized owner; native hosting authentication is the active access control.

from engine import TIERS, tier_target
from engine import deliveries, solve, plan_building_freight, labor_schedule, LABOR_BANDS
import rate_store
import diesel
import httpx
from datetime import datetime
from engine import ROOT, ITEMS, RATES, WEIGHTS, project, units, prepare, trucks, estimate, number
from nas_ui import select_nas
from nas_bridge_client import NASBridge
from pricing_reference import make_reference, save_reference, read_reference, reference_bytes, filename as reference_filename
from pricing_scenarios import compare, negotiate, reply_preview, helix_charge_per_m2, floor_profit_rows, gd_split_rate, compact_reply_rows
from approval_review import publish_review, review_link, render_reply, signed_get, signed_put
from protocol import key

if st.query_params.get("stage") == "reply":
    render_reply(st,NASBridge(st.secrets["nas_bridge"]),st.query_params.get("approval",""),st.query_params.get("code",""))
    st.stop()

example = "Demo project"
previous = st.session_state.pop("priced_inputs",None)
st.caption("POSTECK    /    PRESTRESSING    /    INTERNAL ESTIMATE")
heading, action = st.columns([3,1],vertical_alignment="center")
linked_request = bool(st.query_params.get("approval") or st.query_params.get("code"))
request_code = st.query_params.get("code", "")
if linked_request:
    heading.title("Price request · Project " + (request_code if len(request_code) == 5 and request_code.isascii() and request_code.isdigit() else "—"))
    if request_code == "00000":
        st.info("PRIVATE TEST · Synthetic project only. No ClickUp message will be sent.")
    st.caption("Review the request, edit the fields, and approve the project lookup. No quotation will be sent.")
else:
    heading.title("MakeBid")
run_slot = action.empty()
if not linked_request:
    run_slot.button("Run proposal", type="primary", width="stretch", disabled=True, key="waiting")
inputs = st.container()
# Keep request controls in the mobile-visible main page, not the collapsed sidebar.
request_form = st.container(border=True) if linked_request else None
transport_panel = st.container(border=True) if linked_request else None
status = st.empty()

def pause(message):
    status.info(message)
    st.stop()

with st.sidebar:
    st.title("MakeBid")
    source_choices = [example, "Upload project"]
    if st.secrets.get("nas_bridge"):
        source_choices.append("NAS project")
    if linked_request:
        if "NAS project" not in source_choices:
            pause("The private NAS connector is not available. Please contact the administrator.")
        source = "NAS project"
    else:
        source = inputs.radio("Project data", source_choices, horizontal=True)
    demo = source == example
    label = "Example · Three stories"
    nas_mode = source == "NAS project"
    intake = None
    name = "" if nas_mode else st.text_input("Project", label if demo else "New proposal")
    bundled_rates = None
    story_labels = {}
    story_buildings = {}
    try:
        if demo:
            from demo import demo_files
            files = demo_files(ITEMS)
        elif nas_mode:
            if linked_request:
                with request_form:
                    name, (raw, story_labels, story_buildings, bundled_rates), intake = select_nas(st, project, pause, sorted(RATES))
            else:
                name, (raw, story_labels, story_buildings, bundled_rates), intake = select_nas(st, project, pause, sorted(RATES))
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
        if not nas_mode:
            raw = project(files)
        ratefile = None if bundled_rates is not None else st.file_uploader("Unit prices · unit.txt", "txt")
        saved = rate_store.read_default()
        using_saved = False
        if bundled_rates is not None:
            data = bundled_rates
            st.caption("Starting rates: project unit.txt.")
        elif ratefile:
            data = ratefile.getvalue()
        elif nas_mode:
            pause("No unit.txt was found in this project. Upload its correct unit.txt in the sidebar before pricing; general saved rates will not be substituted.")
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
        # Bind editable inputs to the exact project/approval and rate file, not to prior projects.
        rate_origin = "Project unit.txt" if bundled_rates is not None else ("Uploaded unit.txt" if ratefile else ("Saved unit.txt" if using_saved else "Illustrative demo rates"))
        rate_hash = hashlib.sha256(data).hexdigest()
        rate_context = hashlib.sha256(repr((name, source, intake["code"] if nas_mode else "", st.query_params.get("approval", ""), st.session_state.get("nas_received_job","") if nas_mode else "", rate_hash)).encode()).hexdigest()[:24]
        reset_key = "rate_reset_" + rate_context
        rate_widget_key = rate_context + "_" + str(st.session_state.get(reset_key,0))
    except (ValueError, OverflowError, OSError) as err:
        status.error(str(err))
        st.stop()
    if not using_saved and bundled_rates is None and not ratefile:
        st.warning("Illustrative quantities and rates. Upload your project and unit.txt for a real estimate.")
    span = (min(raw),max(raw))
    if len(raw)>1:
        span = st.select_slider("Story range",list(raw),value=span,format_func=lambda x:story_labels.get(x,str(x)))
    scope = intake["scope"] if nas_mode else st.selectbox("Scope",["All work","Supply only","Hardware only"])
    stories = {s:(a,prepare(q,scope=="Hardware only")) for s,(a,q) in raw.items() if span[0]<=s<=span[1]}
    if scope != "All work":
        st.caption("Labor excluded." + (" Cement excluded." if scope=="Hardware only" else ""))
    with (transport_panel if linked_request else st.container()):
        st.subheader("Quick pricing inputs")
        st.caption("Change the four common bidding assumptions here. Other material prices remain in Unit prices.")
        c1,c2=st.columns(2)
        strand_rate = c1.number_input("Strand · THB/kg",min_value=0.0,value=base[0],step=0.50,key="strand_"+rate_widget_key)
        labor = c2.number_input("Labor · THB/kg strand",min_value=0.0,value=base[24],step=0.25,disabled=scope!="All work",key="labor_"+rate_widget_key)
        route = intake["location"] if nas_mode else st.selectbox("Province or Bangkok district",sorted(RATES),index=sorted(RATES).index("Krabi") if demo else None,
                             format_func=lambda s:"Khon Kaen (Khonkan)" if s=="Khonkan" else s)
        labor_costs={s:q[0]*labor if scope=="All work" else 0.0 for s,(_,q) in stories.items()}
        labor_rows=[]; labor_valid=True
        labor_meta={"Labor basis":"Uniform unit.txt rate" if scope=="All work" else "Labor excluded"}
        if scope=="All work":
            # Shared private unapproved suggestions are tied to this exact lookup job.
            draft=None
            if linked_request:
                try:
                    draft=signed_get(NASBridge(st.secrets["nas_bridge"]),key("labor-draft",st.query_params["approval"],"json"))
                    if draft and (draft.get("job")!=st.session_state["nas_received_job"] or draft.get("code")!=intake["code"] or draft.get("location")!=route):
                        draft=None
                except Exception:
                    st.warning("Could not load a saved labor suggestion. Review manually.")
            opts=["Uniform rate (unit.txt)","Floor weight-band schedule"]
            labor_mode=st.radio("Labor cost basis",opts,index=1 if draft else 0,key="labor_basis_"+rate_widget_key)
            if labor_mode==opts[1]:
                version=(draft or {}).get("revision","new")
                lk=rate_widget_key+"_"+version
                st.caption("Rates from the private subcontractor table. Each BOM floor/zone is priced independently.")
                source_note=st.text_input("Labor rate source / location / contractor / row",value=(draft or {}).get("source",""),key="labor_source_"+lk)
                default_bands=(draft or {}).get("bands",[None]*5)
                band_rates=[]
                for i,band in enumerate(LABOR_BANDS):
                    band_rates.append(st.number_input(band+(" · THB lump sum" if i==0 else " · THB/kg"),min_value=0.,value=default_bands[i],step=0.25,key=f"labor_band_{i}_{lk}"))
                grout_opts=["Not yet confirmed","Included in listed labor rate","Add separate grout rate"]
                # Owner policy: normally the labor rate includes grout. Explicit separate charges override this default.
                grout_default=(draft or {}).get("grout_basis",grout_opts[1])
                if grout_default not in (grout_opts[1],grout_opts[2]): grout_default=grout_opts[1]
                grout_basis=st.radio("Grouting labor",grout_opts,index=grout_opts.index(grout_default),key="grout_basis_included_"+lk,help="Included by default; select separate only when specified.")
                grout_rate=st.number_input("Additional grout labor · THB/kg",min_value=0.,value=float((draft or {}).get("grout_rate",0.0)),step=.05,key="grout_rate_"+lk) if grout_basis==grout_opts[2] else 0.
                try:
                    labor_costs,labor_rows=labor_schedule(stories,band_rates,grout_rate)
                except ValueError:
                    labor_valid=False
                    st.info("Enter the applicable subcontractor weight-band rates before confirming pricing.")
                if labor_rows:
                    for row in labor_rows:row["Floor"]=str(story_labels.get(row["Story"],row["Story"]))
                    st.dataframe(pd.DataFrame(labor_rows).drop(columns="Story").round(2),hide_index=True,width="stretch")
                    st.write(f"Total labor: **฿{sum(labor_costs.values()):,.2f}**")
                # Saving a suggestion does not confirm pricing inputs or approve a quote.
                if linked_request and st.button("Save labor suggestion for review",key="labor_suggest_"+lk,disabled=not labor_rows or not source_note.strip()):
                    import uuid
                    payload={"version":1,"code":intake["code"],"job":st.session_state["nas_received_job"],"location":route,
                             "source":source_note.strip(),"bands":band_rates,"grout_basis":grout_basis,"grout_rate":grout_rate,"revision":uuid.uuid4().hex}
                    try:
                        signed_put(NASBridge(st.secrets["nas_bridge"]),key("labor-draft",st.query_params["approval"],"json"),payload)
                        st.success("Private labor suggestion saved. Reopen this request to review it; no approval has been recorded.")
                    except Exception:
                        st.error("Could not save the labor suggestion.")
                labor_valid=bool(labor_rows and source_note.strip() and grout_basis!=grout_opts[0])
                if grout_basis==grout_opts[0]:
                    st.warning("Confirm whether grouting is included or additional before approving the cost basis.")
                labor_meta={"Labor basis":"Floor weight-band schedule","Labor source":source_note.strip(),"Labor schedule":band_rates,
                            "Grouting basis":grout_basis,"Additional grout THB/kg":grout_rate}
        labor_meta["Labor by floor"]=[{"Floor":str(story_labels.get(s,s)),"THB":c} for s,c in labor_costs.items()]
        if labor_rows: labor_meta["Labor by floor"]=labor_rows
        labor_meta["Labor total THB"]=sum(labor_costs.values())
        mode = st.radio("Freight source",["Truck rates","Saved unit.txt rate"],horizontal=True,
                        index=1 if nas_mode or bundled_rates is not None or ratefile is not None else 0,
                        key="freight_source_"+rate_widget_key)
        if mode == "Truck rates" and not route:
            pause("Choose a province or district in the sidebar to enable Run proposal.")
        # Keep the live reference distinct from the price used in a bid.
        fuel_basis = "Saved freight · no fuel adjustment"
        if mode == "Truck rates":
            fuel_basis = st.radio("Diesel price for this estimate",
                                  ["Today's verified price","Assumed price at construction"],
                                  horizontal=False,key="fuel_basis_"+rate_widget_key,
                                  help="For bidding, use an expected future diesel price. Today's reference remains visible.")
        today_fuel = None
        today_source = "Unavailable"
        with st.spinner("Checking today's regular diesel in Thailand…"):
            try:
                today_fuel, checked = diesel.check_today()
                today_source = diesel.FEED
            except (httpx.HTTPError, ValueError, KeyError, TypeError, OverflowError):
                checked = datetime.now(diesel.ICT)
                st.warning("Today's diesel reference could not be verified.")
                st.link_button("Check Bangchak Hi Diesel S",diesel.WIDGET)
                st.button("Retry live check")
                if fuel_basis == "Today's verified price":
                    today_fuel = st.number_input("Today's verified Hi Diesel S · ฿/L",0.01,199.99,value=None,
                                                 key=f"manual-{checked.date()}-{rate_widget_key}")
                    if not today_fuel or not st.checkbox("I checked today's regular diesel",key=f"confirm-{checked.date()}-{today_fuel}-{rate_widget_key}"):
                        pause("Verify today's diesel or select an assumed construction price.")
                    today_source = "Manual verification · "+diesel.WIDGET
        fuel = None
        fuel_source = "Not applied · saved project freight"
        if fuel_basis == "Assumed price at construction":
            fuel = st.number_input("Assumed construction diesel · ฿/L",min_value=0.01,max_value=199.99,
                                   value=float(today_fuel) if today_fuel is not None else None,step=0.50,
                                   key="assumed_fuel_"+rate_widget_key,
                                   help="The freight calculation uses this planning assumption, not the live price.")
            if fuel is None:
                pause("Enter the assumed diesel price for construction.")
            fuel_source = "User assumption · future construction"
        elif fuel_basis == "Today's verified price":
            fuel = today_fuel
            fuel_source = today_source
        if today_fuel is not None:
            st.caption(f"Today's verified diesel: ฿{today_fuel:.2f}/L")
        if fuel is not None:
            st.caption(f"Diesel applied: ฿{fuel:.2f}/L · Excel base ฿{diesel.BASE:.2f}/L")
        transport = {"Freight source":mode,"Diesel source":fuel_source,"Diesel basis":fuel_basis,
                     "Today's diesel THB/L":today_fuel,"Today's diesel source":today_source,
                     "Checked ICT":checked.isoformat(timespec="seconds"),"Excel form base THB/L":diesel.BASE,
                     "Diesel change %":(fuel/diesel.BASE-1)*100 if fuel is not None else None,
                     "Diesel THB/L":fuel,"Diesel ratio":fuel/diesel.BASE if fuel is not None else None}
        transport.update(labor_meta)
        plan = []
        if mode == "Truck rates":
            groups = {}
            for story,values in stories.items():
                groups.setdefault(story_buildings.get(story,"Project"),{})[story]=values
            grouping_limits = {}
            st.caption("Default: separate shipments for every floor. Choose grouping independently for each building.")
            for building, group in groups.items():
                bk=hashlib.sha256(str(building).encode()).hexdigest()[:12]
                prefix=f"{building} · " if nas_mode else ""
                if len(group)<2:
                    grouping_limits[building]=1
                    st.caption(prefix+"One floor · separate shipment")
                    continue
                grouped=st.checkbox(prefix+"Group consecutive floors",value=False,key="group_"+rate_widget_key+"_"+bk)
                grouping_limits[building]=(2 if len(group)==2 else int(st.number_input(prefix+"Maximum floors per dispatch",2,len(group),2,key="group_limit_"+rate_widget_key+"_"+bk))) if grouped else 1
            combined=any(n>1 for n in grouping_limits.values())
            with st.expander("Advanced freight rates and adjustment",expanded=False):
                c,d = st.columns(2)
                r6 = c.number_input("Base ฿ / 6-wheel",0.,value=float(RATES[route]["6"]),key="truck6_"+route+"_"+rate_widget_key)
                r10 = d.number_input("Base ฿ / 10-wheel",0.,value=float(RATES[route]["10"]),key="truck10_"+route+"_"+rate_widget_key)
                method = st.selectbox("Diesel adjustment",["Proportional","Legacy Excel VBA"],key="fuel_adjust_"+rate_widget_key)
            factor = diesel.multiplier(fuel,method=="Legacy Excel VBA")
            if factor <= 0:
                pause("The selected diesel price gives a non-positive freight adjustment. Check the fuel assumption or adjustment method.")
            plan,freight_by_story,building_freight = plan_building_freight(groups,grouping_limits,r6,r10,factor)
            baseline = sum(x["Separate freight THB"] for x in building_freight)
            n6,n10 = (sum(x[k] for x in plan) for k in ["6-wheel trips","10-wheel trips"])
            t6,t10 = n6,n10
            # Global overrides would transfer costs between buildings. Keep the legacy option only for a single building.
            manual_trips = st.checkbox("Override trip counts") if not combined and len(groups)==1 else False
            if manual_trips:
                c,d = st.columns(2)
                t6 = c.number_input("6-wheel trips",0,value=n6,key=f"s{span}{n6}{demo}")
                t10 = d.number_input("10-wheel trips",0,value=n10,key=f"l{span}{n10}{demo}")
                plan = []
                adjusted=(t6*r6+t10*r10)*factor
                freight_by_story={s:adjusted/len(stories) for s in stories}
                building_freight[0].update({"Dispatches":None,"Freight THB":adjusted,"Savings THB":baseline-adjusted})
            raw_total = t6*r6+t10*r10
            freight = raw_total*factor/len(stories) # summary only, not used to price floors
            transport.update({"6-wheel trips":t6,"10-wheel trips":t10,"6-wheel rate":r6,"10-wheel rate":r10,
                              "Adjusted 6-wheel THB":r6*factor,"Adjusted 10-wheel THB":r10*factor,
                              "Adjustment":method,"Multiplier":factor,"Base freight THB":raw_total,
                              "Adjusted freight THB":raw_total*factor,"Separate freight THB":baseline,
                              "Grouping by building":grouping_limits,"Freight by building":building_freight,
                              "Freight by floor":[{"Floor":str(story_labels.get(s,s)),"THB":f} for s,f in freight_by_story.items()],
                              "Combined shipment":combined,"Manual trips":manual_trips,"Savings THB":baseline-raw_total*factor})
            st.caption(f"**฿{raw_total*factor:,.2f} total freight** · {t6} × 6-wheel · {t10} × 10-wheel. Costs allocated within each dispatch; never across buildings.")
        else:
            freight = st.number_input("Freight ฿ / story",0.,value=base[23],key="freight_"+rate_widget_key)
            freight_by_story={s:freight for s in stories}
            transport.update({"Adjustment":"Already priced · no second adjustment","Adjusted freight THB":freight*len(stories),"Combined shipment":False,"Freight by floor":[{"Floor":str(story_labels.get(s,s)),"THB":f} for s,f in freight_by_story.items()]})
            st.caption("Switch to Truck rates above to change the diesel assumption or combine shipments.")
        if mode=="Saved unit.txt rate":
            st.write(f"**฿{freight:,.2f}** per floor · no grouping")
    st.subheader("Pricing")
    kg = sum(q[0] for a,q in stories.values())
    scenario_text = ", ".join(map(str,intake["targets"])) if nas_mode else st.text_input("Comparison targets · THB/kg", "5, 6, 7, 8, 9, 10")
    project_type = intake["project_type"] if nas_mode else None
    if nas_mode and project_type is None:
        pause("Confirm whether this project is for bidding or construction.")
    try:
        scenario_targets = list(dict.fromkeys(number(v) for v in scenario_text.split(",") if v.strip()))
        if not 1 <= len(scenario_targets) <= 8 or any(t < 5 or t > 1000 for t in scenario_targets):
            raise ValueError
    except ValueError:
        pause("Enter 1–8 comma-separated comparison targets between 5 and 1000 THB/kg.")
    independent_scenarios = nas_mode
    if nas_mode:
        tier=TIERS[6]
        value=target=scenario_targets[0]
        policy="GD · round up to ฿5"
        manual=None
        margin=25
        st.caption("GD profit targets: "+", ".join(f"฿{x:g}/kg" for x in scenario_targets)+". Each building is calculated over its full area. At final approval choose one target for all, or a different target for each building.")
    else:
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
               f"{checked:%d %b %Y · %H:%M:%S} ICT")
    st.write(f"Today's reference: **฿{today_fuel:.2f}/L** ({'live feed' if today_source==diesel.FEED else 'manually verified'})" if today_fuel is not None else "Today's reference: unavailable.")
    if mode=="Truck rates":
        st.write(f"**{fuel_basis}: ฿{fuel:.2f}/L** ÷ Excel form base **฿{diesel.BASE:.2f}/L** "
                 f"= **{fuel/diesel.BASE:.6f}×** ({fuel/diesel.BASE-1:+.2%})")
        if fuel_basis == "Assumed price at construction":
            st.caption("Planning assumption only; not a live or forecast fuel quote.")
        if method=="Legacy Excel VBA":
            st.write(f"Legacy Excel VBA factor = 1.01 / 0.89 × (1.01 + ({fuel:.2f} − 34) × 0.03) = **{factor:.6f}×**")
        st.write(f"{method} freight · ฿{raw_total:,.2f} × {factor:.6f} = **฿{raw_total*factor:,.2f}** "
                 f"({factor-1:+.2%}) · allocated to dispatched floors only")
        st.caption(f"6-wheel ฿{r6:,.2f} → ฿{r6*factor:,.2f} × {t6} trips   |   "
                   f"10-wheel ฿{r10:,.2f} → ฿{r10*factor:,.2f} × {t10} trips")
        st.dataframe(pd.DataFrame(building_freight).round(2),hide_index=True,width="stretch")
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
                if nas_mode:
                    batch["Zones"] = ", ".join(story_labels[int(x)] for x in batch["Zones"].split(", "))
            if any(b["Material kg"]>b["Capacity kg"] for b in plan):
                st.warning("Estimated material weight exceeds the strand-based truck capacity on at least one dispatch. Reduce zones or revise truck counts before quoting.")
            with st.expander("Delivery schedule",expanded=combined):
                st.dataframe(pd.DataFrame(plan).round(2),hide_index=True,width="stretch")
    else:
        st.info(f"Saved freight ฿{freight:,.2f}/story is treated as already adjusted. No additional diesel charge.")
summary,editor,storytab,calc = st.tabs(["Proposal","Unit prices","Floor BOM","GD & assumptions"])
with editor:
    st.info(f"Starting cost basis: {rate_origin} · 23 material rates, freight ฿{base[23]:,.2f}/story and labor ฿{base[24]:,.2f}/kg strand.")
    if st.button("Reset all prices to the loaded unit.txt", key="reset_button_"+rate_context):
        st.session_state[reset_key] = st.session_state.get(reset_key,0)+1
        st.session_state.pop("confirmed_pricing_inputs",None)
        st.rerun()
    st.write(f"Quick inputs: strand **฿{strand_rate:,.2f}/kg**, effective labor **฿{sum(labor_costs.values())/kg:,.2f}/kg**. Edit other material rates below.")
    qty = [sum(col) for col in zip(*(q for a,q in stories.values()))]
    table = pd.DataFrame({"Material":[i[1] for i in ITEMS],"Unit":[i[2] for i in ITEMS],"Quantity":qty,"THB/unit":base[:23]})
    edited_other = st.data_editor(table.iloc[1:].drop(columns="Quantity").reset_index(drop=True),hide_index=True,width="stretch",disabled=["Material","Unit"],
        column_config={"THB/unit":st.column_config.NumberColumn(required=True,min_value=0.,format="%.4f")},key="other_material_rates_"+rate_widget_key)
    strand_row = table.iloc[:1].drop(columns="Quantity").copy()
    strand_row.loc[:,"THB/unit"] = strand_rate
    edited = pd.concat([strand_row,edited_other],ignore_index=True)
    edited["Quantity"] = qty
    rates = [number(x) for x in edited["THB/unit"]]
    helix_uplift=st.number_input("Helix uplift after whole-baht rounding · THB/m²",min_value=0.0,max_value=20.0,value=1.0,step=0.5,key="helix_uplift_"+rate_widget_key,
                                 help="For a nonzero helix cost, first round up to the next whole THB/m², then add this allowance. No charge if no helix.")
    transport["Helix rounding uplift THB/m²"]=helix_uplift
    unit_freight=base[23] if mode=="Truck rates" else freight
    unit_labor=base[24] if labor_meta["Labor basis"]=="Floor weight-band schedule" else labor
    unit_data = ("\n".join(map(str,rates+[unit_freight,unit_labor]))+"\n").encode()
    st.caption("Line 24 retains the saved per-floor freight rate when using truck calculations. The approved reference records actual freight and labor by floor; line 25 retains the uniform labor reference when using bands.")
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
current = (name,source,raw,story_labels,span,scope,route,rate_context,rates,labor,freight,tier,target,value,policy,manual,margin,scenario_targets,independent_scenarios,project_type,
           checked.date(),{k:v for k,v in transport.items() if k!="Checked ICT"})
# A private calculation preview is not an approved reference or final quote.
if nas_mode and (labor_valid or labor_rows):
    with st.container(border=True):
        st.subheader("Draft GD calculation · not approved")
        st.caption("For input review only. Nothing will be published or sent. The signed approval workflow starts after you confirm the final cost assumptions.")
        if not labor_valid:
            st.warning("Grouting or the labor source is not yet confirmed; this draft may exclude additional grouting cost.")
        preview_details=estimate(stories,rates,freight_by_story,labor_costs,scenario_targets[0],margin/100)[0]
        preview_groups={b:[r for r in preview_details if story_buildings[r["Story"]]==b] for b in dict.fromkeys(story_buildings[s] for s in stories)}
        preview_prices={goal:{b:gd_split_rate(rows,goal,solve,helix_uplift) for b,rows in preview_groups.items()} for goal in scenario_targets}
        preview_variants=compare(preview_details,story_buildings,scenario_targets,separate=True,helix_uplift=helix_uplift,gd_prices=preview_prices)
        preview_table=[]
        for v in preview_variants:
            for row in v["buildings"]:
                preview_table.append({"Building":row["Building"],"Target THB/kg":v["target"],"Area m²":row["Area m²"],
                    "Strand kg":row["Strand kg"],"PT THB/m²":row["Base quote/m²"],"Helix THB/m²":row["Helix component/m²"],
                    "Cost THB":row["Cost THB"],"Bid THB":row["Bid THB"],"Profit THB":row["Profit THB"],"Actual profit THB/kg":row["Profit THB/kg"]})
        st.dataframe(pd.DataFrame(preview_table).round(2),hide_index=True,width="stretch")
        st.dataframe(pd.DataFrame([{"Target THB/kg":v["target"],"Total profit THB":v["total"]["Profit THB"],"Actual profit THB/kg":v["total"]["Profit THB/kg"]} for v in preview_variants]).round(2),hide_index=True,width="stretch")
if not labor_valid:
    pause("Complete and review the subcontractor labor schedule before confirming pricing inputs.")
if nas_mode:
    confirmation_key=hashlib.sha256(repr(current).encode()).hexdigest()[:24]
    with (st.container(border=True) if linked_request else st.sidebar):
        with st.form("rate_approval_"+confirmation_key):
            st.caption("Review the Unit prices tab and freight calculation before approving. Other advanced settings are in the sidebar.")
            confirmed=st.checkbox("I confirm the current unit prices, labor, freight, scope and profit targets.")
            approve_rates=st.form_submit_button("Confirm pricing inputs")
        reference = None
        if approve_rates and confirmed:
            try:
                reference = make_reference(intake["code"],name,intake,unit_data,rate_hash,rate_origin,
                                           [story_buildings[story] for story in stories],transport)
                if linked_request:
                    save_reference(NASBridge(st.secrets["nas_bridge"]),st.query_params["approval"],
                                   intake["code"],st.session_state["nas_received_job"],reference)
                st.session_state["approved_reference_"+confirmation_key] = reference
                st.session_state["confirmed_pricing_inputs"]=confirmation_key
            except Exception:
                st.error("Could not prepare the approved reference. Please retry the confirmation.")
        reference = reference or st.session_state.get("approved_reference_"+confirmation_key)
        if reference is None and linked_request:
            try:
                reference=read_reference(NASBridge(st.secrets["nas_bridge"]),st.query_params["approval"],
                                         intake["code"],st.session_state["nas_received_job"])
            except Exception:
                st.warning("Unable to retrieve the latest approved pricing reference.")
        if reference:
            st.caption("Approved rate reference for this request. NAS archive upload is separate; this file does not approve a quotation.")
            st.write(f"Confirmed on {reference['approved_at_ict']} · Project {reference['project_code']}")
            st.download_button("Download approved rate reference · JSON",reference_bytes(reference),
                               reference_filename(reference),mime="application/json",key="reference_download")
            st.download_button("Download approved unit.txt",reference["unit_txt"].encode("utf-8"),
                               "unit.txt",key="reference_unit_download")
    if st.session_state.get("confirmed_pricing_inputs")!=confirmation_key:
        pause("Review and confirm the pricing inputs. Any changed price requires a new confirmation.")
clicked = run_slot.button("Run proposal",type="primary",width="stretch",key="run_proposal")
if not clicked and current != previous:
    status.info("Review the diesel check and unit prices, then select Run proposal." if previous is None
                else "Inputs changed. Select Run proposal to refresh the quote and downloads.")
    st.stop()
st.session_state.priced_inputs = current
details, exact, trace = estimate(stories,rates,freight_by_story,labor_costs,target,margin/100,manual,"nearest" in policy)
if nas_mode:
    # Use the existing GD engine on each complete building, not on individual floors.
    building_stories={b:{story:values for story,values in stories.items() if story_buildings[story]==b} for b in dict.fromkeys(story_buildings[story] for story in stories)}
    original_details=details
    gd_prices={goal:{b:gd_split_rate([r for r in original_details if r["Story"] in group],goal,solve,helix_uplift) for b,group in building_stories.items()} for goal in scenario_targets}
    details=sorted([row for b,group in building_stories.items() for row in estimate(group,rates,freight_by_story,labor_costs,target,manual=gd_prices[target][b])[0]],key=lambda r:r["Story"])
df = pd.DataFrame(details)
if nas_mode:
    df["Building"] = df["Story"].map(story_buildings)
    df["Story"] = df["Story"].map(story_labels)
quote = details[0]["Quote/m²"]
cost, revenue, profit = (df[k].sum() for k in ["Cost","Revenue","Profit"])
materials = edited.copy()
materials["Amount THB"] = materials.Quantity*materials["THB/unit"]
materials["kg/unit"] = WEIGHTS
materials["Weight kg"] = materials.Quantity*materials["kg/unit"]
with header:
    metrics=[("Total bid",f"฿{revenue:,.2f}"),("Profit",f"฿{profit:,.2f}"),("Profit / kg",f"฿{profit/kg:.2f}")]
    if not nas_mode:metrics.insert(0,("Quote / m²",f"฿{quote:,.2f}"))
    for c,(label,metric_value) in zip(st.columns(len(metrics)),metrics):
        c.metric(label,metric_value,border=True)
    if nas_mode:st.caption(f"Preview of first GD target ฿{target:g}/kg. Each building is quoted individually.")
    else:st.caption(f"Target ฿{target:.2f}/kg   ·   Unrounded rate ฿{exact:.4f}/m²   ·   Break-even ฿{cost/area:,.2f}/m²")
    blocked = profit < 5*kg-1e-7 or (tier==TIERS[4] and (profit<50000-1e-7 or profit/kg<=10))
    if blocked:
        st.error("Below the ฿5/kg limit or tiny project minimum. Preview only. Raise the quote or use GD round up.")
    elif profit/kg < target-1e-8:
        st.warning(f"Below target by ฿{target*kg-profit:,.2f} at the selected price.")
    if any(x and not y for x,y in zip(qty,rates)) or not freight or (scope=="All work" and not all(labor_costs.values())):
        st.warning("A used material, freight or applicable labor rate is zero. Review cost inputs.")
with summary:
    a,b = st.columns([3,2])
    chart_slot=b.container()
    floor_rows=[{"Floor":str(story_labels.get(r["Story"],r["Story"])),"Building":story_buildings.get(r["Story"],"Project"),
                 "Area m²":r["Area m²"],"Cost THB":r["Cost"]} for r in details]
    chart_prices={story_buildings.get(r["Story"],"Project"):r["Quote/m²"] for r in details}
    chart_basis="GD building-average quotation · first target" if nas_mode else "Average project quotation"
    parts = [df[k].sum() for k in ["Materials","Labor","Freight"]]+[cost,revenue,profit]
    breakdown = pd.DataFrame({"Component":["Materials","Labor","Freight","Total cost","Bid","Profit"],"THB":parts,
                              "THB/m²":[x/area for x in parts],"THB/kg strand":[x/kg for x in parts]})
    if nas_mode:
        st.subheader("Building totals")
        bdf = df.groupby("Building", as_index=False)[["Area m²","Strand kg","Cost","Revenue","Profit"]].sum()
        bdf["Quote/m²"] = bdf.Revenue / bdf["Area m²"]
        bdf["Profit/kg"] = bdf.Profit / bdf["Strand kg"]
        bdf["Strand kg/m²"] = bdf["Strand kg"] / bdf["Area m²"]
        st.dataframe(bdf.round(2),hide_index=True,width="stretch")
    a.subheader("Cost breakdown")
    a.dataframe(breakdown.round(2),hide_index=True,width="stretch")

    pct = f"{profit/revenue:.2%}" if revenue else "—"
    helix_cost = float(df["Helix cost"].sum())
    st.write(f"Margin **{pct}** · Material weight **{materials['Weight kg'].sum():,.1f} kg**")
    st.subheader("Quote breakdown · base + helix")
    if not nas_mode:
        helix_sale=helix_charge_per_m2(helix_cost,area,helix_uplift)*area
        st.metric("THB/m²",f"{quote-helix_sale/area:,.2f} + {helix_sale/area:,.2f} = {quote:,.2f}")
        st.caption(f"Helix rounded up plus ฿{helix_uplift:g}/m²; total price unchanged.")
    else:
        st.caption("Building-level PT and helix quote components are shown in the selected GD proposal only.")
    with st.expander("Material totals and weights"):
        st.dataframe(materials.round(5),hide_index=True)
    comparisons = []
    for goal in scenario_targets:
        label = f"Target {goal:g} THB/kg"
        rate = estimate(stories,rates,freight_by_story,labor_costs,goal)[0][0]["Quote/m²"]
        gain = rate*area-cost
        comparisons.append([label,goal,rate,rate*area,gain,gain/kg])
    scenarios = pd.DataFrame(comparisons,columns=["Tier","Target/kg","Quote/m²","Bid THB","Profit THB","Actual/kg"])
    if not nas_mode:
        with st.expander("Compare requested profit scenarios · rounded up to ฿5/m²",expanded=True):
            st.dataframe(scenarios.round(2),hide_index=True,width="stretch")
    if nas_mode:
        variants=compare(details,story_buildings,scenario_targets,separate=True,helix_uplift=helix_uplift,gd_prices=gd_prices)
        variant_rows=[{"Target THB/kg":v["target"],**row} for v in variants for row in v["buildings"]]
        project_scenarios=[{"Target THB/kg":v["target"],"Area m²":v["total"]["Area m²"],"Bid THB":v["total"]["Bid THB"],"Profit THB":v["total"]["Profit THB"],"Profit THB/kg":v["total"]["Profit THB/kg"]} for v in variants]
        st.subheader("GD scenarios · choose one target")
        st.caption("Each building uses its entire area and cost basis; each building receives a distinct average quotation. Only combined project profit and total sales are shown privately.")
        if linked_request:
            try:
                approved_ref=st.session_state.get("approved_reference_"+confirmation_key)
                if not approved_ref:
                    raise ValueError("Current reference must be confirmed in this session")
                publish_review(NASBridge(st.secrets["nas_bridge"]),st.query_params["approval"],
                               intake["code"],st.session_state["nas_received_job"],approved_ref,variants,floor_rows=floor_rows)
                st.link_button("Open final reply approval page",review_link(st.query_params["approval"],intake["code"]),type="primary",width="stretch")
                st.caption("Select GD targets for the buildings and approve them together. Nothing is sent from this page.")
            except Exception:
                st.warning("The final review page could not be published. Confirm the current pricing inputs and run the proposal again.")
        st.caption("Tap a scenario row to view the compact average building proposal.")
        scenario_selection=st.dataframe(pd.DataFrame([{"Target THB/kg":v["target"],"Total bid THB":v["total"]["Bid THB"],"Profit THB":v["total"]["Profit THB"],"Actual profit THB/kg":v["total"]["Profit THB/kg"]} for v in variants]).round(2),
                        hide_index=True,width="stretch",on_select="rerun",selection_mode="single-row",key="choose_scenario_"+rate_context)
        if scenario_selection.selection.rows:
            goal=variants[scenario_selection.selection.rows[0]]["target"]
            selected_variant=next(v for v in variants if v["target"]==goal)
            chart_prices={r["Building"]:r["Quote/m²"] for r in selected_variant["buildings"]}
            chart_basis=f"Selected ฿{goal:g}/kg scenario · average building quotes"
            st.caption("Proposed ClickUp table preview — still requires your explicit approval.")
            st.dataframe(pd.DataFrame(compact_reply_rows(selected_variant["buildings"])).round(2),hide_index=True)
    with chart_slot:
        st.subheader("Profit by floor · THB")
        st.caption(chart_basis+" · no separate floor selling prices")
        floor_profit=pd.DataFrame(floor_profit_rows(floor_rows,chart_prices))
        st.bar_chart(floor_profit.set_index("Floor")["Profit THB"],height=260,color="#108477")
        losses=floor_profit.loc[floor_profit["Profit THB"]<0,"Floor"].tolist()
        if losses:st.warning("Below cost at the average rate: "+", ".join(losses))
    info = {"Project":name,"Project type":project_type or "","Starting cost basis":rate_origin,"Unit.txt SHA256":rate_hash,"Tier":tier,"Destination":route,"Scope":scope,"Area m²":area,"Strand kg":kg,"Target THB/kg":target,
            "Method":policy,"Exact THB/m²":None if nas_mode else exact,"Quote THB/m²":None if nas_mode else quote,"Margin":pct,"Reference margin %":margin,**transport}
    out = io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:
        for filename,frame in [("proposal",pd.DataFrame([info])),("costs",breakdown),("floor_profit",floor_profit),("summary",materials),("tiers",pd.DataFrame(project_scenarios) if nas_mode else scenarios)]:
            if filename=="proposal" and name.lstrip().startswith(("=","+","-","@")):
                frame.at[0,"Project"]="'"+name
            z.writestr(filename+".csv",frame.to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
        if nas_mode:
            z.writestr("buildings.csv",bdf.to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
            z.writestr("building_scenarios.csv",pd.DataFrame(variant_rows).to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
            z.writestr("project_scenarios.csv",pd.DataFrame(project_scenarios).to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
        z.writestr("labor_by_floor.csv",pd.DataFrame(transport["Labor by floor"]).to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
        z.writestr("freight_by_floor.csv",pd.DataFrame(transport["Freight by floor"]).to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
        if mode=="Truck rates":
            z.writestr("freight_by_building.csv",pd.DataFrame(building_freight).to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
        if plan:
            z.writestr("deliveries.csv",pd.DataFrame(plan).to_csv(index=False,float_format="%.6f").encode("utf-8-sig"))
        z.writestr("unit.txt",unit_data)
    st.download_button("Download internal estimate · ZIP",out.getvalue(),"MakeBid.zip",type="primary",disabled=blocked)
with storytab:
    st.caption("Review take-off quantities only. Selling prices are calculated from total costs and target profit for each building or project, not individual floors.")
    s = st.selectbox("Review bill of materials",list(stories),format_func=lambda x:story_labels.get(x,str(x)))
    st.dataframe(pd.DataFrame({"Material":table.Material,"CSV":raw[s][1]+[None],"Priced":stories[s][1],"Unit":table.Unit,
                               "THB":[x*y for x,y in zip(stories[s][1],rates)]}),hide_index=True)
with calc:
    st.write("Analytical solution: one average quote per building, never separate floor selling prices. GD is the target profit in THB/kg of strand; the solver calculates the exact rate directly.")
    st.latex(r"P_{PT}=\\max\\left(0,5\\left\\lceil\\frac{(C+gW)/A-H}{5}\\right\\rceil\\right)")
    st.caption("C = total building cost (THB), g = GD target (THB/kg), W = strand weight (kg), A = building area (m²), H = rounded helix selling rate (THB/m²). The total quote is PT + helix. Actual profit is checked after rounding; no GD iterations are required.")
    st.write("Quantities round to whole units, ties to even. Ducts combine in pairs (75 + 60 and 47 + 42), each rounded up to 6 m lengths. Bar chairs use 5% of rounded strand kg.")
    st.write("Truck counts use strand alone per dispatch. Up to 6,000 kg uses a 6-wheel trip. Larger loads use 11,500 kg trucks plus any remainder. Proportional freight uses current diesel / 29.94. Legacy Excel VBA uses 1.01 / 0.89 × (1.01 + 0.03 × (fuel − 34)).")
    st.write("Monthly target = 8 + 2 × max(0, 1 − volume / 200). Profit covers the costs shown only. No additional overhead or tax is included.")



