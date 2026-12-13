# ArchiveDesk

A local Windows app for extracting password-protected archives with 7-Zip. Match passwords from PDF or text lists to four-digit archive IDs, preview the batch, and resume verified extractions.

## Install
Install Python 3.12 for Windows (including Tcl/Tk) and the full desktop edition of 7-Zip. If you use Windows Package Manager:

```powershell
winget install -e --id Python.Python.3.12
winget install -e --id 7zip.7zip
```

Download the repository ZIP, extract it, and open PowerShell in the folder containing Batch.bat. Run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Extract a batch
1. Open **Batch.bat** and select the password list folder and archive folder. Both are scanned recursively. Leave Output blank to extract beside each archive, or select a separate folder outside the archive tree.
2. Click **Dry run**. Review the archive groups and ID candidate counts. A candidate can be the original PDF entry or its variant without trailing layout whitespace. A dry run does not test passwords.
3. Click **Extract**. ArchiveDesk tests the matching ID candidates first, then the remaining supplied passwords. Each 7-Zip command receives an explicit password, closed standard input and a timeout. Start with one worker; two are available.
4. Follow progress in the activity pane. **Stop** cancels active commands. **Retry failed** processes failed or stopped paths from the last run in this window. On a later launch, repeat Dry run and Extract to resume.

## Input formats
In a selectable-text PDF or labeled TXT, place the four-digit ID on its own line, then the optional title, then the password on a line starting with `Password:`. PDF entries can span multiple pages and use two columns. The archive filename should begin with the same ID. A plain UTF-8 file named `passwords.txt` can supply one candidate per line without IDs. Image-only PDFs need a text layer.

ZIP, 7z and RAR are supported through your local 7-Zip installation, along with common split-volume conventions. Keep all volumes together. Each archive is tested before extraction. Members are written to staging, checked for size and available CRC, then published to a new folder. The app also records SHA-256 hashes to verify completed files on later runs. Solid archives with many members may take longer.

## Local files and privacy
- Batch extraction uses local files and the local 7-Zip executable. The application does not send lists or archives over the network.
- **Run.bat** is the optional standalone password exporter. Its output is a plaintext UTF-8 passwords.txt file. Keep it in a private location.
- Reports contain archive names and outcomes. Completion records contain member names and hashes. Keep both with your local archive collection. A process inspector with sufficient access can see a password in a running 7-Zip command line.
- **Organize.bat** moves older in-folder completion records to the shared .batch-unpack-records directory. Keep these records to resume later.
- Keep private collections outside the source folder. The repository ignore file allows only the named distribution files by default.
