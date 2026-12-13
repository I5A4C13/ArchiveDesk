"""Move only this tool's legacy completion records out of work folders."""
import os
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
from batch_core import MARK, STATE, TMP, move_record


def organize(root):
    moved = 0
    errors = []
    for folder, dirs, files in os.walk(root, onerror=lambda e: errors.append(str(e.filename))):
        path = Path(folder)
        dirs[:] = [d for d in dirs if d.casefold() != STATE and not d.startswith(TMP)
                   and not (path/d).is_symlink() and not (path/d).is_junction()]
        if MARK in files:
            try:
                move_record(path)
                moved += 1
            except Exception as e:
                errors.append(f"{path} ({type(e).__name__})")
            dirs.clear()
    return moved, errors


if __name__ == "__main__":
    win = tk.Tk()
    win.withdraw()
    folder = filedialog.askdirectory(title="Select the parent folder of the extracted archives")
    if folder:
        moved, errors = organize(Path(folder))
        for error in errors:
            print(error)
        messagebox.showinfo("Finished organizing", f"Moved {moved} completion records. Errors: {len(errors)}.")
    win.destroy()
