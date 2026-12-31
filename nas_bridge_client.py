"""Use from owner-authenticated MakeBid Streamlit app; no public API."""
import hashlib,json
from protocol import new_request,key,json_bytes,exists,read_limited,r2_client,HEALTH_KEY,verify_health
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
