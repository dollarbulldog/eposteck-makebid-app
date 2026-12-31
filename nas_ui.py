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
    with st.form("nas_project_approval"):
        st.subheader("Project lookup approval")
        code=st.text_input("Project code",max_chars=5,key="nas_code").strip()
        location=st.selectbox("Province or Bangkok district",locations,index=None)
        project_type=st.radio("Project type",["Bidding (ประมูล)","Construction (ก่อสร้าง)"],horizontal=True)
        scope=st.selectbox("Scope",["All work","Supply only","Hardware only"])
        targets=st.text_input("Profit targets · THB/kg","6, 7, 8")
        rates_basis=st.radio("Unit prices",["Use project/saved rates for review","Review and enter revised rates"])
        approved=st.form_submit_button("Approve project lookup",type="primary")
    if approved:
        import re, math
        try:
            target_values=list(dict.fromkeys(float(x.strip()) for x in targets.split(",") if x.strip()))
            if not re.fullmatch(r"\d{5}",code) or not location or not 1<=len(target_values)<=8 or any(not math.isfinite(t) or not 5<=t<=1000 for t in target_values):
                raise ValueError("Please enter a valid project code, location and profit targets.")
            bridge=NASBridge(st.secrets["nas_bridge"])
            if not bridge.healthy(): raise ValueError("NAS worker heartbeat is unavailable or stale.")
            st.session_state.pop("nas_result",None)
            st.session_state.pop("nas_job",None)
            job=bridge.request(code)
            st.session_state["nas_job"]=(code,job,time.monotonic())
            st.session_state["nas_intake"]={"code":code,"location":location,"project_type":project_type,"scope":scope,"targets":target_values,"rates_basis":rates_basis}
        except ValueError as exc:
            pause(str(exc))
        except Exception:
            pause("NAS request could not be created; check the private bridge configuration.")
    intake=st.session_state.get("nas_intake")
    if not intake: pause("Complete the project form and approve the lookup.")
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
    selected=st.multiselect("Buildings to price",options,default=options,format_func=label.get,key="nas_buildings_"+code)
    return manifest["project_name"],datasets(manifest,files,parser,selected),intake
