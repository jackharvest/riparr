"""Write the version resource PyInstaller puts in the Windows .exe.

What Explorer shows under Properties > Details, what UAC and Task Manager call the
program, and one of the first things an antivirus looks for in an unsigned download.

    python version-resource.py <out.txt>
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "..", "..", "tools", "preparer", "bridge.py"),
          encoding="utf-8") as f:
    version = re.search(r'^VERSION = "([\d.]+)"', f.read(), re.M).group(1)
numbers = tuple(([int(n) for n in version.split(".")] + [0] * 4)[:4])

strings = "".join("        StringStruct(%r, %r),\n" % kv for kv in (
    ("CompanyName", "Jack Harvest"),
    ("FileDescription", "Riparr Preparer"),
    ("FileVersion", version),
    ("InternalName", "Riparr Preparer"),
    ("LegalCopyright", "Jack Harvest. GPL-3.0. https://github.com/jackharvest/riparr"),
    ("OriginalFilename", "riparr-preparer-windows-beta.exe"),
    ("ProductName", "Riparr Preparer"),
    ("ProductVersion", version),
))
with open(sys.argv[1], "w", encoding="utf-8") as f:
    f.write("""VSVersionInfo(
  ffi=FixedFileInfo(filevers=%r, prodvers=%r, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable("040904B0", [
%s    ])]),
    VarFileInfo([VarStruct("Translation", [1033, 1200])])
  ]
)
""" % (numbers, numbers, strings))
print("version resource: Riparr Preparer", version)
