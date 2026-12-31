"""Approved cost-basis archive. No profit, bid price or credentials."""
import hashlib, hmac, json, math, re, time, uuid
from datetime import datetime, timezone, timedelta
from protocol import token, key, json_bytes, read_limited, exists, JOB, CODE

ICT = timezone(timedelta(hours=7))
TRANSPORT_FIELDS = ("Freight source","Diesel source","Diesel basis","Today's diesel THB/L",
                    "Today's diesel source","Checked ICT","Excel form base THB/L","Diesel THB/L",
                    "Diesel ratio","Adjustment","Multiplier","6-wheel rate","10-wheel rate",
                    "6-wheel trips","10-wheel trips","Adjusted freight THB","Base freight THB",
                    "Combined shipment","Maximum zones","Manual trips","Savings THB","Helix rounding uplift THB/m²","Grouping by building","Freight by building","Freight by floor","Labor basis","Labor source","Labor schedule","Grouting basis","Additional grout THB/kg","Labor by floor","Labor total THB")

def make_reference(code, name, intake, unit_data, source_hash, origin, buildings, transport):
    if not CODE.fullmatch(code): raise ValueError("Invalid project code")
    if intake["code"] != code: raise ValueError("Wrong project")
    prices = unit_data.decode("utf-8").strip().splitlines()
    if len(prices) != 25 or any(not math.isfinite(float(v)) or float(v)<0 for v in prices):
        raise ValueError("Expected 25 nonnegative finite unit prices")
    now = datetime.now(ICT)
    record = {
        "version":1, "reference_id":uuid.uuid4().hex, "approved_at_ict":now.isoformat(timespec="seconds"),
        "project_code":code, "project_name":name, "location":intake["location"],
        "project_type":intake["project_type"], "scope":intake["scope"], "buildings":sorted(set(buildings)),
        "source_unit_sha256":source_hash, "source_basis":origin,
        "unit_txt":"\n".join(prices)+"\n",
        "freight_and_fuel":{k:transport[k] for k in TRANSPORT_FIELDS if k in transport}
    }
    return record

def filename(record):
    stamp=datetime.fromisoformat(record["approved_at_ict"]).strftime("%Y%m%d_%H%M%S")
    if not CODE.fullmatch(record["project_code"]) or not JOB.fullmatch(record["reference_id"]):
        raise ValueError("Invalid reference identity")
    return f'MakeBid_Reference_{record["project_code"]}_{stamp}_{record["reference_id"][:8]}.json'

def save_reference(bridge, approval, code, job, record):
    receipt=bridge.intake_receipt(approval,code)
    if not receipt or receipt["job"]!=job or record["project_code"]!=code:
        raise ValueError("Pricing reference must match the approved project lookup")
    payload={"version":1,"approval_id":approval,"job":job,"reference":record}
    signed={**payload,"signature":token(bridge.secret,payload)}
    body=json_bytes(signed)
    # A versioned archive and latest request receipt; R2 is only a temporary transfer queue.
    bridge.s3.put_object(Bucket=bridge.bucket,Key=key("reference-history",record["reference_id"],"json"),Body=body,ContentType="application/json")
    bridge.s3.put_object(Bucket=bridge.bucket,Key=key("reference",approval,"json"),Body=body,ContentType="application/json")

def read_reference(bridge, approval, code, job):
    path=key("reference",approval,"json")
    if not exists(bridge.s3,bridge.bucket,path):return None
    data=json.loads(read_limited(bridge.s3,bridge.bucket,path,262144))
    if set(data)!={"version","approval_id","job","reference","signature"}:raise ValueError("Malformed approved reference")
    unsigned={k:v for k,v in data.items() if k!="signature"}
    if not hmac.compare_digest(data["signature"],token(bridge.secret,unsigned)):
        raise ValueError("Invalid approved reference signature")
    if data["version"]!=1 or data["approval_id"]!=approval or data["job"]!=job or data["reference"]["project_code"]!=code:
        return None
    return data["reference"]

def reference_bytes(record):
    return json.dumps(record,ensure_ascii=False,indent=2,allow_nan=False).encode("utf-8")+b"\n"
