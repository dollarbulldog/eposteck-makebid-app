"""Owner-authenticated Streamlit project loader. Existing MakeBid engine remains authoritative."""
import time
from nas_bridge_client import NASBridge
from project_files import ProjectError

def datasets(manifest,files,parser,selected):
    """Build a collision-free story dictionary while retaining building/floor labels."""
    raw={}; labels={}; buildings={}; rates=[]
    chosen=[b for b in manifest["buildings"] if b["id"] in selected]
    if not chosen:raise ProjectError("Choose at least one building")
    seq=0
    for b in chosen:
        f=dict(files[b["id"]]); rate=f.pop("unit.txt",None)
        rates.append(rate)
        for story,value in parser(f).items():
            seq+=1;raw[seq]=value; labels[seq]=f'{b["name"]} / Floor {story}';buildings[seq]=b["name"]
    if any(x!=rates[0] for x in rates[1:]):
        raise ProjectError("Selected buildings have different/missing unit files. Price them individually; do not mix cost bases.")
    return raw,labels,buildings,rates[0]

def select_nas(st,parser,pause,locations):
    import re, math
    params=st.query_params
    approval_id=params.get("approval","")
    linked_code=params.get("code","")
    linked=bool(approval_id or linked_code)
    if linked and (not re.fullmatch(r"[0-9a-f]{32}",approval_id) or not re.fullmatch(r"\d{5}",linked_code)):
        pause("This approval link is incomplete or invalid.")
    if linked:
        if st.session_state.get("approval_ref")!=approval_id:
            for k in ("nas_result","nas_job","nas_intake","nas_received_job"):
                st.session_state.pop(k,None)
            st.session_state["approval_ref"]=approval_id
        try:
            bridge=NASBridge(st.secrets["nas_bridge"])
            receipt=bridge.intake_receipt(approval_id,linked_code)
            if receipt and st.session_state.get("nas_received_job")!=receipt["job"]:
                st.session_state["nas_intake"]=receipt["intake"]
                st.session_state["nas_job"]=(linked_code,receipt["job"],time.monotonic()-max(0,time.time()-receipt["approved_at"]))
                st.session_state["nas_received_job"]=receipt["job"]
                st.session_state.pop("nas_result",None)
        except ValueError as exc: pause(str(exc))
        except Exception: pause("Could not check this private approval link. Please retry.")
    default=st.session_state.get("nas_intake",{}) if linked else {}
    location_default=default.get("location",params.get("location","") if linked else "")
    types=["Bidding (ประมูล)","Construction (ก่อสร้าง)"]
    scopes=["All work","Supply only","Hardware only"]
    bases=["Use project/saved rates for review","Review and enter revised rates"]
    form_suffix=approval_id if linked else "manual"
    with st.form("nas_project_approval_"+form_suffix):
        st.subheader("Project lookup approval")
        if linked: st.caption("Request-linked form. Review and edit all fields before submitting once.")
        code=st.text_input("Project code",value=linked_code if linked else "",max_chars=5,disabled=linked,key="nas_code_"+form_suffix).strip()
        location=st.selectbox("Province or Bangkok district",locations,index=locations.index(location_default) if location_default in locations else None)
        project_type=st.radio("Project type",types,index=types.index(default.get("project_type",types[0])),horizontal=True)
        scope=st.selectbox("Scope",scopes,index=scopes.index(default.get("scope",scopes[0])))
        targets=st.text_input("Profit targets · THB/kg",", ".join(str(x) for x in default.get("targets",[6,7,8])))
        rates_basis=st.radio("Unit prices",bases,index=bases.index(default.get("rates_basis",bases[0])),
                             format_func=lambda value: "Start from project unit.txt" if value==bases[0] else "Start from project unit.txt and revise rates")
        approved=st.form_submit_button("Approve project lookup",type="primary")
    if approved:
        try:
            target_values=list(dict.fromkeys(float(x.strip()) for x in targets.split(",") if x.strip()))
            if not re.fullmatch(r"\d{5}",code) or not location or not 1<=len(target_values)<=8 or any(not math.isfinite(t) or not 5<=t<=1000 for t in target_values):
                raise ValueError("Please enter a valid project code, location and profit targets.")
            if linked and code!=linked_code: raise ValueError("Approval project mismatch.")
            bridge=NASBridge(st.secrets["nas_bridge"])
            if not bridge.healthy(): raise ValueError("NAS worker heartbeat is unavailable or stale.")
            intake={"code":code,"location":location,"project_type":project_type,"scope":scope,"targets":target_values,"rates_basis":rates_basis}
            if linked:
                receipt=bridge.submit_intake(approval_id,intake)
                job=receipt["job"]
                st.session_state["nas_received_job"]=job
            else: job=bridge.request(code)
            st.session_state.pop("nas_result",None)
            st.session_state["nas_job"]=(code,job,time.monotonic())
            st.session_state["nas_intake"]=intake
        except ValueError as exc:
            pause(str(exc))
        except Exception:
            pause("NAS request could not be created; check the private bridge configuration.")
    intake=st.session_state.get("nas_intake")
    if not intake: pause("Complete the project form and approve the lookup.")
    if linked: st.success("Lookup approval saved for this request. A new submission records a revision.")
    code=intake["code"]
    pending=st.session_state.get("nas_job")
    if pending and pending[0]==code:
        pcode,job,started=pending
        try:
            bridge=NASBridge(st.secrets["nas_bridge"])
            with st.spinner("Loading area.csv and all building BOMs from NAS…"):
                # First call waits for the dedicated NAS worker. Later check button resumes same job.
                until=time.monotonic()+35
                result=bridge.result(job,pcode)
                while result is None and time.monotonic()<until:
                    time.sleep(2);result=bridge.result(job,pcode)
            if result is not None:
                st.session_state["nas_result"]=(code,result);st.session_state.pop("nas_job",None)
            elif time.monotonic()-started>900:
                st.session_state.pop("nas_job",None)
                pause("NAS job expired; verify the connector is running and try again.")
            else:
                st.button("Check NAS status",key="nas_check")
                pause("NAS worker still pending. Check again without duplicating the job.")
        except ValueError as e:
            st.session_state.pop("nas_job",None)
            pause(f"NAS project needs attention: {e}")
        except Exception:
            st.button("Check NAS status",key="nas_check_error")
            pause("NAS connection unavailable. Verify the private bucket or worker.")
    saved=st.session_state.get("nas_result")
    if saved is None or saved[0]!=code:pause("Enter the exact project code and select Load NAS project.")
    manifest,files=saved[1]
    options=[b["id"] for b in manifest["buildings"]]
    label={b["id"]:b["name"] for b in manifest["buildings"]}
    st.caption(f'{manifest["project_name"]} · {len(options)} building dataset(s) loaded')
    # Explicit OLD subfolders are historical versions, never quote them by default.
    archived=[b for b in options if any(part.strip().casefold()=="old" for part in label[b].replace("\\","/").split("/"))]
    active=[b for b in options if b not in archived]
    if archived:
        st.caption("Historical OLD datasets excluded by default: "+", ".join(label[b] for b in archived))
    selection_key="nas_buildings_active_"+code+"_"+str(st.session_state.get("nas_received_job","manual"))
    selected=st.multiselect("Buildings to price",options,default=active,format_func=label.get,key=selection_key)
    return manifest["project_name"],datasets(manifest,files,parser,selected),intake
