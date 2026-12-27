import hashlib
import os
import sys
import zipfile

apk = sys.argv[1]
print("apk:", apk, "size:", os.path.getsize(apk), "mtime:", os.path.getmtime(apk))
print("sha256:", hashlib.sha256(open(apk, "rb").read()).hexdigest())
with zipfile.ZipFile(apk) as z:
    for i in z.infolist():
        print(f"  {i.filename!r}  raw={i.file_size}  comp={i.compress_size}  method={i.compress_type}")
    names = z.namelist()
    for n in names:
        if "llama-server" in n:
            data = z.read(n)
            print("lib entry:", repr(n), "size:", len(data), "magic:", data[:4].hex(), "sha256:", hashlib.sha256(data).hexdigest())
        if n.endswith("app.js"):
            data = z.read(n)
            print("app.js entry:", repr(n), "size:", len(data), "first bytes:", data[:20])
