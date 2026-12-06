import os, sys, re, json, time, html, socket, zipfile, difflib, datetime, subprocess, urllib.parse
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import urllib3.util.connection as urllib3_cn
from curl_cffi import requests as cffi_requests
from bs4 import BeautifulSoup
import trafilatura

# 1. Force IPv4 & configure retries for Telegram API
urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
tg_session = requests.Session()
retries = Retry(
    total=5,
    backoff_factor=1.5,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET", "POST"]
)
tg_session.mount("https://", HTTPAdapter(max_retries=retries))

token = os.environ["TG_TOKEN"].strip()
target_chat = str(os.environ["TG_CHAT_ID"]).strip()
base_url = f"https://api.telegram.org/bot{token}"

resp = tg_session.get(f"{base_url}/getUpdates", params={"limit": 100}, timeout=25).json()
if not resp.get("ok"):
    print("Telegram getUpdates failed:", resp)
    sys.exit(1)

updates = resp.get("result", [])
images = []
for upd in updates:
    msg = upd.get("message") or upd.get("channel_post")
    if not msg:
        continue
    chat_id = str(msg.get("chat", {}).get("id", ""))
    if chat_id != target_chat and not upd.get("channel_post"):
        continue
    file_id = None
    file_unique_id = None
    if msg.get("photo"):
        file_id = msg["photo"][-1]["file_id"]
        file_unique_id = msg["photo"][-1]["file_unique_id"]
    elif msg.get("document") and str(msg["document"].get("mime_type", "")).startswith("image/"):
        file_id = msg["document"]["file_id"]
        file_unique_id = msg["document"]["file_unique_id"]
    if file_id:
        images.append((msg.get("date", 0), file_id, file_unique_id))

deduped = []
seen_uids = set()
for item in reversed(images):
    if item[2] not in seen_uids:
        seen_uids.add(item[2])
        deduped.append(item)
    if len(deduped) == 6:
        break

if not deduped:
    print(f"No images found for chat_id={target_chat}. Forward both Vajiram images to your bot first.")
    sys.exit(1)

hindu_targets, ie_targets = [], []
edition_date = datetime.date.today().strftime("%Y-%m-%d")
got_hindu = False
got_ie = False

for idx, (_, file_id, _) in enumerate(deduped, 1):
    if got_hindu and got_ie:
        break
    f_info = tg_session.get(f"{base_url}/getFile", params={"file_id": file_id}, timeout=25).json()
    file_path = f_info["result"]["file_path"]
    dl_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
    out_file = f"img_{idx}.jpg"
    try:
        img_bytes = tg_session.get(dl_url, timeout=30).content
        with open(out_file, "wb") as out_f:
            out_f.write(img_bytes)
    except Exception as e:
        print(f"Requests download failed ({e}), falling back to curl -4...")
        subprocess.run(["curl", "-4", "-fsSL", "--retry", "4", "--retry-delay", "2", dl_url, "-o", out_file], check=True)

    subprocess.run(["tesseract", out_file, f"ocr_{idx}", "--psm", "6"], check=True)
    with open(f"ocr_{idx}.txt", "r", encoding="utf-8", errors="ignore") as f:
        raw_text = f.read()

    header_area = raw_text[:450].upper()
    is_ie = bool(re.search(r"INDIAN\s*EXPRES|THE\s+INDIAN\s+E", header_area))

    if is_ie and got_ie:
        continue
    if not is_ie and got_hindu:
        continue

    print(f"=== Selected {'Indian Express' if is_ie else 'The Hindu'} Image (img_{idx}) ===")
    print(raw_text)

    date_match = re.search(r"(\d{1,2})\s+(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s+(20\d{2})", raw_text, re.IGNORECASE)
    if date_match:
        dt = datetime.datetime.strptime(f"{date_match.group(1)} {date_match.group(2).title()} {date_match.group(3)}", "%d %b %Y")
        edition_date = dt.strftime("%Y-%m-%d")

    flat_text = re.sub(r"\s+", " ", raw_text)
    chunks = re.split(r":\s*Page\s*\d+", flat_text, flags=re.IGNORECASE)

    targets = []
    for chunk in chunks[:-1]:
        chunk = re.split(r"[•\*\u2022¢§]|THE HINDU|INDIAN EXPRESS|(?:^|\s)e\s+(?=[A-Z0-9])", chunk, flags=re.IGNORECASE)[-1]
        cleaned = re.sub(r"^[\s\-\.\,\:\;\)\]\'\"_0-9|+=©]+", "", chunk).strip()
        cleaned = re.sub(r"^[eE]\s+(?=[A-Z0-9])", "", cleaned).strip()
        if len(cleaned) >= 6:
            targets.append(cleaned)

    if is_ie:
        ie_targets.extend(targets)
        got_ie = True
    else:
        hindu_targets.extend([t.lower() for t in targets])
        got_hindu = True

