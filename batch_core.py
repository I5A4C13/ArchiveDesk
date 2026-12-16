"""Local Windows archive processing. No shell and no interactive 7-Zip input."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zlib
from collections import defaultdict
from pathlib import Path, PureWindowsPath

from extract_passwords import LAParams, extract_pages, layout_lines, password, text_lines

MARK = ".batch-unpack-v1.json"
STATE = ".batch-unpack-records"
TMP = ".batch-unpack-tmp-"
EXT = {".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".cab", ".iso"}
class Problem(Exception):
    pass


def record(folder):
    key = hashlib.sha256(folder.name.casefold().encode("utf-8")).hexdigest()
    return folder.parent / STATE / (key + ".json")


def move_record(folder):
    old = folder / MARK
    target = record(folder)
    if (old.is_symlink() or folder.is_symlink() or folder.is_junction()
            or target.parent.is_symlink() or target.parent.is_junction()):
        raise Problem("The record path contains a link")
    data = json.loads(old.read_text(encoding="utf-8"))
    if not (isinstance(data, dict) and isinstance(data.get("archive"), list)
            and isinstance(data.get("files"), dict) and data["files"]
            and isinstance(data.get("dirs"), list)):
        raise Problem("Unrecognized completion record")
    target.parent.mkdir(exist_ok=True)
    old.rename(target)  # On Windows a conflicting record is preserved.


def walk(root):
    def fail(error):
        raise Problem("Cannot read folder: " + str(error.filename))
    for folder, dirs, files in os.walk(root, onerror=fail):
        parent = Path(folder)
        dirs[:] = sorted(d for d in dirs if not d.startswith(TMP)
                         and d.casefold()!=STATE and not record(parent/d).is_file()
                         and not (parent/d/MARK).exists()
                         and not (parent/d).is_junction() and not (parent/d).is_symlink())
        yield parent, sorted(files)


def catalog(root, log, stop):
    all_keys, ids = {}, defaultdict(dict)
    pdf_padding = {}
    for folder, names in walk(root):
        for name in names:
            check(stop)
            p = folder/name
            if p.suffix.lower() not in {".txt", ".pdf"}:
                continue
            records = []
            try:
                if p.suffix.lower() == ".pdf":
                    for number, page in enumerate(extract_pages(p, laparams=LAParams(boxes_flow=None, char_margin=1.5)), 1):
                        check(stop)
                        lines = list(layout_lines(page))
                        if not lines:
                            log(f"{name}, page {number}: no readable text")
                        # Associate each password with the nearest preceding ID in its column.
                        from pdfminer.layout import LTTextLine, LTContainer
                        def boxes(node):
                            if isinstance(node, LTTextLine):
                                yield node.x0, node.y1, node.get_text().removesuffix("\n")
                            elif isinstance(node, LTContainer):
                                for child in node:
                                    yield from boxes(child)
                        rows = list(boxes(page))
                        anchors = [(x,y,t.strip()) for x,y,t in rows if re.fullmatch(r"[0-9]{4}",t.strip())]
                        for x,y,t in rows:
                            v = password(t)
                            if v is not None:
                                if "\ufffd" in v or re.search(r"\(cid:\d+\)",v):
                                    raise ValueError()
                                above = [(ay-y,abs(ax-x),ident) for ax,ay,ident in anchors if ay>=y and abs(ax-x)<=60]
                                records.append((min(above)[2] if above else None,v))
                else:
                    ident = None
                    for line in text_lines(p,"utf-8"):
                        if name.lower()=="passwords.txt":
                            if line:
                                records.append((None,line))
                        elif m:=re.match(r"^(?:file name\s*[:：]\s*(\d{4})(?!\d)|([0-9]{4})$)",line.strip(),re.I):
                            ident=m[1] or m[2]
                        else:
                            v=password(line)
                            if v is not None:
                                records.append((ident,v))
                                ident=None
                for ident,v in records:
                    all_keys[v]=None
                    if ident:
                        ids[ident][v]=None
                    if p.suffix.lower() == ".pdf":
                        trimmed = v.rstrip(" \t")
                        if trimmed and trimmed != v:
                            pdf_padding[trimmed] = None
                            if ident:
                                ids[ident][trimmed] = None
                log(f"{name}: {len(records)} entries")
            except Problem:
                raise
            except Exception as e:
                log(f"Cannot read list: {name} ({type(e).__name__})")
    log(f"Loaded {len(all_keys)} unique passwords across {len(ids)} matched IDs")
    if pdf_padding:
        log("PDF layout includes trailing whitespace. Both the original and trimmed candidates will be tested.")
        all_keys.update(pdf_padding)
    return all_keys,ids


def rar_volume(path):
    """Read the main header flag, so standalone files named partN.rar stay independent."""
    try:
        with path.open("rb") as stream:
            head = stream.read(128)
        if head.startswith(b"Rar!\x1a\x07\x00") and len(head) >= 12 and head[9] == 0x73:
            return bool(int.from_bytes(head[10:12], "little") & 1)
        if head.startswith(b"Rar!\x1a\x07\x01\x00"):
            data = iter(head[12:])
            def vint():
                value = 0
                for shift in range(0, 70, 7):
                    byte = next(data)
                    value |= (byte & 127) << shift
                    if byte < 128:
                        return value
                raise ValueError()
            vint()  # Header length
            if vint() == 1:
                flags = vint()
                if flags & 1:
                    vint()
                if flags & 2:
                    vint()
                return bool(vint() & 1)
    except (OSError, StopIteration, ValueError):
        pass
    return None


def jobs(root):
    result=[]
    for parent,names in walk(root):
        groups=defaultdict(list)
        ordinary=[]
        for n in names:
            s=n.lower()
            m=re.fullmatch(r"(.+\.(?:7z|zip|rar))\.(\d{3,})",s)
            r=re.fullmatch(r"(.+)\.part(\d+)\.rar",s)
            old=re.fullmatch(r"(.+)\.([zr])(\d{2,})",s)
            if r and rar_volume(parent/n) is False:
                ordinary.append(parent/n)
            elif m or r:
                a=m or r
                groups[(a[1], "split" if m else "rar")].append((int(a[2]),parent/n))
            elif old:
                groups[(old[1],old[2])].append((int(old[3]),parent/n))
            elif Path(n).suffix.lower() in EXT:
                ordinary.append(parent/n)
        for (stem,kind),parts in groups.items():
            parts.sort()
            start=0 if kind=="r" else 1
            nums=[i for i,_ in parts]
            err="" if nums==list(range(start,start+len(nums))) else "Missing or duplicate volume"
            paths=[p for _,p in parts]
            if kind in ("r","z"):
                lead=parent/(stem+(".rar" if kind=="r" else ".zip"))
                if lead in ordinary:
                    ordinary.remove(lead)
                    paths.insert(0,lead)
                else:
                    err="Missing first volume"
            result.append((paths[0],paths,err))
        result.extend((p,[p],"") for p in ordinary)
    return sorted(result)


def check(stop):
    if stop.is_set():
        raise Problem("Stopped")


def command(exe,cmd,args,key,stop,timeout,out=None):
    check(stop)
    with subprocess.Popen([str(exe),cmd,"-p"+key,"-y","-bd","-mmt=1","-sccUTF-8",*args],
            stdin=subprocess.DEVNULL,stdout=out if out is not None else subprocess.PIPE,
            stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        deadline=time.monotonic()+timeout
        try:
            while True:
                check(stop)
                if time.monotonic()>=deadline:
                    raise Problem("Process timed out")
                try:
                    data,err=proc.communicate(timeout=.25)
                    return proc.returncode,(data or b"").decode("utf-8","replace"),err.decode("utf-8","replace")
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


def digest(path,stop):
    h=hashlib.sha256()
    with path.open("rb") as stream:
        while block:=stream.read(1<<20):
            check(stop)
            h.update(block)
    return h.hexdigest()


def safe(name):
    bits=re.split(r"[\\/]",name)
    if any(not b or b in (".","..") or b.endswith((" ",".")) or
           PureWindowsPath(b).is_reserved() or re.search(r'[<>:"|?*\x00-\x1f]',b)
           or b.casefold() in (MARK,STATE) or b.casefold().startswith(TMP) for b in bits):
        raise Problem("Unsafe or unsupported member path")
    return Path(*bits)


def members(listing):
    items={}
    for block in listing.strip("\r\n").split("\n\n"):
        fields=dict(line.split(" = ",1) for line in block.splitlines() if " = " in line)
        if "Path" not in fields or "Size" not in fields:
            raise Problem("Cannot verify archive listing")
        name=fields["Path"]
        path=safe(name)
        if path in items or any(fields.get(k) for k in ("Symbolic Link","Hard Link","Alternate Stream")):
            raise Problem("Duplicate path or linked member")
        directory=fields.get("Folder")=="+" or fields.get("Attributes","").startswith("D")
        items[path]=(name,directory,int(fields["Size"]),fields.get("CRC",""))
    if not any(not item[1] for item in items.values()):
        raise Problem("Archive contains no verifiable files")
    return items


def snapshot(folder,stop):
    return {str(p.relative_to(folder)):digest(p,stop) for p in folder.rglob("*")
            if p.is_file() and p!=folder/MARK}


def inspect_archive(p,exe,keys,ids,stop,timeout):
    code=re.match(r"([0-9]{4})(?![0-9])",p.name)
    candidates=dict.fromkeys([*ids.get(code[1] if code else "",{}),*keys])
    import secrets
    verdict="Password rejected"
    for key in candidates or [secrets.token_hex(32)]:
        rc,stdout,stderr=command(exe,"t",["--",str(p)],key,stop,timeout)
        if not rc:
            break
        msg=(stdout+stderr).lower()
        if "unexpected end" in msg or "missing volume" in msg:
            raise Problem("Truncated archive or missing volume")
        if "wrong password" in msg or "password is incorrect" in msg:
            if "data error" in msg or "crc failed" in msg:
                verdict="Password rejected (encrypted data may also be damaged)"
            continue
        if "unsupported method" in msg:
            raise Problem("Unsupported compression method")
        raise Problem("Damaged or unrecognized archive" if any(x in msg for x in ("error","cannot open")) else "7-Zip test failed")
    else:
        raise Problem(verdict if candidates else "No passwords available")
    rc,listing,_=command(exe,"l",["-slt","-ba","--",str(p)],key,stop,timeout)
    if rc:
        raise Problem("Cannot list archive")
    return key,members(listing.replace("\r\n","\n"))


def process(job,root,output,exe,keys,ids,stop,timeout):
    check(stop)
    p,parts,err=job
    if err:
        raise Problem(err)
    parent=output/p.relative_to(root).parent
    if not parent.resolve().is_relative_to(output):
        raise Problem("Output path escapes the selected folder")
    parent.mkdir(parents=True,exist_ok=True)
    original_stats=[(q.stat().st_size,q.stat().st_mtime_ns) for q in parts]
    signature=[[q.name,digest(q,stop)] for q in parts]
    # Deterministic alternatives preserve pre-existing folders and concurrent results.
    base=re.sub(r"\.(?:zip|7z|rar)\.\d+$|\.part\d+\.rar$","",p.name,flags=re.I)
    if base==p.name:
        base=p.stem
    safe(base)
    dest=parent/base
    index=0
    while dest.exists() or dest.is_symlink() or record(dest).exists():
        check(stop)
        try:
            marker = dest/MARK if (dest/MARK).is_file() else record(dest)
            info=json.loads(marker.read_text(encoding="utf-8"))
            if (not dest.is_symlink() and not dest.is_junction()
                    and info["archive"]==signature and info["files"]
                    and all((dest/safe(n)).is_file() and digest(dest/safe(n),stop)==h for n,h in info["files"].items())
                    and all((dest/safe(d)).is_dir() for d in info["dirs"])):
                if marker == dest/MARK:
                    move_record(dest)
                return "Verified and skipped"
        except (OSError,ValueError,KeyError,TypeError):
            pass
        index+=1
        dest=parent/f"{base} (extracted {index})"
    key,items=inspect_archive(p,exe,keys,ids,stop,timeout)
    needed=sum(item[2] for item in items.values() if not item[1])
    free=shutil.disk_usage(parent).free
    if needed>free:
        raise Problem(f"Insufficient space on {parent.anchor} ({needed} bytes needed, {free} free)")
    roots={x.parts[0] for x in items}
    flatten=len(roots)==1 and all(len(x.parts)>1 or item[1] for x,item in items.items())
    with tempfile.TemporaryDirectory(prefix=TMP,dir=parent) as temp:
        stage=Path(temp)/"payload"
        stage.mkdir()
        for path,(name,isdir,size,crc) in items.items():
            check(stop)
            target=stage.joinpath(*(path.parts[1:] if flatten else path.parts))
            if isdir:
                target.mkdir(parents=True,exist_ok=True)
                continue
            target.parent.mkdir(parents=True,exist_ok=True)
            # 7-Zip writes bytes to stdout only. The archive cannot choose a disk path.
            with target.open("xb") as stream:
                rc,_,_=command(exe,"x",["-so","-spd","--",str(p),name],key,stop,timeout,stream)
            if rc or target.stat().st_size!=size:
                raise Problem("Extraction error or size mismatch")
            if crc:
                value=0
                with target.open("rb") as stream:
                    while block:=stream.read(1<<20):
                        check(stop)
                        value=zlib.crc32(block,value)
                if f"{value:08X}"!=crc.upper():
                    raise Problem("File CRC mismatch")
        if original_stats!=[(q.stat().st_size,q.stat().st_mtime_ns) for q in parts]:
            raise Problem("Archive changed during processing")
        info={"archive":signature,"files":snapshot(stage,stop),
              "dirs":[str(d.relative_to(stage)) for d in stage.rglob("*") if d.is_dir()]}
        (stage/MARK).write_text(json.dumps(info,ensure_ascii=False),encoding="utf-8")
        check(stop)
        stage.rename(dest)  # Windows refuses an existing destination.
        move_record(dest)
    return "Completed"
