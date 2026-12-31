"""Owner-only, request-linked final quote review. Never sends to ClickUp."""
import hashlib, hmac, json, math, time, uuid
from urllib.parse import urlencode
from protocol import key, json_bytes, exists, read_limited, token, JOB, CODE
from pricing_reference import read_reference
from pricing_scenarios import negotiate, reply_preview, floor_profit_rows

def signed_put(bridge, path, payload):
    bridge.s3.put_object(Bucket=bridge.bucket,Key=path,
                         Body=json_bytes({**payload,"signature":token(bridge.secret,payload)}),
                         ContentType="application/json")

def signed_get(bridge, path):
    if not exists(bridge.s3,bridge.bucket,path):return None
    data=json.loads(read_limited(bridge.s3,bridge.bucket,path,262144))
    if not isinstance(data,dict) or not isinstance(data.get("signature"),str):
        raise ValueError("Invalid review receipt")
    sig=data.pop("signature")
    if not hmac.compare_digest(sig,token(bridge.secret,data)):
        raise ValueError("Invalid review signature")
    return data

def review_link(approval,code):
    if not JOB.fullmatch(approval) or not CODE.fullmatch(code):raise ValueError("Invalid request")
    return "https://eposteck-makebid.streamlit.app/?"+urlencode({"approval":approval,"code":code,"stage":"reply"})

def publish_review(bridge,approval,code,job,reference,variants,*,floor_rows=None):
    lookup=bridge.intake_receipt(approval,code)
    if not lookup or lookup["job"]!=job:raise ValueError("Project approval changed")
    current=read_reference(bridge,approval,code,job)
    if not current or reference["reference_id"]!=current["reference_id"]:
        raise ValueError("Pricing reference changed")
    payload={"version":1,"approval_id":approval,"project_code":code,"job":job,
             "reference_id":reference["reference_id"],"project_name":reference["project_name"],
             "location":reference["location"],"project_type":reference["project_type"],
             "scope":reference["scope"],"variants":variants,"floor_rows":floor_rows or []}
    old=signed_get(bridge,key("reply-review",approval,"json"))
    if old and all(old.get(k)==v for k,v in payload.items()) and 0<=time.time()-old["created_at"]<=43200:
        return old
    payload.update({"review_id":uuid.uuid4().hex,"created_at":int(time.time())})
    signed_put(bridge,key("reply-review-history",payload["review_id"],"json"),payload)
    signed_put(bridge,key("reply-review",approval,"json"),payload)
    return payload

def load_review(bridge,approval,code):
    lookup=bridge.intake_receipt(approval,code)
    if not lookup:return None
    review=signed_get(bridge,key("reply-review",approval,"json"))
    if not review:return None
    ref=read_reference(bridge,approval,code,lookup["job"])
    if (review["approval_id"]!=approval or review["project_code"]!=code or review["job"]!=lookup["job"]
        or not ref or review["reference_id"]!=ref["reference_id"] or not 0<=time.time()-review["created_at"]<=43200):
        return None
    return review

def exact_draft(rows):
    lines=["| Building | Area (m²) | PT work (THB/m²) | Helix (THB/m²) | Total price (THB/m²) | Average strand weight (kg/m²) |",
           "|---|---:|---:|---:|---:|---:|"]
    for r in reply_preview(rows):
        building=" ".join(str(r["Building"]).replace("|","/").split())
        lines.append(f'| {building} | {r["Area (m²)"]:,.2f} | {r["PT work (THB/m²)"]:,.2f} | {r["Helix (THB/m²)"]:,.2f} | {r["Total price (THB/m²)"]:,.2f} | {r["Average strand weight (kg/m²)"]:,.2f} |')
    return "\n".join(lines)+"\n\nReplied by Codex with my approval."

def approve_reply(bridge,review,goal,prices,draft):
    current=load_review(bridge,review["approval_id"],review["project_code"])
    if not current or current["review_id"]!=review["review_id"]:raise ValueError("Review changed; reopen before approving")
    variant=next((v for v in current["variants"] if v["target"]==goal),None)
    if variant is None:raise ValueError("Unknown scenario")
    if any(not math.isfinite(float(p)) or float(p)<0 or round(float(p),2)!=float(p) for p in prices.values()):
        raise ValueError("Prices must be nonnegative with at most two decimals")
    rows=negotiate(variant["buildings"],prices)
    if sum(r["Profit THB"] for r in rows)<5*sum(r["Strand kg"] for r in rows)-1e-6:
        raise ValueError("Below the MakeBid minimum profit of 5 THB/kg")
    if any(r["PT work (THB/m²)"]<0 for r in reply_preview(rows)):
        raise ValueError("Total unit quote is below its helix component")
    if exact_draft(rows)!=draft:raise ValueError("Draft no longer matches chosen prices")
    receipt={"version":1,"draft_schema":2,"approval_id":review["approval_id"],"project_code":review["project_code"],
             "job":review["job"],"review_id":review["review_id"],"reference_id":review["reference_id"],
             "final_approval_id":uuid.uuid4().hex,"approved_at":int(time.time()),
             "synthetic_test":review["project_code"]=="00000","target":goal,
             "reply_rows":reply_preview(rows),"exact_draft":draft,"status":"approved_not_sent"}
    signed_put(bridge,key("final-approval-history",receipt["final_approval_id"],"json"),receipt)
    signed_put(bridge,key("final-approval",review["approval_id"],"json"),receipt)
    return receipt