print(f"Edition Date: {edition_date} | Hindu targets: {len(hindu_targets)} | IE targets: {len(ie_targets)}")
print("IE Targets list:", ie_targets)

# 2. Patch and run Calibre's hindu.recipe
if hindu_targets:
    with open("hindu.recipe", "r", encoding="utf-8") as f:
        code = f.read()

    def inject_hindu(match):
        indent = match.group(1)
        return (
            f"{indent}title = item['articleheadline']\n"
            f"{indent}TARGETS = {repr(hindu_targets)}\n"
            f"{indent}t_clean = re.sub(r'[^a-z0-9\\s]', '', title.lower()).strip()\n"
            f"{indent}matched = any(\n"
            f"{indent}    difflib.SequenceMatcher(None, t_clean, re.sub(r'[^a-z0-9\\s]', '', tgt).strip()).ratio() > 0.72\n"
            f"{indent}    or re.sub(r'[^a-z0-9\\s]', '', tgt).strip() in t_clean\n"
            f"{indent}    for tgt in TARGETS\n"
            f"{indent})\n"
            f"{indent}if not matched:\n"
            f"{indent}    continue"
        )

    code = code.replace("import re", "import difflib\nimport re", 1)
    code, cnt = re.subn(r"^([ \t]*)title = item\['articleheadline'\]", inject_hindu, code, count=1, flags=re.MULTILINE)
    assert cnt == 1, "Could not patch hindu.recipe"
    with open("hindu.recipe", "w", encoding="utf-8") as f:
        f.write(code)

    subprocess.run([
        "ebook-convert", "hindu.recipe", "hindu.epub",
        "--recipe-specific-option", "location:delhi",
        "--recipe-specific-option", f"date:{edition_date}"
    ], check=False)

