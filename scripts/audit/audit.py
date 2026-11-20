"""Full-site audit: renders key routes at mobile + desktop, collects console
errors, missing/placeholder images, empty states and entity-escaping bugs.

Usage: python scripts/audit/audit.py [base_url] [out_dir]
"""

import json
import os
import re
import sys

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8088"
OUT = sys.argv[2] if len(sys.argv) > 2 else "scripts/audit/out"

ROUTES = [
    ("home", "/"),
    ("latest", "/latest"),
    ("trending", "/trending"),
    ("artists", "/artists"),
    ("comebacks", "/comebacks"),
    ("forum", "/forum"),
    ("polls", "/polls"),
    ("videos", "/videos"),
    ("charts", "/charts"),
    ("community", "/community"),
    ("search", "/search?q=bts"),
    ("artist-bts", "/artist/bts"),
]

# Raw HTML entities that must never reach the rendered text layer.
ENTITY_RE = re.compile(r"&#\d{2,5};|&[a-z]{2,10};")
EMPTY_RE = re.compile(
    r"No matching|Nothing here|No results|No articles|not found|coming soon|"
    r"No schedules|No posts|No videos|No polls|empty",
    re.I,
)

PROBE = r"""
() => {
  const imgs = Array.from(document.images);
  const bad = imgs.filter(i => !i.complete || i.naturalWidth === 0)
                  .map(i => i.currentSrc || i.src);
  // text nodes only (skip script/style) so we detect entities the user can see
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let text = [];
  while (walker.nextNode()) {
    const p = walker.currentNode.parentElement;
    if (!p) continue;
    const tag = p.tagName;
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') continue;
    const v = walker.currentNode.nodeValue.trim();
    if (v) text.push(v);
  }
  const de = document.documentElement;
  return {
    imgCount: imgs.length,
    brokenImgs: bad.slice(0, 12),
    imgSrcs: imgs.map(i => i.currentSrc || i.src).slice(0, 40),
    text: text.join(' \u241F '),
    scrollW: de.scrollWidth,
    clientW: de.clientWidth,
    title: document.title,
    h1: (document.querySelector('h1') || {}).textContent || '',
    linkCount: document.querySelectorAll('a[href]').length,
    btnCount: document.querySelectorAll('button').length,
  };
}
"""

DEVICES = {
    "mobile": dict(
        viewport={"width": 390, "height": 844},
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
        user_agent=(
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
            "Mobile/15E148 Safari/604.1"
        ),
    ),
    "desktop": dict(viewport={"width": 1440, "height": 900}, device_scale_factor=1),
}

IGNORE = ("favicon", "manifest", "sw.js", "workbox", "adsbygoogle", "googletag")


def audit_device(p, dev, opts, report):
    browser = p.chromium.launch(args=["--disable-dev-shm-usage", "--no-sandbox"])
    ctx = browser.new_context(**opts)
    # dismiss the consent gate so it never masks content in shots
    ctx.add_init_script(
        "try{localStorage.setItem('kpopblog.consent.v1',"
        "JSON.stringify({analytics:true,personalization:true,advertising:true,"
        "decidedAt:new Date().toISOString()}));}catch(e){}"
    )
    for name, path in ROUTES:
        key = f"{dev}:{name}"
        errs = []
        page = ctx.new_page()
        page.on("console", lambda m, e=errs: e.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda x, e=errs: e.append("PAGEERROR: " + str(x)))
        try:
            page.goto(BASE + path, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            d = page.evaluate(PROBE)
            page.screenshot(path=f"{OUT}/{dev}-{name}.png", full_page=False)
        except Exception as exc:  # noqa: BLE001
            report[key] = {"error": str(exc)[:200]}
            print(f"  {key}: LOAD FAIL", flush=True)
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass
            continue

        text = d.pop("text", "")
        ents = sorted(set(ENTITY_RE.findall(text)))
        empties = sorted(set(m.group(0) for m in EMPTY_RE.finditer(text)))
        real = [s for s in d["imgSrcs"] if s and not s.startswith("data:") and "icon-" not in s]
        placeholders = [s for s in real if "kpopblog-seed" in s]
        d.update(
            entities=ents,
            emptyStates=empties,
            realImgs=len(real),
            placeholderImgs=len(placeholders),
            overflowX=d["scrollW"] > d["clientW"] + 2,
            consoleErrors=[e for e in errs if not any(i in e.lower() for i in IGNORE)][:6],
            textLen=len(text),
        )
        d.pop("imgSrcs", None)
        report[key] = d
        print(f"  {key}: ok imgs={d['realImgs']} plc={d['placeholderImgs']}", flush=True)
        try:
            page.close()
        except Exception:  # noqa: BLE001
            pass
    ctx.close()
    browser.close()


def run():
    os.makedirs(OUT, exist_ok=True)
    report = {}
    with sync_playwright() as p:
        for dev, opts in DEVICES.items():
            print(f"[{dev}]", flush=True)
            try:
                audit_device(p, dev, opts, report)
            except Exception as exc:  # noqa: BLE001
                print(f"  device {dev} aborted: {exc}"[:200], flush=True)

    with open(f"{OUT}/report.json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)

    print(f"\n{'ROUTE':<24}{'imgs':>5}{'plc':>5}{'brk':>5}{'ovf':>5}{'err':>5}  issues")
    print("-" * 96)
    fails = 0
    for k, v in report.items():
        if "error" in v:
            print(f"{k:<24}  LOAD FAIL: {v['error'][:60]}")
            fails += 1
            continue
        issues = []
        if v["entities"]:
            issues.append("ENTITIES " + ",".join(v["entities"][:4]))
        if v["emptyStates"]:
            issues.append("EMPTY " + ",".join(v["emptyStates"][:3]))
        if v["brokenImgs"]:
            issues.append("BROKEN_IMG")
        if v["overflowX"]:
            issues.append(f"OVERFLOW {v['scrollW']}>{v['clientW']}")
        if v["consoleErrors"]:
            issues.append("JSERR " + v["consoleErrors"][0][:50])
        if v["realImgs"] == 0:
            issues.append("NO_IMAGES")
        if issues:
            fails += 1
        print(
            f"{k:<24}{v['realImgs']:>5}{v['placeholderImgs']:>5}"
            f"{len(v['brokenImgs']):>5}{int(v['overflowX']):>5}"
            f"{len(v['consoleErrors']):>5}  {'; '.join(issues)}"
        )
    print("-" * 96)
    print(f"routes with issues: {fails}/{len(report)}")


if __name__ == "__main__":
    run()
