"""Read-only project selection and building grouping. No network access."""
from pathlib import Path
import csv, io, re, math, os, hashlib, zipfile, json

CODE = re.compile(r"\d{5}")
BOM = re.compile(r"(\d+)-bom\.csv",re.I)
YEAR = re.compile(r"20\d{2}")
MAX_FILES=500
MAX_FILE=8*1024*1024
MAX_TOTAL=40*1024*1024

class ProjectError(ValueError): pass

def choose_project(root, code):
    root=Path(root).resolve(strict=True)
    if not CODE.fullmatch(code): raise ProjectError("Project code must be five digits")
    def candidates(parent):
        return [x for x in parent.iterdir() if not x.is_symlink() and x.is_dir() and re.match(r"^"+code+r"(?!\d)",x.name)]
    matches=candidates(root)
    for year in root.iterdir():
        if not year.is_symlink() and year.is_dir() and YEAR.fullmatch(year.name):
            matches.extend(candidates(year))
    if not matches: raise ProjectError("Project code not found")
    if len(matches)>1: raise ProjectError("Multiple folders match project code; resolve before quoting")
    return matches[0]

def load_file(path,root):
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
        raise ProjectError("Non-regular or linked file refused")
    if path.stat().st_size>MAX_FILE: raise ProjectError("File exceeds limit")
    # O_NOFOLLOW protects final component; project mount itself is read-only in Docker.
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f: data=f.read(MAX_FILE+1)
    if len(data)>MAX_FILE: raise ProjectError("File exceeds limit")
    return data

def area_map(data, name):
    rows=[r for r in csv.reader(io.StringIO(data.decode("utf-8-sig"))) if any(r)]
    if name=="area.txt":
        rows=[[v.strip() for v in re.split(r"[,;\t]|\s+",line.strip())] for line in data.decode("utf-8-sig").splitlines() if line.strip()]
        if rows and rows[0][0].lower() in {"story","storey","zone"}:
            rows=list(zip(*rows[1:]))
        elif len(rows)!=2 and rows and all(len(r)==2 for r in rows): rows=list(zip(*rows))
    if len(rows)!=2 or len(rows[0])!=len(rows[1]) or not rows[0]: raise ProjectError("Invalid area format (MakeBid expects two rows)")
    result={}
    for k,v in zip(*rows):
        try: k=int(k); v=float(v)
        except (ValueError,TypeError): raise ProjectError("Invalid story or area")
        if k<0 or k in result or not math.isfinite(v) or v<0 or v>1e10: raise ProjectError("Invalid or duplicate story/area")
        result[k]=v
    if not any(result.values()): raise ProjectError("No positive-area stories")
    return result

def collect(root,code):
    root=Path(root).resolve(strict=True)
    project=choose_project(root,code)
    datasets=[]; orphan_dirs=[]; total=0; nfiles=0
    for current,dirs,names in os.walk(project,followlinks=False):
        folder=Path(current)
        if len(folder.relative_to(project).parts)>5:
            dirs[:]=[]; continue
        dirs[:]=[d for d in dirs if not (folder/d).is_symlink()]
        relevant={}
        for name in names:
            lower=name.lower()
            if lower in ("area.csv","area.txt","unit.txt") or BOM.fullmatch(lower):
                if lower in relevant: raise ProjectError("Duplicate case-insensitive filename")
                relevant[lower]=folder/name
        ar="area.csv" if "area.csv" in relevant else "area.txt" if "area.txt" in relevant else None
        boms={k:v for k,v in relevant.items() if BOM.fullmatch(k)}
        rel=folder.relative_to(project)
        label=str(rel) if rel.parts else "Project root"
        if not ar:
            if boms: orphan_dirs.append(label)
            continue
        if not boms: raise ProjectError(f"{label}: area file has no BOM files")
        selected={ar:relevant[ar],**boms}
        # Include existing rates only from the target project (not shared root).
        unit=relevant.get("unit.txt")
        if unit is None and folder!=project:
            matches=[x for x in project.iterdir() if x.name.lower()=="unit.txt"]
            if len(matches)>1: raise ProjectError("Duplicate project rate files")
            unit=matches[0] if matches else None
        if unit is not None: selected["unit.txt"]=unit
        files={}
        for name,path in selected.items():
            data=load_file(path,root); total+=len(data); nfiles+=1
            if total>MAX_TOTAL or nfiles>MAX_FILES: raise ProjectError("Project bundle exceeds limits")
            files[name]=data
        areas=area_map(files[ar],ar)
        ids=[int(BOM.fullmatch(n).group(1)) for n in boms]
        if len(set(ids))!=len(ids): raise ProjectError(f"{label}: duplicate floor BOM")
        missing=sorted(k for k,v in areas.items() if v>0 and k not in ids)
        extra=sorted(set(ids)-set(areas))
        if missing or extra: raise ProjectError(f"{label}: missing floors {missing}; unmatched floors {extra}")
        datasets.append((folder,label,files,areas))
    if orphan_dirs: raise ProjectError("BOM folders without an area file: "+", ".join(orphan_dirs))
    if not datasets: raise ProjectError("No building with area and BOM data")
    for a,*_ in datasets:
        for b,*_ in datasets:
            if a!=b and b.is_relative_to(a):
                raise ProjectError("Overlapping root/building area sets; select scope before quoting")
    # Stable dataset IDs prevent filename collisions across buildings.
    manifest={"version":1,"project_code":code,"project_name":project.name,"buildings":[]}
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:
        for i,(_,label,files,areas) in enumerate(sorted(datasets,key=lambda x:x[1]),1):
            key=f"building_{i:03d}"
            manifest["buildings"].append({"id":key,"name":label,"area_m2":sum(areas.values()),"stories":sorted(areas),"files":{n:hashlib.sha256(b).hexdigest() for n,b in files.items()}})
            for n,b in files.items(): z.writestr(f"{key}/{n}",b)
        z.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False))
    return out.getvalue(),manifest

def decode_bundle(data,expected_code):
    """No extraction onto disk; require declared paths and checksums."""
    if len(data)>MAX_TOTAL+1024*1024: raise ProjectError("Bundle too large")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if len(z.infolist())>MAX_FILES+1 or sum(x.file_size for x in z.infolist())>MAX_TOTAL+1024*1024:
            raise ProjectError("Oversized bundle")
        if len(z.namelist())!=len(set(z.namelist())): raise ProjectError("Duplicate archive member")
        m=json.loads(z.read("manifest.json"))
        if m.get("version")!=1 or m.get("project_code")!=expected_code: raise ProjectError("Wrong project bundle")
        results={}
        expected={"manifest.json"}
        for b in m["buildings"]:
            key=b["id"]
            if not re.fullmatch(r"building_\d{3}",key) or key in results: raise ProjectError("Invalid building ID")
            files={}
            for n,h in b["files"].items():
                if n not in ("area.csv","area.txt","unit.txt") and not BOM.fullmatch(n): raise ProjectError("Unexpected file")
                member=f"{key}/{n}"; expected.add(member); raw=z.read(member)
                if len(raw)>MAX_FILE or hashlib.sha256(raw).hexdigest()!=h: raise ProjectError("File integrity check failed")
                files[n]=raw
            results[key]=files
        if not results or set(z.namelist())!=expected: raise ProjectError("Unexpected archive member")
        return m,results