# 3. Fetch Indian Express articles via Bing News RSS + Google AMP Cache / curl_cffi / Wayback
ie_sections = {}
if ie_targets:
    os.makedirs("ie_images", exist_ok=True)
    cffi_sess = cffi_requests.Session(impersonate="chrome")
    web_sess = requests.Session()
    web_sess.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    })

    STOPWORDS = {
        "the", "a", "an", "to", "of", "in", "on", "for", "and", "or", "is", "are",
        "as", "at", "by", "from", "with", "that", "this", "it", "its", "be", "has",
        "have", "had", "not", "no", "so", "do", "we", "must", "first", "new", "says"
    }

    def norm(s):
        s = re.sub(r"\bAl\b", "AI", s)
        return re.sub(r"[^a-z0-9\s]", " ", s.lower()).strip()

    def keywords(s):
        return [w for w in norm(s).split() if len(w) >= 3 and w not in STOPWORDS]

    def find_ie_url(headline):
        kw_list = keywords(headline)
        queries = [
            f'site:indianexpress.com/article "{headline}"',
            f'site:indianexpress.com/article {" ".join(kw_list[:6])}'
        ]
        t_kw = set(kw_list)
        best_url, best_score = None, 0.0

        for q in queries:
            rss_url = f"https://www.bing.com/news/search?q={urllib.parse.quote_plus(q)}&format=rss"
            try:
                r = web_sess.get(rss_url, timeout=20)
                soup = BeautifulSoup(r.text, "xml")
                for item in soup.find_all("item")[:8]:
                    link_tag = item.find("link")
                    title_tag = item.find("title")
                    if not link_tag:
                        continue
                    raw_link = link_tag.get_text(strip=True)
                    parsed = urllib.parse.parse_qs(urllib.parse.urlparse(raw_link).query)
                    cand_url = parsed.get("url", [raw_link])[0].split("?")[0]
                    if "indianexpress.com/article/" not in cand_url:
                        continue
                    cand_title = title_tag.get_text(" ", strip=True) if title_tag else ""
                    slug = norm(re.sub(r"-\d+/?$", "", cand_url.rstrip("/").split("/")[-1]).replace("-", " "))
                    c_kw = set(keywords(f"{cand_title} {slug}"))
                    kw_score = (len(t_kw & c_kw) / len(t_kw)) if t_kw else 0.0
                    seq_score = difflib.SequenceMatcher(None, norm(headline), norm(cand_title)).ratio()
                    sc = max(kw_score, seq_score)
                    if sc > best_score:
                        best_score = sc
                        best_url = cand_url
            except Exception as e:
                print(f"Bing RSS search error for '{headline}': {e}")
            if best_score >= 0.60:
                break
        return best_url, best_score

    def parse_article_html(page_html, idx):
        if not page_html or len(page_html) < 2500 or "Request blocked" in page_html[:2000]:
            return ""
        paras = []
        extracted_xml = trafilatura.extract(page_html, output_format="xml", include_comments=False)
        if extracted_xml:
            xsoup = BeautifulSoup(extracted_xml, "xml")
            paras = [f"<p>{html.escape(p.get_text())}</p>" for p in xsoup.find_all("p") if len(p.get_text(strip=True)) > 25]

        psoup = BeautifulSoup(page_html, "lxml")
        if len(paras) < 2:
            container = (
                psoup.find("div", id="pcl-full-content")
                or psoup.find("div", class_="story_details")
                or psoup.find("article")
            )
            if container:
                paras = [f"<p>{html.escape(p.get_text(' ', strip=True))}</p>" for p in container.find_all("p") if len(p.get_text(strip=True)) > 25]

        if len(paras) < 2:
            return ""

        img_html = ""
        og_img = psoup.find("meta", property="og:image")
        if og_img and og_img.get("content"):
            try:
                ir = web_sess.get(og_img["content"], timeout=15)
                if ir.status_code == 200 and len(ir.content) > 2000:
                    ipath = os.path.abspath(f"ie_images/ie_{idx}.jpg")
                    with open(ipath, "wb") as imf:
                        imf.write(ir.content)
                    img_html = f'<p><img src="{ipath}" /></p>'
            except Exception:
                pass
        return img_html + "\n".join(paras)

    def fetch_ie_body(best_url, idx):
        stripped = best_url.replace("https://", "").rstrip("/")
        candidates = [
            f"https://indianexpress-com.cdn.ampproject.org/v/s/{stripped}/lite/?amp_js_v=0.1",
            f"https://indianexpress-com.cdn.ampproject.org/v/s/{stripped}/?amp_js_v=0.1",
            best_url,
            f"{best_url.rstrip('/')}/lite/",
        ]
        for cand in candidates:
            try:
                sess = web_sess if "cdn.ampproject.org" in cand else cffi_sess
                r = sess.get(cand, timeout=20)
                print(f"  Tried {cand} -> HTTP {r.status_code} ({len(r.text)} chars)")
                if r.status_code == 200:
                    body = parse_article_html(r.text, idx)
                    if body:
                        return body
            except Exception as e:
                print(f"  Fetch err {cand}: {e}")

        # Fallback: Wayback Machine snapshot
        try:
            wb = web_sess.get(f"https://archive.org/wayback/available?url={urllib.parse.quote(best_url)}", timeout=15).json()
            snap = wb.get("archived_snapshots", {}).get("closest", {})
            if snap.get("available") and snap.get("url"):
                wr = web_sess.get(snap["url"], timeout=25)
                body = parse_article_html(wr.text, idx)
                if body:
                    print(f"  Recovered from Wayback: {snap['url']}")
                    return body
        except Exception as e:
            print(f"  Wayback err: {e}")

        return ""

    for idx, headline in enumerate(ie_targets, 1):
        best_url, best_score = find_ie_url(headline)
        if not best_url or best_score < 0.40:
            print(f"IE Not found (best {best_score:.2f}): {headline}")
            continue

        print(f"IE Matched ({best_score:.2f}): {headline} -> {best_url}")
        body_html = fetch_ie_body(best_url, idx)
        if not body_html:
            # Keep headline + direct link in EPUB if CloudFront blocked full body extraction
            body_html = f'<p><em>Full text blocked by CloudFront on runner IP. Read online:</em> <a href="{html.escape(best_url)}">{html.escape(best_url)}</a></p>'

        sec_match = re.search(r"indianexpress\.com/article/([^/]+)/", best_url)
        sec_name = sec_match.group(1).replace("-", " ").title() if sec_match else "General"
        ie_sections.setdefault(sec_name, []).append((headline, body_html))
        time.sleep(0.5)

