"""Use from owner-authenticated MakeBid Streamlit app; no public API."""
import hashlib,json,hmac,time,math
from protocol import new_request,key,json_bytes,exists,read_limited,r2_client,HEALTH_KEY,verify_health,JOB,CODE,token
from project_files import decode_bundle,MAX_TOTAL

class NASBridge:
    def __init__(self,config,s3=None):
        self.bucket=config["R2_BUCKET"]; self.secret=config["BRIDGE_SECRET"]
        if len(self.secret)<32: raise ValueError("Bridge secret too short")
        self.s3=s3 or r2_client(config)
    def healthy(self):
        if not exists(self.s3,self.bucket,HEALTH_KEY): return False
        value=json.loads(read_limited(self.s3,self.bucket,HEALTH_KEY,1024))
        return verify_health(value,self.secret)
    def request(self,code):
        job=new_request(code,self.secret)
        self.s3.put_object(Bucket=self.bucket,Key=key("requests",job["job"],"json"),Body=json_bytes(job),ContentType="application/json")
        return job["job"]
    def submit_intake(self,approval_id,intake):
        if not JOB.fullmatch(approval_id): raise ValueError("Invalid approval reference")
        intake=validate_intake(intake)
        job=self.request(intake["code"])
        payload={"version":1,"approval_id":approval_id,"job":job,"approved_at":int(time.time()),"intake":intake}
        receipt={**payload,"signature":token(self.secret,payload)}
        self.s3.put_object(Bucket=self.bucket,Key=key("intake-history",job,"json"),Body=json_bytes(receipt),ContentType="application/json")
        self.s3.put_object(Bucket=self.bucket,Key=key("intake",approval_id,"json"),Body=json_bytes(receipt),ContentType="application/json")
        return receipt
    def intake_receipt(self,approval_id,expected_code):
        if not JOB.fullmatch(approval_id) or not CODE.fullmatch(expected_code):
            raise ValueError("Invalid approval reference")
        path=key("intake",approval_id,"json")
        if not exists(self.s3,self.bucket,path): return None
        record=json.loads(read_limited(self.s3,self.bucket,path,16384))
        fields={"version","approval_id","job","approved_at","intake","signature"}
        if not isinstance(record,dict) or set(record)!=fields: raise ValueError("Malformed approval")
        unsigned={k:v for k,v in record.items() if k!="signature"}
        if (record["version"]!=1 or record["approval_id"]!=approval_id
            or not isinstance(record["job"],str) or not JOB.fullmatch(record["job"])
            or type(record["approved_at"]) is not int or not -10<=time.time()-record["approved_at"]<=43200
            or not isinstance(record["signature"],str) or not hmac.compare_digest(record["signature"],token(self.secret,unsigned))):
            raise ValueError("Invalid or expired approval")
        if validate_intake(record["intake"])["code"]!=expected_code: raise ValueError("Approval project mismatch")
        return record
    def result(self,job,code):
        status=key("status",job,"json")
        if not exists(self.s3,self.bucket,status):return None
        status=json.loads(read_limited(self.s3,self.bucket,status,65536))
        if status["code"]!=code:raise ValueError("Wrong result project")
        if status["state"]=="error":raise ValueError(status["message"])
        if status["state"]!="ready":raise ValueError("Unknown status")
        data=read_limited(self.s3,self.bucket,key("results",job,"zip"),MAX_TOTAL+1024*1024)
        if len(data)!=status["size"] or hashlib.sha256(data).hexdigest()!=status["sha256"]:raise ValueError("Bundle checksum failed")
        return decode_bundle(data,code)

def validate_intake(intake):
    keys={"code","location","project_type","scope","targets","rates_basis"}
    if not isinstance(intake,dict) or set(intake)!=keys: raise ValueError("Invalid input fields")
    if not isinstance(intake["code"],str) or not CODE.fullmatch(intake["code"]): raise ValueError("Invalid project code")
    if not isinstance(intake["location"],str) or not 1<=len(intake["location"])<=100 or any(ord(x)<32 for x in intake["location"]): raise ValueError("Invalid location")
    if intake["project_type"] not in {"Bidding (ประมูล)","Construction (ก่อสร้าง)"}: raise ValueError("Invalid project type")
    if intake["scope"] not in {"All work","Supply only","Hardware only"}: raise ValueError("Invalid scope")
    if intake["rates_basis"] not in {"Use project/saved rates for review","Review and enter revised rates"}: raise ValueError("Invalid unit price basis")
    targets=intake["targets"]
    if not isinstance(targets,list) or not 1<=len(targets)<=8 or any(type(t) not in (int,float) or not math.isfinite(t) or not 5<=t<=1000 for t in targets) or len(set(targets))!=len(targets): raise ValueError("Invalid profit targets")
    return dict(intake)
