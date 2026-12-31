"""Private R2 request/result objects. Keep credentials outside the repository."""
import hashlib, hmac, json, re, time, uuid
PREFIX="makebid/v1/"
JOB=re.compile(r"[0-9a-f]{32}")
CODE=re.compile(r"\d{5}")
def token(secret, payload):
    return hmac.new(secret.encode(),json.dumps(payload,sort_keys=True,separators=(",",":")).encode(),hashlib.sha256).hexdigest()
def new_request(code,secret,now=None):
    if not CODE.fullmatch(code): raise ValueError("Five-digit project code required")
    req={"version":1,"job":uuid.uuid4().hex,"code":code,"expires":int(time.time() if now is None else now)+900}
    return {**req,"signature":token(secret,req)}
def verify_request(req,secret,job,now=None):
    if not isinstance(req,dict) or set(req)!={"version","job","code","expires","signature"}: return False
    unsigned={k:v for k,v in req.items() if k!="signature"}
    now=int(time.time() if now is None else now)
    return (req["version"]==1 and isinstance(req["job"],str) and JOB.fullmatch(req["job"]) and req["job"]==job
            and isinstance(req["code"],str) and CODE.fullmatch(req["code"])
            and type(req["expires"]) is int and now<=req["expires"]<=now+900
            and isinstance(req["signature"],str) and hmac.compare_digest(req["signature"],token(secret,unsigned)))
def key(kind,job,extension):
    if not JOB.fullmatch(job): raise ValueError("Invalid job ID")
    return f"{PREFIX}{kind}/{job}.{extension}"
def json_bytes(value): return json.dumps(value,ensure_ascii=False,separators=(",",":")).encode()
def read_limited(s3,bucket,path,max_bytes):
    resp=s3.get_object(Bucket=bucket,Key=path)
    with resp["Body"] as stream:
        data=stream.read(max_bytes+1)
    if len(data)>max_bytes: raise ValueError("Object too large")
    return data
def exists(s3,bucket,path):
    try: s3.head_object(Bucket=bucket,Key=path); return True
    except Exception as e:
        if getattr(e,"response",{}).get("Error",{}).get("Code") in {"404","NotFound","NoSuchKey"}: return False
        raise
def r2_client(config):
    import boto3
    from botocore.config import Config
    endpoint=config["R2_ENDPOINT"]
    if not re.fullmatch(r"https://[a-z0-9]+\.r2\.cloudflarestorage\.com",endpoint):
        raise ValueError("Expected HTTPS Cloudflare R2 account endpoint")
    return boto3.client("s3",endpoint_url=endpoint,region_name="auto",aws_access_key_id=config["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=config["R2_SECRET_ACCESS_KEY"],config=Config(connect_timeout=5,read_timeout=30,retries={"max_attempts":3}))

HEALTH_KEY=PREFIX+"health/worker.json"
def health_payload(secret,now=None):
    data={"version":1,"state":"ready","checked_at":int(time.time() if now is None else now)}
    return {**data,"signature":token(secret,data)}
def verify_health(payload,secret,now=None,max_age=90):
    if not isinstance(payload,dict) or set(payload)!={"version","state","checked_at","signature"}: return False
    now=int(time.time() if now is None else now)
    checked=payload["checked_at"]
    unsigned={k:v for k,v in payload.items() if k!="signature"}
    return (payload["version"]==1 and payload["state"]=="ready" and type(checked) is int
            and -10 <= now-checked <= max_age and isinstance(payload["signature"],str)
            and hmac.compare_digest(payload["signature"],token(secret,unsigned)))
