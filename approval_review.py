"""Owner-only, request-linked final quote review. Never sends to ClickUp."""
import hashlib, hmac, json, math, time, uuid
from urllib.parse import urlencode
from protocol import key, json_bytes, exists, read_limited, token, JOB, CODE
from pricing_reference import read_reference
from pricing_scenarios import reply_preview, floor_profit_rows, select_building_rows, compact_reply_rows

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
             "scope":reference["scope"],"pricing_method":"GD_BUILDING_SPLIT","variants":variants,"floor_rows":floor_rows or []}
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
        or review.get("pricing_method")!="GD_BUILDING_SPLIT" or not ref or review["reference_id"]!=ref["reference_id"] or not 0<=time.time()-review["created_at"]<=43200):
        return None
    return review

def exact_draft(rows):
    lines=["| Building | Area (m²) | PT + helix (THB/m²) | Average strand (kg/m²) |",
           "|---|---:|---:|---:|"]
    for r in compact_reply_rows(rows):
        building=" ".join(str(r["Building"]).replace("|","/").split())
        lines.append(f'| {building} | {r["Area (m²)"]:,.2f} | {r["PT + helix (THB/m²)"]} | {r["Average strand (kg/m²)"]:,.2f} |')
    return "\n".join(lines)+"\n\nReplied by Codex with my approval."

def approve_reply(bridge,review,choices,draft):
    current=load_review(bridge,review["approval_id"],review["project_code"])
    if not current or current["review_id"]!=review["review_id"]:raise ValueError("Review changed; reopen before approving")
    rows=select_building_rows(current["variants"],choices)
    if sum(r["Profit THB"] for r in rows)<5*sum(r["Strand kg"] for r in rows)-1e-6:
        raise ValueError("Below the MakeBid minimum profit of 5 THB/kg")
    if any(r["PT work (THB/m²)"]<0 for r in reply_preview(rows)):
        raise ValueError("Total unit quote is below its helix component")
    if exact_draft(rows)!=draft:raise ValueError("Draft no longer matches chosen prices")
    receipt={"version":1,"draft_schema":4,"approval_id":review["approval_id"],"project_code":review["project_code"],
             "job":review["job"],"review_id":review["review_id"],"reference_id":review["reference_id"],
             "final_approval_id":uuid.uuid4().hex,"approved_at":int(time.time()),
             "synthetic_test":review["project_code"]=="00000","targets_by_building":choices,
             "reply_rows":reply_preview(rows),"exact_draft":draft,"status":"approved_not_sent"}
    signed_put(bridge,key("final-approval-history",receipt["final_approval_id"],"json"),receipt)
    signed_put(bridge,key("final-approval",review["approval_id"],"json"),receipt)
    return receipt


def render_synthetic_archive(st,bridge,saved):
    """Pilot-only archive controls; never send a message to ClickUp."""
    from archive_client import queue_archive, archive_status
    if saved.get("project_code")!="00000" or saved.get("synthetic_test") is not True:
        return
    st.subheader("NAS archive · synthetic test only")
    st.caption("Save the approved reference and client-safe audit on NAS. BOM and area files remain read-only.")
    update_unit=st.checkbox("Update synthetic unit.txt to approved rates (backup if changed)",
                            value=False,key="archive_unit_"+saved["final_approval_id"])
    aid=hashlib.sha256((saved["final_approval_id"]+"|"+str(update_unit)).encode()).hexdigest()[:32]
    try:
        status=archive_status(bridge,aid)
        if status is not None:
            st.success("Verified NAS archive complete")
            st.caption(status["reference_file"]+" · "+status["audit_file"])
            st.dataframe(pd_archive_rows(status),hide_index=True,width="stretch")
            return
        pending=exists(bridge.s3,bridge.bucket,key("archive-requests",aid,"json"))
        if pending:
            st.info("Archive request submitted. Check again after the NAS worker has processed it.")
            st.button("Refresh NAS archive status",key="archive_refresh_"+aid)
        elif st.button("Archive approved synthetic quotation",key="archive_submit_"+aid):
            queue_archive(bridge,saved,update_unit)
            st.success("Archive requested. Refresh after about 30 seconds.")
    except Exception:
        st.error("Archive could not be verified. The quote and original source files are unchanged by this page.")

