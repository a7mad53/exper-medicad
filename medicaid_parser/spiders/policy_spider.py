import os
import re
import logging
from datetime import datetime
import scrapy
from dateutil import parser
from medicaid_parser.items import PolicyItem

class PolicySpider(scrapy.Spider):
    name = "policy_spider"
    allowed_domains = ["medicaid.gov", "federalregister.gov", "public-inspection.federalregister.gov"]
    
    start_urls = [
        "https://www.medicaid.gov/federal-policy-guidance?q=&filter[field_fpg_date][gte]=&filter[field_fpg_date][lte]=&limit=5&sort=field_fpg_date:desc"
    ]


    def start_requests(self):
        # Enforce the start URL to use the Chrome impersonation to bypass CDN protection
        for url in self.start_urls:
            self.logger.info(f"Initiating start request with Chrome impersonation: {url}")
            yield scrapy.Request(
                url,
                callback=self.parse,
                meta={"impersonate": "chrome110"}
            )

    def parse(self, response):
        self.logger.info(f"Successfully retrieved start page: {response.url}")
        
        # Look for views-rows (standard Drupal listing layout)
        rows = response.css("div.views-row")
        self.logger.info(f"Found {len(rows)} views-row elements on the page.")
        
        # Enforce batch limit if provided via argument (e.g. -a limit=5)
        limit_val = getattr(self, 'limit', None)
        if limit_val:
            try:
                limit_val = int(limit_val)
                self.logger.info(f"Enforcing crawl limit of {limit_val} items.")
                rows = rows[:limit_val]
            except ValueError:
                self.logger.warning(f"Invalid limit value: {limit_val}, ignoring.")

        # Fallback if views-row isn't matching
        if len(rows) == 0:
            self.logger.warning("No views-row elements found. Falling back to article elements.")
            rows = response.css("article")
            
        # Parse each policy block
        processed_count = 0
        output_dir = self.settings.get("OUTPUT_DIR", "output")
        pdf_dir = os.path.join(output_dir, "pdfs")
        os.makedirs(pdf_dir, exist_ok=True)
        
        for row in rows:
            # Title extraction with fallbacks
            title = ""
            title_sel = row.css("h4 a::text") or row.css("h4::text") or row.css(".views-field-title a::text") or row.css(".views-field-title h4 a::text")
            if title_sel:
                title = title_sel.get().strip()
            
            if not title:
                links = row.css("a")
                for link in links:
                    txt = link.css("::text").get()
                    if txt and "share" not in txt.lower() and "email" not in txt.lower():
                        title = txt.strip()
                        break
            
            if not title:
                continue
                
            # PDF URL extraction
            pdf_url = ""
            pdf_sel = row.css("a[href*='/downloads/']::attr(href)") or row.css("a[href$='.pdf']::attr(href)")
            if pdf_sel:
                pdf_url = response.urljoin(pdf_sel.get())
            else:
                all_links = row.css("a::attr(href)").getall()
                for href in all_links:
                    if ".pdf" in href.lower() or "/downloads/" in href.lower():
                        pdf_url = response.urljoin(href)
                        break
                    elif "federalregister.gov" in href.lower():
                        pdf_url = response.urljoin(href)
            
            # Date extraction
            date_str = ""
            date_sel = row.css(".views-field-field-fpg-date span::text") or row.css(".views-field-field-fpg-date::text") or row.css(".date-display-single::text")
            if date_sel:
                date_str = date_sel.get().strip()
            
            if not date_str:
                row_html = row.get()
                date_match = re.search(r'\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s+\d{4}\b', row_html, re.IGNORECASE)
                if date_match:
                    date_str = date_match.group(0)
                else:
                    date_match_short = re.search(r'\b\d{1,2}/\d{1,2}/\d{2,4}\b', row_html)
                    if date_match_short:
                        date_str = date_match_short.group(0)

            # Node ID (Drupal unique ID)
            nid = None
            mailto_link = row.css("a[href*='mailto:']::attr(href)").get()
            if mailto_link:
                nid_match = re.search(r'nid%5D%5Beq%5D%3D(\d+)', mailto_link, re.IGNORECASE)
                if nid_match:
                    nid = nid_match.group(1)
            
            filename = ""
            if pdf_url:
                filename = pdf_url.split("/")[-1]
                if not nid:
                    nid = os.path.splitext(filename)[0].lower()
            
            if not nid:
                nid = re.sub(r'[^a-zA-Z0-9]', '_', title)[:50].lower().strip('_')
                
            doc_type = self._classify_doc_type(title, filename)
            parsed_date = self._parse_date_robust(date_str, filename)
            
            policy_data = {
                "id": nid,
                "title": title,
                "document_type": doc_type,
                "date": parsed_date,
                "pdf_url": pdf_url,
                "source_page_url": response.url,
                "scraped_at": datetime.utcnow().isoformat()
            }
            
            processed_count += 1
            
            # If the PDF link is valid, download it natively using scrapy-impersonate
            if pdf_url and pdf_url.lower().endswith(".pdf"):
                filename_clean = re.sub(r'[\\/*?:"<>|]', "_", filename)
                local_path = os.path.join(pdf_dir, filename_clean)
                relative_path = os.path.join("output", "pdfs", filename_clean)
                
                # Incremental crawl: check if already exists
                if os.path.exists(local_path) and os.path.getsize(local_path) > 1024:
                    self.logger.info(f"Incremental crawl: PDF already downloaded for {nid}, using local file.")
                    item = PolicyItem()
                    for k, v in policy_data.items():
                        item[k] = v
                    item["has_pdf"] = True
                    item["local_pdf_path"] = relative_path
                    item["notes"] = "Using existing downloaded PDF file"
                    yield item
                else:
                    self.logger.info(f"Queueing PDF download for policy {nid} with impersonation: {pdf_url}")
                    yield scrapy.Request(
                        pdf_url,
                        callback=self.save_pdf,
                        meta={
                            "impersonate": "chrome110",
                            "policy_data": policy_data,
                            "relative_path": relative_path,
                            "local_path": local_path
                        }
                    )
            else:
                # Stub item for external policies with no Medicaid PDF
                item = PolicyItem()
                for k, v in policy_data.items():
                    item[k] = v
                item["has_pdf"] = False
                item["local_pdf_path"] = None
                item["notes"] = "External policy link - no Medicaid PDF downloaded"
                yield item

        self.logger.info(f"Scraped and processed {processed_count} metadata rows from listing page.")

    def save_pdf(self, response):
        policy_data = response.meta["policy_data"]
        local_path = response.meta["local_path"]
        relative_path = response.meta["relative_path"]
        nid = policy_data["id"]
        
        self.logger.info(f"Downloading PDF response for policy {nid} (Status: {response.status})")
        
        item = PolicyItem()
        for k, v in policy_data.items():
            item[k] = v
            
        if response.status == 200:
            try:
                with open(local_path, "wb") as f:
                    f.write(response.body)
                item["has_pdf"] = True
                item["local_pdf_path"] = relative_path
                item["notes"] = "Downloaded successfully"
                self.logger.info(f"Saved PDF to {relative_path}")
            except Exception as e:
                self.logger.error(f"Failed to write PDF for {nid} to disk: {e}")
                item["has_pdf"] = False
                item["local_pdf_path"] = None
                item["notes"] = f"Failed to write file to disk: {e}"
        else:
            self.logger.error(f"Failed to download PDF for {nid}: HTTP {response.status}")
            item["has_pdf"] = False
            item["local_pdf_path"] = None
            item["notes"] = f"Failed download: HTTP Status {response.status}"
            
        yield item

    def _classify_doc_type(self, title, filename):
        title_lower = title.lower()
        file_lower = filename.lower() if filename else ""
        
        if "cib" in file_lower or "informational bulletin" in title_lower:
            return "CIB"
        elif "sho" in file_lower or "state health official" in title_lower:
            return "SHO"
        elif "smd" in file_lower or "state medicaid director" in title_lower:
            return "SMD"
        elif "regulation" in title_lower or "rule" in title_lower or "cms-" in title_lower:
            return "Regulation"
        else:
            return "Other"

    def _parse_date_robust(self, date_text, filename=""):
        if date_text:
            try:
                dt = parser.parse(date_text)
                return dt.strftime("%Y-%m-%d")
            except Exception:
                pass
                
        if filename:
            name = os.path.splitext(filename)[0].lower()
            match8 = re.search(r'(\d{2})(\d{2})(\d{4})', name)
            if match8:
                m, d, y = match8.groups()
                if 1 <= int(m) <= 12 and 1 <= int(d) <= 31:
                    return f"{y}-{m}-{d}"
            
            match6 = re.search(r'(\d{2})(\d{2})(\d{2})', name)
            if match6:
                m, d, y_short = match6.groups()
                if 1 <= int(m) <= 12 and 1 <= int(d) <= 31:
                    year = f"20{y_short}" if int(y_short) < 50 else f"19{y_short}"
                    return f"{year}-{m}-{d}"
                    
        return datetime.utcnow().strftime("%Y-%m-%d")