def render_reply(st,bridge,approval,code):
    import pandas as pd
    st.title("Final approval · Project "+(code if CODE.fullmatch(code) else "—"))
    if not JOB.fullmatch(approval) or not CODE.fullmatch(code):
        st.error("Invalid approval link.");return
    try:
        review=load_review(bridge,approval,code)
    except Exception:
        st.error("Could not retrieve this review. Reopen the verified request.");return
    if not review:
        st.info("No current proposal is ready. Complete input approval and run the estimate first.")
        return
    st.subheader(review["project_name"])
    st.caption(f'{review["location"]} · {review["project_type"]} · {review["scope"]}')
    if code=="00000":
        st.info("PRIVATE TEST · Approval is simulated; no ClickUp message will be sent.")
    # A saved receipt is always visible, even if no new table row is selected.
    saved=None
    try:
        saved=signed_get(bridge,key("final-approval",approval,"json"))
        if saved and saved["review_id"]==review["review_id"] and saved["project_code"]==code:
            if saved.get("draft_schema")!=2:
                st.warning("An earlier approval uses the old quote format. Approve the revised table before submission.")
            else:
                st.success("Approval receipt verified · "+("PRIVATE TEST, no ClickUp post" if code=="00000" else "approved for verified submission"))
                st.caption("Saved receipt: "+saved["final_approval_id"]+" · "+str(saved["approved_at"]))
                with st.expander("Saved approved reply · exact text",expanded=True):
                    st.markdown(saved["exact_draft"])
    except Exception:st.warning("Approval receipt could not be checked.")
    st.subheader("Choose a private price scenario")
    st.caption("Tap a row to select that scenario. All selling rates are area-weighted averages, not floor rates.")
    scenario_frame=pd.DataFrame([{"Target THB/kg":v["target"],"PT work THB/m²":v["total"]["Base quote/m²"],
                                 "Helix THB/m²":v["total"]["Helix component/m²"],
                                 "Total THB/m²":v["total"]["Quote/m²"],"Total quotation THB":v["total"]["Bid THB"],
                                 "Profit THB":v["total"]["Profit THB"],"Profit THB/kg":v["total"]["Profit THB/kg"]}
                                for v in review["variants"]]).round(2)
    selected=st.dataframe(scenario_frame,hide_index=True,width="stretch",
                          selection_mode="single-row",on_select="rerun",key="scenario_table_"+review["review_id"])
    if not selected.selection.rows:
        st.info("Select a scenario row to review the exact proposal.")
        return
    goal=review["variants"][selected.selection.rows[0]]["target"]
    variant=next(v for v in review["variants"] if v["target"]==goal)
    st.subheader("Proposed selling rates · building average")
    prices={r["Building"]:st.number_input(f'{r["Building"]} · THB/m²',min_value=0.0,
             value=round(float(r["Quote/m²"]),2),step=5.0,format="%.2f",key=f'final_price_{review["review_id"]}_{goal}_{i}')
            for i,r in enumerate(variant["buildings"])}
    rows=negotiate(variant["buildings"],prices)
    st.dataframe(pd.DataFrame(rows)[["Building","Area m²","Base quote/m²","Helix component/m²","Quote/m²","Bid THB","Profit THB","Profit THB/kg","Change in profit THB"]].round(2),
                 hide_index=True,width="stretch")
    st.caption("Helix includes the approved rounding allowance. Base + helix equals the same total quote; no extra charge is added.")
    st.dataframe(pd.DataFrame(rows)[["Building","Base quote/kg strand","Helix component/kg strand"]].round(2),hide_index=True,width="stretch")
    total_profit=sum(r["Profit THB"] for r in rows)
    total_kg=sum(r["Strand kg"] for r in rows)
    st.metric("Private estimated project profit",f"฿{total_profit:,.2f}",f"฿{total_profit/total_kg:,.2f}/kg")
    if review.get("floor_rows"):
        st.subheader("Profit by floor · THB")
        st.caption("Computed using the current average quoted price for each building; no floor selling prices are proposed.")
        chart=pd.DataFrame(floor_profit_rows(review["floor_rows"],prices))
        st.bar_chart(chart.set_index("Floor")["Profit THB"],height=260,color="#108477")
        losses=chart.loc[chart["Profit THB"]<0,"Floor"].tolist()
        if losses:st.warning("Below cost at the average rate: "+", ".join(losses))
    else:st.caption("Rerun the latest estimate to include the private floor profit chart.")
    draft=exact_draft(rows)
    st.subheader("Exact reply for ClickUp")
    st.markdown(draft)
    if saved and saved.get("draft_schema")==2 and saved.get("review_id")==review["review_id"] and saved.get("exact_draft")!=draft:
        st.warning("Current edits are not approved. Review and approve the updated exact reply.")
    st.caption("PT work and helix are quoted separately. Building and project rates are total price divided by total area. Profit and costs stay private.")
    minimum_ok=total_profit>=5*total_kg-1e-6 and all(r["PT work (THB/m²)"]>=0 for r in reply_preview(rows))
    if not minimum_ok:st.error("Quote is below the minimum profit or helix allocation; raise the price.")
    digest=hashlib.sha256(draft.encode()).hexdigest()[:24]
    with st.form("final_approval_"+review["review_id"]+"_"+digest):
        checked=st.checkbox("I approve the exact quoted prices and reply shown above.")
        submit=st.form_submit_button("Approve simulated reply" if code=="00000" else "Approve exact ClickUp reply",type="primary",disabled=not minimum_ok)
        if submit and checked:
            try:
                approve_reply(bridge,review,goal,prices,draft)
                st.success("Simulated approval saved; no message sent." if code=="00000" else "Final approval saved; no message sent yet.")
            except ValueError as e:st.error(str(e))
            except Exception:st.error("Could not save approval. Please try again.")
        elif submit:st.warning("Check the approval box first.")
    # Show newly captured approval on the next rerun as well as immediately on submit.