def pd_archive_rows(status):
    import pandas as pd
    return pd.DataFrame([{"Unit file":r["path"],"Status":r["status"],"Backup":r.get("backup") or "—"}
                         for r in status.get("unit_updates",[])])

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
            if saved.get("draft_schema")!=4:
                st.warning("An earlier approval uses the old quote format. Approve the revised table before submission.")
            else:
                st.success("Approval receipt verified · "+("PRIVATE TEST, no ClickUp post" if code=="00000" else "approved for verified submission"))
                st.caption("Saved receipt: "+saved["final_approval_id"]+" · "+str(saved["approved_at"]))
                with st.expander("Saved approved reply · exact text",expanded=True):
                    st.markdown(saved["exact_draft"])
                if code=="00000":
                    render_synthetic_archive(st,bridge,saved)
    except Exception:st.warning("Approval receipt could not be checked.")
    st.subheader("Choose GD profit target")
    buildings=[row["Building"] for row in review["variants"][0]["buildings"]]
    different = st.checkbox("Different profit targets by building",value=False,key="different_targets_"+review["review_id"]) if len(buildings)>1 else False
    if not different:
        st.caption("Tap a target row. GD calculates each building separately over its whole area.")
        scenario_frame=pd.DataFrame([{"Target THB/kg":v["target"],"Total quotation THB":v["total"]["Bid THB"],
                                     "Total profit THB":v["total"]["Profit THB"],"Actual profit THB/kg":v["total"]["Profit THB/kg"]}
                                    for v in review["variants"]]).round(2)
        selected=st.dataframe(scenario_frame,hide_index=True,width="stretch",
                              selection_mode="single-row",on_select="rerun",key="scenario_table_"+review["review_id"])
        if not selected.selection.rows:
            st.info("Select a GD target row to review all buildings.")
            return
        goal=review["variants"][selected.selection.rows[0]]["target"]
        choices={b:goal for b in buildings}
    else:
        st.caption("Select exactly one target row for each building. Review all together below.")
        options=[]
        for b in buildings:
            for v in review["variants"]:
                r=next(row for row in v["buildings"] if row["Building"]==b)
                compact=compact_reply_rows([r])[0]
                options.append({"Building":b,"Target THB/kg":v["target"],"PT + helix (THB/m²)":compact["PT + helix (THB/m²)"]})
        selected=st.dataframe(pd.DataFrame(options),hide_index=True,width="stretch",
                              selection_mode="multi-row",on_select="rerun",key="mixed_target_table_"+review["review_id"])
        chosen=[options[i] for i in selected.selection.rows]
        choices={r["Building"]:r["Target THB/kg"] for r in chosen}
        if len(chosen)!=len(choices):
            st.warning("Select only one target per building; deselect duplicate rows.")
            return
        if set(choices)!=set(buildings):
            st.info("Still select: "+", ".join(b for b in buildings if b not in choices))
            return
    rows=select_building_rows(review["variants"],choices)
    prices={r["Building"]:r["Quote/m²"] for r in rows}
    st.caption(f"{len(rows)} building(s) · one approval for all")
    total_profit=sum(r["Profit THB"] for r in rows)
    total_kg=sum(r["Strand kg"] for r in rows)
    st.subheader("Private profit summary")
    st.dataframe(pd.DataFrame([{"Building":r["Building"],"Target ฿/kg":choices[r["Building"]],
                               "Profit ฿":r["Profit THB"],"Actual ฿/kg":r["Profit THB/kg"]}
                              for r in rows]).round(2),hide_index=True,width="stretch",
                 column_config={"Profit ฿":st.column_config.NumberColumn(format="localized"),"Actual ฿/kg":st.column_config.NumberColumn(format="%.2f")})
    c1,c2=st.columns(2)
    c1.metric("Total project profit",f"฿{total_profit:,.2f}")
    c2.metric("Average profit / kg",f"฿{total_profit/total_kg:,.2f}")
    st.caption("Average profit = total building profit divided by total strand weight.")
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
    if saved and saved.get("draft_schema")==4 and saved.get("review_id")==review["review_id"] and saved.get("exact_draft")!=draft:
        st.warning("This scenario differs from the saved approval. Approve the newly selected proposal.")
    st.caption("Each building is proposed individually in PT + helix THB/m². Profit and costs stay private.")
    minimum_ok=total_profit>=5*total_kg-1e-6 and all(r["PT work (THB/m²)"]>=0 for r in reply_preview(rows))
    if not minimum_ok:st.error("This scenario is below the minimum profit or helix allocation. Select a higher GD target.")
    digest=hashlib.sha256(draft.encode()).hexdigest()[:24]
    with st.form("final_approval_"+review["review_id"]+"_"+digest):
        checked=st.checkbox("I approve the exact quoted prices and reply shown above.")
        submit=st.form_submit_button("Approve simulated reply" if code=="00000" else "Approve exact ClickUp reply",type="primary",disabled=not minimum_ok)
        if submit and checked:
            try:
                approve_reply(bridge,review,choices,draft)
                st.success("Simulated approval saved; no message sent." if code=="00000" else "Final approval saved; no message sent yet.")
            except ValueError as e:st.error(str(e))
            except Exception:st.error("Could not save approval. Please try again.")
        elif submit:st.warning("Check the approval box first.")
    # Show newly captured approval on the next rerun as well as immediately on submit.
