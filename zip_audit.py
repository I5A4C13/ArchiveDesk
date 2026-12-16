"""Check ordinary ZIPs without trusting completion records. Windows only."""
import csv
import hashlib
import json
import os
import shutil
import tempfile
import threading
import uuid
import zipfile
from collections import Counter, deque
from datetime import datetime
from pathlib import Path

from batch_core import MARK, STATE, TMP, Problem, check, command, digest, inspect_archive, record, safe


def linked(p):
    return p.is_symlink() or p.is_junction()


def scan(root, stop):
    def fail(e):
        raise Problem("Cannot read directory: " + str(e.filename))
    for parent, dirs, files in os.walk(root, onerror=fail):
        check(stop)
        d = Path(parent)
        dirs[:] = sorted(n for n in dirs if not n.casefold().startswith(TMP)
                         and n.casefold() != STATE and not linked(d/n))
        for n in sorted(files):
            if n.lower().endswith((".zip", ".zip.001")):
                yield d/n


def guard(base, dest):
    cur = base
    for part in dest.relative_to(base).parts:
        cur = cur/part
        if linked(cur):
            raise Problem("Skipped link or junction: " + str(cur))
        if cur != dest and cur.exists() and not cur.is_dir():
            raise Problem("Folder blocked by a file: " + str(cur))
    if not dest.resolve().is_relative_to(base):
        raise Problem("Unsafe output location")


def previous_destination(archive, dest, output, stop):
    """Recognize v1's numbered output by matching the input hash, not just the name."""
    guard(output,dest)
    signature = None
    for i in range(1,1001):
        alt = dest.with_name(f"{dest.name} (extracted {i})")
        if not alt.exists() and not record(alt).is_file():
            break
        if not alt.is_dir() or linked(alt):
            continue
        marker = alt/MARK if (alt/MARK).is_file() else record(alt)
        if not marker.is_file() or linked(marker) or linked(marker.parent):
            continue
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if signature is None:
            signature = [[archive.name, digest(archive,stop)]]
        if isinstance(data,dict) and data.get("archive")==signature:
            return alt
    return dest


def plan(dest, output, items):
    # Match the original export convention. Some other tools keep a wrapper.
    roots = {p.parts[0] for p in items}
    flat = len(roots) == 1 and all(len(p.parts)>1 or row[1] for p,row in items.items())
    entries = [(p,row) for p,row in items.items() if not row[1]]
    def paths(strip):
        mapped = []
        for rel, row in entries:
            target = dest.joinpath(*rel.parts[1:]) if strip else dest/rel
            guard(output, target)
            mapped.append((target, row))
        return mapped
    selected = paths(flat)
    if flat and dest.is_dir():
        wrapped = paths(False)
        if sum(p.is_file() for p,_ in wrapped) > sum(p.is_file() for p,_ in selected):
            selected = wrapped
    return selected


def original_hash(exe, archive, name, size, key, stop, timeout, sink=None):
    # Stream just this member. Bound memory even for multi-GB files.
    h = hashlib.sha256()
    errors = []
    count = 0
    read, write = os.pipe()
    def consume():
        nonlocal count
        try:
            with os.fdopen(read, "rb") as src:
                while data := src.read(1024*1024):
                    count += len(data)
                    if count > size:
                        raise Problem("Member larger than listed")
                    h.update(data)
                    if sink is not None:
                        sink.write(data)
        except Exception as exc:
            errors.append(exc)
    worker = threading.Thread(target=consume, daemon=True)
    worker.start()
    try:
        with os.fdopen(write, "wb") as pipe:
            rc,_,_ = command(exe, "x", ["-so","-spd","--",str(archive),name],
                             key, stop, timeout, pipe)
    finally:
        worker.join()
    if errors:
        raise errors[0]
    if rc or count != size:
        raise Problem("Cannot read member or size mismatch: " + name)
    return h.hexdigest()


