"""python tools/make_preview.py OUT.html [data.json]
One self-contained page with the data inlined: no service worker, no manifest, no network, no storage needed."""
import base64
import json
import re
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent


def build(data_path=APP / "sample" / "data.json"):
    page = (APP / "site" / "index.html").read_text(encoding="utf-8")
    page = re.sub(r"<!--PWA-->.*?<!--/PWA-->\n?", "", page, flags=re.S)
    font = base64.b64encode((APP / "site" / "font.woff2").read_bytes()).decode()
    page = page.replace("url(font.woff2)", f"url(data:font/woff2;base64,{font})")
    data = json.loads(Path(data_path).read_text(encoding="utf-8"))
    # "<" never appears raw inside the script, so no text in the data can close it
    inline = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    return page.replace('<script>\n"use strict";', f'<script>window.__DATA__={inline};</script>\n<script>\n"use strict";', 1)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    out = Path(sys.argv[1])
    out.write_text(build(*sys.argv[2:]), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")