# 4. Merge into 3-level HTML (Newspaper -> Section -> Article) with inline images
def extract_structured_sections(epub_path, extract_dir):
    with zipfile.ZipFile(epub_path, "r") as zf:
        zf.extractall(extract_dir)

    ncx_path = None
    for root, _, files in os.walk(extract_dir):
        for fn in files:
            if fn.endswith(".ncx"):
                ncx_path = os.path.join(root, fn)
                break

    sections = []
    if ncx_path:
        with open(ncx_path, "r", encoding="utf-8", errors="ignore") as f:
            ncx = BeautifulSoup(f.read(), "xml")
        ncx_dir = os.path.dirname(ncx_path)
        nav_map = ncx.find("navMap")
        if nav_map:
            for sec_nav in nav_map.find_all("navPoint", recursive=False):
                sec_label = sec_nav.find("navLabel").get_text(strip=True) if sec_nav.find("navLabel") else "General"
                articles = []
                art_points = sec_nav.find_all("navPoint", recursive=False) or [sec_nav]
                for ap in art_points:
                    art_title = ap.find("navLabel").get_text(strip=True) if ap.find("navLabel") else "Article"
                    content_tag = ap.find("content")
                    if not content_tag or not content_tag.get("src"):
                        continue
                    src_file = content_tag["src"].split("#")[0]
                    full_src = os.path.normpath(os.path.join(ncx_dir, src_file))
                    if not os.path.exists(full_src):
                        continue
                    art_dir = os.path.dirname(full_src)
                    with open(full_src, "r", encoding="utf-8", errors="ignore") as af:
                        art_soup = BeautifulSoup(af.read(), "lxml")
                    body = art_soup.find("body")
                    if not body:
                        continue
                    for img in body.find_all("img"):
                        src = img.get("src", "")
                        if src and not src.startswith(("http://", "https://", "data:", "/")):
                            abs_img = os.path.normpath(os.path.abspath(os.path.join(art_dir, src)))
                            if os.path.exists(abs_img):
                                img["src"] = abs_img
                    for navbar in body.find_all("div", class_=lambda c: c and "calibre_navbar" in c):
                        navbar.decompose()
                    for h in body.find_all(["h1", "h2", "h3"]):
                        h.name = "h4"
                    articles.append((art_title, body.decode_contents()))
                if articles:
                    sections.append((sec_label, articles))
    return sections

out = [
    "<!DOCTYPE html><html><head><meta charset='utf-8'>",
    "<style>",
    "body { font-family: serif; line-height: 1.5; }",
    "h1.paper { page-break-before: always; border-bottom: 2px solid #000; padding-bottom: 6px; }",
    "h2.section { page-break-before: always; color: #222; border-bottom: 1px solid #666; }",
    "h3.article { page-break-before: always; margin-top: 0.5em; }",
    "img { max-width: 100%; height: auto; display: block; margin: 0.6em auto; }",
    "</style></head><body>"
]

has_content = False

if os.path.exists("hindu.epub"):
    hindu_sections = extract_structured_sections("hindu.epub", "src_hindu")
    if hindu_sections:
        has_content = True
        out.append("<h1 class='paper'>The Hindu</h1>")
        for sec_name, articles in hindu_sections:
            out.append(f"<h2 class='section'>{html.escape(sec_name)}</h2>")
            for art_title, art_html in articles:
                out.append(f"<h3 class='article'>{html.escape(art_title)}</h3>")
                out.append(art_html)

if ie_sections:
    has_content = True
    out.append("<h1 class='paper'>The Indian Express</h1>")
    for sec_name, articles in ie_sections.items():
        out.append(f"<h2 class='section'>{html.escape(sec_name)}</h2>")
        for art_title, art_html in articles:
            out.append(f"<h3 class='article'>{html.escape(art_title)}</h3>")
            out.append(art_html)

if not has_content:
    print("No articles extracted from either source.")
    sys.exit(1)

out.append("</body></html>")
with open("combined_digest.html", "w", encoding="utf-8") as f:
    f.write("\n".join(out))

epub_name = f"Vajiram_Daily_Digest_{edition_date}.epub"
subprocess.run([
    "ebook-convert", "combined_digest.html", epub_name,
    "--title", f"The Hindu & Indian Express ({edition_date})",
    "--authors", "Vajiram & Ravi Digest",
    "--level1-toc", "//h:h1",
    "--level2-toc", "//h:h2",
    "--level3-toc", "//h:h3",
    "--max-toc-links", "0"
], check=True)

print(f"=== Built {epub_name} ({os.path.getsize(epub_name)} bytes) ===")

# 5. Deliver EPUB to Telegram & Dropbox
with open(epub_name, "rb") as epub_f:
    tg_send = tg_session.post(
        f"{base_url}/sendDocument",
        data={"chat_id": target_chat, "caption": f"Today's Combined Newspaper Digest ({epub_name})"},
        files={"document": (epub_name, epub_f, "application/epub+zip")},
        timeout=60
    ).json()
print("Telegram delivery response:", tg_send.get("ok"), tg_send.get("description", ""))

dbx_token_resp = requests.post(
    "https://api.dropboxapi.com/oauth2/token",
    data={"grant_type": "refresh_token", "refresh_token": os.environ["DBX_REFRESH"]},
    auth=(os.environ["DBX_KEY"], os.environ["DBX_SECRET"]),
    timeout=20
).json()
access_token = dbx_token_resp.get("access_token", "")
if access_token:
    with open(epub_name, "rb") as epub_f:
        dbx_up = requests.post(
            "https://content.dropboxapi.com/2/files/upload",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Dropbox-API-Arg": json.dumps({"path": f"/Newspaper/{epub_name}", "mode": "overwrite", "autorename": False}),
                "Content-Type": "application/octet-stream"
            },
            data=epub_f.read(),
            timeout=60
        ).json()
    print("Dropbox upload response ID:", dbx_up.get("id", dbx_up))
    
