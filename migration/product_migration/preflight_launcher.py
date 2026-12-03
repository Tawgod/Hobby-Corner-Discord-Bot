"""Windows-friendly local test launcher. No server, no production writes."""
from __future__ import annotations
from datetime import datetime
import os
from pathlib import Path
import queue
import threading
import webbrowser

from preflight import generate_report


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    win = tk.Tk()
    win.title("Hobby Corner | RMS Migration Preflight TEST")
    win.geometry("750x495")
    win.minsize(650, 470)
    panel = ttk.Frame(win, padding=18)
    panel.pack(fill="both", expand=True)
    panel.columnconfigure(1, weight=1)
    csv_path = tk.StringVar()
    book_path = tk.StringVar()
    output_dir = tk.StringVar(value=str(Path.home() / "Documents" / "Hobby Corner Preflight"))
    history = tk.BooleanVar(value=True)
    live = tk.BooleanVar(value=False)
    domain = tk.StringVar(value=os.environ.get("LIGHTSPEED_DOMAIN", ""))
    token = tk.StringVar()
    status = tk.StringVar(value="Choose your last Colab CSV and current mapping workbook.")
    events = queue.Queue()
    ttk.Label(panel, text="Migration Preflight — Test", font=("Segoe UI", 18, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
    ttk.Label(panel, text="Private, local review. Does not change Lightspeed, Sheets or RMS.", wraplength=680).grid(row=1,column=0,columnspan=3,sticky="w",pady=(3,18))
    def pick(row, label, var, types=None):
        ttk.Label(panel,text=label).grid(row=row,column=0,sticky="w",pady=5)
        ttk.Entry(panel,textvariable=var).grid(row=row,column=1,sticky="ew",padx=8)
        def browse():
            selected = filedialog.askopenfilename(filetypes=types) if types else filedialog.askdirectory()
            if selected: var.set(selected)
        ttk.Button(panel,text="Browse…",command=browse).grid(row=row,column=2)
    pick(2,"Product CSV",csv_path,[("CSV files","*.csv"),("All files","*.*")])
    pick(3,"LS: importer workbook",book_path,[("Excel workbook","*.xlsx"),("All files","*.*")])
    pick(4,"Save reports to",output_dir)
    ttk.Checkbutton(panel,text="Historical test — allow older CSV or missing manifest (test only)",variable=history).grid(row=5,column=0,columnspan=3,sticky="w",pady=(12,4))
    ttk.Checkbutton(panel,text="Verify current Lightspeed references (optional, GET only)",variable=live).grid(row=6,column=0,columnspan=3,sticky="w",pady=4)
    ttk.Label(panel,text="Store prefix / domain").grid(row=7,column=0,sticky="w")
    domain_entry=ttk.Entry(panel,textvariable=domain);domain_entry.grid(row=7,column=1,columnspan=2,sticky="ew",padx=8,pady=4)
    ttk.Label(panel,text="API token (not saved)").grid(row=8,column=0,sticky="w")
    token_entry=ttk.Entry(panel,textvariable=token,show="*");token_entry.grid(row=8,column=1,columnspan=2,sticky="ew",padx=8,pady=4)
    def sync():
        state="normal" if live.get() else "disabled"
        domain_entry.configure(state=state);token_entry.configure(state=state)
    live.trace_add("write",lambda *_:sync());sync()
    progress=ttk.Progressbar(panel,mode="indeterminate")
    progress.grid(row=10,column=0,columnspan=3,sticky="ew",pady=(10,5))
    ttk.Label(panel,textvariable=status,wraplength=680).grid(row=11,column=0,columnspan=3,sticky="w")
    running=False
    def start():
        nonlocal running
        if running:return
        src,book,folder=csv_path.get().strip(),book_path.get().strip(),output_dir.get().strip()
        if not Path(src).is_file() or not Path(book).is_file() or not folder:
            messagebox.showerror("Select files","Choose the CSV, workbook and report folder.");return
        use_live,old=live.get(),history.get()
        host,secret=domain.get().strip(),token.get() or os.environ.get("LIGHTSPEED_TOKEN","")
        if use_live and (not host or not secret):
            messagebox.showerror("Lightspeed references","Enter store domain and authorized token, or disable live verification.");return
        token.set("")
        running=True;scan_button.configure(state="disabled");progress.start(12)
        status.set("Starting scan…")
        def worker():
            try:
                directory=Path(folder);directory.mkdir(parents=True,exist_ok=True)
                out=directory/("RMS-preflight-"+datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".html")
                result=generate_report(src,book,out,historical_test=old,live=use_live,domain=host,token=secret,progress=lambda msg:events.put(("progress",msg)))
                issues=sum(g["state"]=="NEEDS_REVIEW" and g["candidate_count"]>0 for g in result["groups"])
                events.put(("done",(str(out),result["products"],issues)))
            except Exception as exc:
                # Never display token or raw provider response in a GUI error.
                text=str(exc).replace(secret,"[redacted]") if secret else str(exc)
                events.put(("error",text[:1200]))
        threading.Thread(target=worker,daemon=True).start()
    def poll():
        nonlocal running
        try:
            while True:
                kind,value=events.get_nowait()
                if kind=="progress":status.set(value);continue
                running=False;progress.stop();scan_button.configure(state="normal")
                if kind=="done":
                    path,products,issues=value
                    status.set(f"Scanned {products:,} products; {issues:,} review groups. Report: {path}")
                    if not webbrowser.open(Path(path).resolve().as_uri()):
                        messagebox.showinfo("Report ready",path)
                else:
                    status.set("Scan stopped; no changes made.")
                    messagebox.showerror("Preflight could not finish",value)
        except queue.Empty:pass
        win.after(120,poll)
    scan_button=ttk.Button(panel,text="Scan and open review",command=start)
    scan_button.grid(row=9,column=0,columnspan=3,sticky="ew",pady=(14,0))
    def close():
        if running and not messagebox.askyesno("Stop scan?","Closing stops this read-only scan. Continue?"):return
        win.destroy()
    win.protocol("WM_DELETE_WINDOW",close)
    win.after(120,poll);win.mainloop()


if __name__=="__main__":
    main()
