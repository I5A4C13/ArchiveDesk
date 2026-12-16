import json
import logging
import os
import queue
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk, messagebox
from tkinter.scrolledtext import ScrolledText

from batch_core import catalog, jobs, process, Problem
from zip_audit import audit

REPORTS = Path(__file__).resolve().parent / "Reports"

logging.getLogger("pdfminer").disabled = True
logging.getLogger("pdfminer").addHandler(logging.NullHandler())
logging.getLogger("pdfminer").propagate = False


class App:
    def __init__(self, win):
        self.win=win
        win.title("ArchiveDesk 1.1.0")
        win.minsize(790, 520)
        style = ttk.Style(win)
        style.configure("TButton", padding=(12, 5))
        style.configure("TLabel", font=("Segoe UI", 10))
        win.configure(padx=18, pady=16)
        win.columnconfigure(1,weight=1)
        self.paths=[]
        for i,label in enumerate(("Password lists","Archive folder","Output (optional)","7-Zip executable")):
            ttk.Label(win,text=label).grid(row=i,column=0,sticky="w",padx=8)
            var=tk.StringVar(value=os.environ.get("ARCHIVEDESK_7ZIP") or str(Path(os.environ["ProgramFiles"])/"7-Zip"/"7z.exe") if i==3 else "")
            self.paths.append(var)
            ttk.Entry(win,textvariable=var,width=60).grid(row=i,column=1,sticky="ew", padx=8, pady=4)
            ttk.Button(win,text="Browse",command=lambda n=i:self.select(n)).grid(row=i,column=2)
        opts=ttk.Frame(win)
        opts.grid(row=4,columnspan=3,sticky="w",padx=8,pady=5)
        ttk.Label(opts,text="Parallel archives").pack(side="left")
        self.parallel=tk.StringVar(value="1")
        ttk.Combobox(opts,values=("1","2"),width=3,textvariable=self.parallel,state="readonly").pack(side="left")
        ttk.Label(opts,text="   Timeout per command (min)").pack(side="left")
        self.minutes=tk.StringVar(value="30")
        ttk.Entry(opts,textvariable=self.minutes,width=5).pack(side="left")
        bar=ttk.Frame(win)
        bar.grid(row=5,columnspan=3)
        for label,action in (("Read lists","keys"),("Dry run","dry"),("Extract","start"),("Retry failed","retry")):
            ttk.Button(bar,text=label,command=lambda a=action:self.start(a)).pack(side="left")
        ttk.Button(bar,text="Stop",command=lambda:self.stop.set()).pack(side="left")
        review=ttk.Frame(win)
        review.grid(row=6,columnspan=3,pady=(10,2))
        ttk.Button(review,text="Check ZIP   只检查",command=lambda:self.start("audit")).pack(side="left",padx=4)
        ttk.Button(review,text="Fill gaps   只补缺失",command=lambda:self.start("fill")).pack(side="left",padx=4)
        ttk.Button(review,text="Reports   查看报告",command=self.reports).pack(side="left",padx=4)
        self.status=tk.StringVar(value="ZIP 查漏请点击「只检查」。补缺会保留同名文件，冲突项见报告。")
        ttk.Label(win,textvariable=self.status).grid(row=7,columnspan=3,pady=6)
        self.log=ScrolledText(win,width=90,height=22,state="disabled", background="#122336", foreground="#e0eef3", font=("Consolas", 10), padx=12, pady=10, relief="flat")
        self.log.grid(row=8,columnspan=3,sticky="nsew")
        win.rowconfigure(8,weight=1)
        self.events=queue.Queue()
        self.stop=threading.Event()
        self.running=False
        self.approved=None
        self.failed=set()
        self.close_requested=False
        win.protocol("WM_DELETE_WINDOW",self.close)
        win.after(100,self.refresh)

    def reports(self):
        if REPORTS.is_dir():
            os.startfile(str(REPORTS))
        else:
            messagebox.showinfo("Reports","Run Check ZIP first. 请先执行 ZIP 检查。")

    def close(self):
        if self.running:
            self.stop.set()
            self.close_requested=True
        else:
            self.win.destroy()

    def select(self,n):
        if self.running:
            return
        p=filedialog.askopenfilename(filetypes=[("7-Zip","7z.exe")]) if n==3 else filedialog.askdirectory()
        if p:
            self.paths[n].set(p)

    def refresh(self):
        for _ in range(200):
            try:
                kind,value=self.events.get_nowait()
            except queue.Empty:
                break
            if kind=="log":
                self.log.configure(state="normal")
                self.log.insert("end",value+"\n")
                self.log.see("end")
                self.log.configure(state="disabled")
            if kind=="status":
                self.status.set(value)
            if kind=="done":
                self.running=False
                if self.close_requested:
                    self.win.destroy()
                    return
        self.win.after(100,self.refresh)

    def start(self,action):
        if self.running:
            return
        cfg=tuple(v.get().strip() for v in self.paths)
        if (cfg[0] and not Path(cfg[0]).is_dir()) or (not cfg[0] and action not in ("audit","fill")):
            return messagebox.showinfo("Folders","Choose a valid folder containing your password lists.")
        if action!="keys" and (not cfg[1] or not Path(cfg[1]).is_dir() or not Path(cfg[3]).is_file()):
            return messagebox.showinfo("Folders","Check the archive folder and the path to 7z.exe.")
        if action in ("start","retry") and cfg!=self.approved:
            return messagebox.showinfo("Dry run","Run a dry run for these folders first.")
        if action=="retry" and not self.failed:
            return messagebox.showinfo("Retry","There are no failed items to retry.")
        if action=="fill" and not messagebox.askokcancel("Fill gaps",
                "按 ZIP 内容补齐缺少的文件，包括内层 ZIP。已有文件不会被覆盖。\n\n"
                "Add missing files only. Existing files are kept.\n\n"
                "Output: "+(cfg[2] or cfg[1])):
            return
        try:
            timeout=int(self.minutes.get())*60
            if timeout<=0:
                raise ValueError()
        except ValueError:
            return messagebox.showinfo("Timeout","Enter a positive number of minutes.")
        self.running=True
        self.stop.clear()
        self.status.set("Reading password lists...")
        threading.Thread(target=self.run,args=(action,cfg,int(self.parallel.get()),timeout),daemon=True).start()

    def run(self,action,cfg,workers,timeout):
        def emit(k,v):
            self.events.put((k,v))
        def log(v):
            emit("log",v)
        try:
            keys,ids=catalog(Path(cfg[0]),log,self.stop) if cfg[0] else ({},{})
            if action=="keys":
                return
            root=Path(cfg[1]).resolve()
            output=Path(cfg[2] or cfg[1]).resolve()
            if action in ("audit","fill"):
                log("ZIP | "+("Fill gaps" if action=="fill" else "Check only")+" | "+str(root))
                audit(root,output,Path(cfg[3]),keys,ids,self.stop,timeout,
                      action=="fill",REPORTS,log,lambda msg:emit("status",msg))
                return
            if output!=root and output.is_relative_to(root):
                raise Problem("Choose a separate output folder outside the archive tree")
            tasks=jobs(root)
            if action=="dry":
                self.approved=None
                self.failed.clear()
                for p,parts,error in tasks:
                    import re
                    code=re.match(r"([0-9]{4})(?![0-9])",p.name)
                    n=len(ids.get(code[1],{})) if code else 0
                    log(f"{p.relative_to(root)} | {len(parts)} volume(s) | {n} ID candidate(s) | {error or 'Pending'}")
                log(f"Dry run: {len(tasks)} archives. Output: {output}")
                if not self.stop.is_set():
                    self.approved=cfg
                return
            if action=="retry":
                tasks=[j for j in tasks if j[0] in self.failed]
            self.failed.clear()
            output.mkdir(parents=True,exist_ok=True)
            report=output/("archive-report-"+datetime.now().strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:8]+".jsonl")
            log("Report: "+str(report))
            good=bad=0
            def one(job):
                if not self.stop.is_set():
                    log("Processing: "+str(job[0].relative_to(root)))
                try:
                    return process(job,root,output,Path(cfg[3]),keys,ids,self.stop,timeout)
                except Problem as e:
                    return str(e)
                except Exception as e:
                    return "Processing failed: "+type(e).__name__
            with report.open("x",encoding="utf-8") as f, ThreadPoolExecutor(max_workers=workers) as pool:
                futures={pool.submit(one,j):j[0] for j in tasks}
                for future in as_completed(futures):
                    p=futures[future]
                    result=future.result()
                    if result in ("Verified and skipped","Completed"):
                        good+=1
                    else:
                        bad+=1
                        self.failed.add(p)
                    relative=str(p.relative_to(root))
                    f.write(json.dumps({"archive":relative,"result":result},ensure_ascii=False)+"\n")
                    f.flush()
                    log(f"{relative} | {result}")
                    emit("status",f"Total {len(tasks)} | Completed {good} | Failed or stopped {bad} | Remaining {len(tasks)-good-bad}")
            log(f"Batch complete. Completed or verified: {good}. Failed or stopped {bad}")
        except Exception as e:
            log(str(e) if isinstance(e,Problem) else "Task failed: "+type(e).__name__)
            emit("status","Stopped or failed. See activity below.")
        finally:
            if action in ("keys","dry"):
                emit("status","See activity below.")
            emit("done",None)


if __name__=="__main__":
    win=tk.Tk()
    App(win)
    win.mainloop()
