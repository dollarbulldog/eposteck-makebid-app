"""App-side handoff: sends a signed archive job only after verified approval."""
import hashlib,json,time,hmac
from protocol import key,json_bytes,exists,read_limited,token

def _signed_get(bridge,path):
    obj=json.loads(read_limited(bridge.s3,bridge.bucket,path,262144))
    sig=obj.pop("signature",None)
    if not isinstance(sig,str) or not hmac.compare_digest(sig,token(bridge.secret,obj)):
        raise ValueError("Invalid archive approval signature")
    return obj

def queue_archive(bridge,final,update_unit_txt=False):
    if final.get("project_code")!="00000" or final.get("synthetic_test") is not True:
        raise ValueError("Archive pilot is restricted to synthetic project 00000")
    if type(update_unit_txt) is not bool:raise ValueError("Explicit rate-update choice required")
    approval=final["approval_id"]
    current=_signed_get(bridge,key("final-approval",approval,"json"))
    if current!=final or final.get("draft_schema")!=4 or final.get("status")!="approved_not_sent":
        raise ValueError("Current signed final quote required")
    ref=_signed_get(bridge,key("reference",approval,"json"))
    if ref.get("job")!=final["job"] or ref["reference"]["reference_id"]!=final["reference_id"]:
        raise ValueError("Current approved pricing reference required")
    aid=hashlib.sha256((final["final_approval_id"]+"|"+str(update_unit_txt)).encode()).hexdigest()[:32]
    status=key("archive-status",aid,"json")
    if exists(bridge.s3,bridge.bucket,status):return aid
    path=key("archive-requests",aid,"json")
    # Same approval and choice create exactly one request, independent of reruns.
    if exists(bridge.s3,bridge.bucket,path):return aid
    req={"version":1,"archive_id":aid,"code":final["project_code"],"approval_id":approval,"job":final["job"],
         "reference_id":final["reference_id"],"final_approval_id":final["final_approval_id"],
         "update_unit_txt":update_unit_txt,"expires":int(time.time())+900}
    bridge.s3.put_object(Bucket=bridge.bucket,Key=path,Body=json_bytes({**req,"signature":token(bridge.secret,req)}),ContentType="application/json")
    return aid

def archive_status(bridge,aid):
    path=key("archive-status",aid,"json")
    if not exists(bridge.s3,bridge.bucket,path):return None
    result=_signed_get(bridge,path)
    if result.get("archive_id")!=aid or result.get("state")!="archived":
        raise ValueError("Unverified archive status")
    return result