def verify_one(archive, dest, output, exe, keys, ids, stop, timeout, repair, detail, add):
    if linked(archive):
        raise Problem("Skipped archive link")
    if archive.name.lower().endswith(".zip.001") or archive.with_suffix(".z01").exists():
        raise Problem("Split ZIP: use standard Extract with all volumes")
    safe(archive.stem)
    guard(output, dest)
    before = archive.stat()
    def unchanged():
        now = archive.stat()
        if (now.st_size, now.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise Problem("Archive changed during check")
    # Reject ambiguous names before sending anything to the extractor.
    with zipfile.ZipFile(archive) as z:
        names = set()
        for e in z.infolist():
            check(stop)
            name = e.orig_filename
            if e.is_dir():
                name = name[:-1]
            path = safe(name)
            if path in names or (e.external_attr >> 28) == 10:
                raise Problem("Duplicate path or link in ZIP")
            names.add(path)
        sizes = sorted(e.file_size for e in z.infolist() if not e.is_dir())
    key, items = inspect_archive(archive,exe,keys,ids,stop,timeout)
    paths = plan(dest,output,items)
    if sorted(row[2] for _,row in paths) != sizes:
        raise Problem("ZIP directories disagree")
    missing = [size for p,(_,_,size,_) in paths if not p.exists()]
    if repair and missing:
        drive = dest
        while not drive.exists():
            if drive == drive.parent:
                raise Problem("Output drive unavailable")
            drive = drive.parent
        free = shutil.disk_usage(drive).free
        if sum(missing) > free:
            raise Problem(f"Insufficient space on {drive.anchor} ({sum(missing)} bytes needed, {free} free)")
    for target,(name,_,size,_) in paths:
        check(stop)
        guard(output, target)
        if target.exists():
            expected = original_hash(exe,archive,name,size,key,stop,timeout)
            actual = digest(target,stop) if target.is_file() else ""
            state = "OK" if actual == expected else "Conflict"
        elif not repair:
            expected = actual = ""
            state = "Missing"
        else:
            target.parent.mkdir(parents=True,exist_ok=True)
            guard(output,target)
            with tempfile.TemporaryDirectory(prefix=TMP,dir=target.parent) as tmp:
                staged = Path(tmp)/"member"
                with staged.open("xb") as sink:
                    expected = original_hash(exe,archive,name,size,key,stop,timeout,sink)
                actual = digest(staged,stop)
                if actual != expected:
                    raise Problem("Staged file hash mismatch")
                check(stop)
                unchanged()
                guard(output,target)
                staged.rename(target)  # Windows rename refuses to replace a file.
            state = "Restored"
        detail(target,state,expected,actual)
        if target.suffix.lower()==".zip" and state in ("Restored","OK"):
            add(target,target.with_suffix(""))
    unchanged()


def audit(root, output, exe, keys, ids, stop, timeout, repair, reports, log, status):
    if root != output and (root.is_relative_to(output) or output.is_relative_to(root)):
        raise Problem("Choose a separate output tree, or leave Output blank")
    todo = deque()
    seen = set()
    sources = {}
    def enqueue(p,d,depth):
        if p not in seen:
            seen.add(p)
            sources[d] = p
            todo.append((p,d,depth))
    for p in scan(root,stop):
        enqueue(p,output/p.relative_to(root).with_suffix(""),0)
    if not todo:
        raise Problem("No ZIP archives found")
    reports.mkdir(parents=True,exist_ok=True)
    tag = datetime.now().strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:6]
    summary = reports/("ZIP-"+tag+".csv")
    details = reports/("Files-"+tag+".csv")
    totals = Counter()
    def write(w,*values):
        w.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in values])
    with summary.open("x",encoding="utf-8-sig",newline="") as sf, details.open("x",encoding="utf-8-sig",newline="") as df:
        sw,dw = csv.writer(sf),csv.writer(df)
        write(sw,"压缩包","输出目录","结果","一致","已补","缺失","冲突","说明")
        write(dw,"压缩包","本地文件","结果","包内 SHA-256","本地 SHA-256")
        log("Reports: "+str(summary)+" | "+details.name)
        while todo and not stop.is_set():
            p,d,depth = todo.popleft()
            counts = Counter()
            status(f"ZIP {totals['ZIP']+1}/{len(seen)}   |   {p.name[:50]}")
            def detail(target,state,expected,actual):
                counts[state] += 1
                write(dw,str(p),str(target),state,expected,actual)
                if state in ("Missing","Conflict"):
                    log(f"  {state}: {target}")
            def add(inner,folder):
                # A separate output tree may contain a copy of an inner ZIP
                # already queued from the source tree. Count it only once.
                other = sources.get(folder)
                if other and other != inner and not linked(other) and digest(other,stop) == digest(inner,stop):
                    return
                enqueue(inner,folder,depth+1)
            reason = ""
            try:
                if depth>5:
                    raise Problem("Nested ZIP limit reached (5)")
                if not linked(p):
                    d = previous_destination(p,d,output,stop)
                verify_one(p,d,output,exe,keys,ids,stop,timeout,repair,detail,add)
            except Problem as exc:
                reason = str(exc)
            except zipfile.BadZipFile:
                reason = "Damaged or unrecognized ZIP"
            except OSError as exc:
                reason = f"{exc.strerror} ({exc.filename or p})"
            except Exception as exc:
                reason = type(exc).__name__
            result = ("Stopped" if stop.is_set() else "Error" if reason else
                      "Review" if counts["Conflict"] or counts["Missing"] else
                      "Restored" if counts["Restored"] else "OK")
            totals.update(counts)
            totals["ZIP"] += 1
            if result not in ("OK","Restored"):
                totals["Review"] += 1
            write(sw,str(p),str(d),result,counts["OK"],counts["Restored"],counts["Missing"],counts["Conflict"],reason)
            sf.flush()
            df.flush()
            log(f"{result} | {p} | {dict(counts)} {reason}")
    msg = (f"ZIP {totals['ZIP']} | OK files {totals['OK']} | Restored {totals['Restored']} | "
           f"Missing {totals['Missing']} | Conflicts {totals['Conflict']} | Review ZIPs {totals['Review']}")
    if stop.is_set():
        msg = f"Stopped ({len(todo)} queued) | "+msg
    status(msg)
    log(msg)
    return totals
