import os, glob, shutil, html, datetime
from xml.sax.saxutils import escape
from bs4 import BeautifulSoup

os.makedirs("public", exist_ok=True)

# 1. Copy the latest generated EPUB into public/
epubs = sorted(glob.glob("Vajiram_Daily_Digest_*.epub"))
if not epubs:
    print("No EPUB found to publish.")
    exit(0)

latest_epub = epubs[-1]
shutil.copy2(latest_epub, os.path.join("public", latest_epub))

base_url = "https://shankarshashi.github.io/hindu-kindle-delivery"
now_rfc = datetime.datetime.now(datetime.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# 2. Build RSS 2.0 feed.xml from combined_digest.html for KOReader News Downloader
rss_items = []
if os.path.exists("combined_digest.html"):
    with open("combined_digest.html", "r", encoding="utf-8", errors="ignore") as f:
        soup = BeautifulSoup(f.read(), "lxml")

    current_paper = "News"
    current_sec = "General"
    idx = 0

    for tag in soup.body.find_all(["h1", "h2", "h3"], recursive=False):
        if tag.name == "h1":
            current_paper = tag.get_text(strip=True)
        elif tag.name == "h2":
            current_sec = tag.get_text(strip=True)
        elif tag.name == "h3":
            idx += 1
            art_title = tag.get_text(strip=True)
            body_parts = []
            sib = tag.find_next_sibling()
            while sib and sib.name not in ["h1", "h2", "h3"]:
                # Strip local runner image paths that won't resolve externally
                for img in sib.find_all("img"):
                    if not str(img.get("src", "")).startswith("http"):
                        img.decompose()
                body_parts.append(str(sib))
                sib = sib.find_next_sibling()

            full_title = f"[{current_paper} - {current_sec}] {art_title}"
            item_link = f"{base_url}/#{latest_epub}-{idx}"
            content_html = "\n".join(body_parts) or f"<p>{html.escape(art_title)}</p>"

            rss_items.append(f"""    <item>
      <title>{escape(full_title)}</title>
      <link>{escape(item_link)}</link>
      <guid isPermaLink="false">{escape(latest_epub)}-{idx}</guid>
      <pubDate>{now_rfc}</pubDate>
      <description><![CDATA[{content_html}]]></description>
    </item>""")

rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Vajiram Daily Digest (The Hindu &amp; Indian Express)</title>
    <link>{base_url}/</link>
    <description>Filtered daily UPSC articles from The Hindu and The Indian Express</description>
    <lastBuildDate>{now_rfc}</lastBuildDate>
{chr(10).join(rss_items)}
  </channel>
</rss>
"""

with open("public/feed.xml", "w", encoding="utf-8") as f:
    f.write(rss_xml)

# 3. Build OPDS 1.2 Catalog (opds.xml) for direct EPUB download in KOReader
opds_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opds="http://opds-spec.org/2010/catalog">
  <id>urn:vajiram:daily:digest</id>
  <title>Vajiram Daily Digest OPDS</title>
  <updated>{now_iso}</updated>
  <entry>
    <title>{escape(latest_epub.replace('.epub', '').replace('_', ' '))}</title>
    <id>urn:vajiram:epub:{escape(latest_epub)}</id>
    <updated>{now_iso}</updated>
    <author><name>Vajiram &amp; Ravi Digest</name></author>
    <summary>Combined 3-level EPUB for The Hindu and The Indian Express</summary>
    <link rel="http://opds-spec.org/acquisition" href="{base_url}/{escape(latest_epub)}" type="application/epub+zip"/>
  </entry>
</feed>
"""

with open("public/opds.xml", "w", encoding="utf-8") as f:
    f.write(opds_xml)

print(f"Generated public/feed.xml ({len(rss_items)} articles) and public/opds.xml for {latest_epub}")
