import sys
import os
import re
import json
import shutil
import tempfile
import argparse
from datetime import datetime
from urllib.parse import urljoin
from curl_cffi import requests
from lxml import html
from dateutil import parser
import opendataloader_pdf

# Auto-configure Java 21 environment variables for opendataloader-pdf
java_home = r"C:\Program Files\Microsoft\jdk-21.0.11.10-hotspot"
if os.path.exists(java_home):
    os.environ["JAVA_HOME"] = java_home
    os.environ["PATH"] = os.path.join(java_home, "bin") + os.pathsep + os.environ.get("PATH", "")
    print(f"[System] Auto-configured JAVA_HOME: {java_home}")
else:
    print("[Warning] Java 21 not found at default location. Ensure Java 11+ is in PATH.")

def classify_doc_type(official_type, title, filename):
    """Map official Drupal/USWDS types and filenames to standard CIB/SHO/SMD/Regulation/Other."""
    t_lower = official_type.lower() if official_type else ""
    title_lower = title.lower() if title else ""
    file_lower = filename.lower() if filename else ""
    
    if "bulletin" in t_lower or "cib" in file_lower or "informational bulletin" in title_lower:
        return "CIB"
    elif "health official" in t_lower or "sho" in file_lower or "state health official" in title_lower:
        return "SHO"
    elif "director" in t_lower or "smd" in file_lower or "state medicaid director" in title_lower:
        return "SMD"
    elif "regulation" in t_lower or "rule" in title_lower or "cms-" in title_lower:
        return "Regulation"
    else:
        return "Other"

def sanitize_filename(filename):
    """Sanitize strings for safe Windows filesystems."""
    return re.sub(r'[\\/*?:"<>|]', "_", filename)

def fetch_and_parse_listing(limit=None):
    """Fetch Medicaid policy guidance listing page and parse policy accordion items."""
    # Use unescaped clean URL. If limit is provided, request that specific limit from the server!
    req_limit = limit if limit is not None else 1113
    url = f"https://www.medicaid.gov/federal-policy-guidance?q=&filter[field_fpg_date][gte]=&filter[field_fpg_date][lte]=&limit={req_limit}&sort=field_fpg_date:desc"
    
    print(f"[Listing] Fetching Medicaid Policy Guidance list (limit={req_limit})...")
    sys.stdout.flush()
    
    # Use curl-cffi chrome impersonation to bypass Akamai/CDN block instantly
    r = requests.get(url, impersonate="chrome110", timeout=30)
    if r.status_code != 200:
        raise Exception(f"Failed to fetch listing page: HTTP {r.status_code}")
        
    tree = html.fromstring(r.content)
    wrappers = tree.xpath("//div[contains(@class, 'usa-accordion-wrapper')]")
    print(f"[Listing] Found {len(wrappers)} policy entries in accordion layout.")
    
    policies = []
    for idx, w in enumerate(wrappers):
        # Title and node ID from the accordion heading button
        btn = w.xpath(".//h4[contains(@class, 'usa-accordion__heading')]/button")
        if btn:
            title = btn[0].text_content().strip()
            controls = btn[0].get("aria-controls", "")
            nid = controls.replace("node-", "") if controls else f"policy_{idx}"
        else:
            title = "Unknown Title"
            nid = f"policy_{idx}"
            
        # PDF / Link URL
        pdf_url = ""
        # Find any direct pdf link in accordion content
        pdf_nodes = w.xpath(".//div[contains(@class, 'usa-accordion__content')]//a[contains(@href, '.pdf')]/@href")
        if pdf_nodes:
            pdf_url = pdf_nodes[0].strip()
        else:
            # Fallback to external links (e.g. federalregister.gov)
            all_links = w.xpath(".//div[contains(@class, 'usa-accordion__content')]//a/@href")
            for href in all_links:
                if "federalregister" in href or "public-inspection" in href:
                    pdf_url = href
                    break
        
        # Absolute URL conversion
        if pdf_url:
            pdf_url = urljoin("https://www.medicaid.gov/", pdf_url)
            
        # Date
        w_html = html.tostring(w, encoding="utf-8").decode("utf-8")
        date_match = re.search(r'<b>Date:</b>\s*([^<]+)', w_html, re.IGNORECASE)
        date_text = date_match.group(1).strip() if date_match else ""
        
        # Parse date using dateutil
        parsed_date = datetime.utcnow().strftime("%Y-%m-%d")
        if date_text:
            try:
                parsed_date = parser.parse(date_text).strftime("%Y-%m-%d")
            except Exception:
                pass
                
        # Type
        type_match = re.search(r'<b>Type:</b>\s*<span[^>]*>([^<]+)</span>', w_html, re.IGNORECASE)
        official_type = type_match.group(1).strip() if type_match else "Other"
        
        filename = pdf_url.split("/")[-1] if pdf_url else ""
        doc_type = classify_doc_type(official_type, title, filename)
        
        policies.append({
            "id": nid,
            "title": title,
            "official_type": official_type,
            "document_type": doc_type,
            "date": parsed_date,
            "pdf_url": pdf_url,
            "source_page_url": url,
            "scraped_at": datetime.utcnow().isoformat()
        })
        
        if limit is not None and len(policies) >= limit:
            break
            
    return policies

def process_policy(policy, output_dir, dry_run=False):
    """Download PDF, convert with opendataloader-pdf, and format to required Markdown/JSON schemas."""
    policy_id = policy["id"]
    title = policy["title"]
    pdf_url = policy["pdf_url"]
    doc_type = policy["document_type"]
    date_str = policy["date"]
    source_url = policy["source_page_url"]
    scraped_at = policy["scraped_at"]
    
    # Resolve directories
    pdf_dir = os.path.join(output_dir, "pdfs")
    md_dir = os.path.join(output_dir, "markdown")
    json_dir = os.path.join(output_dir, "json")
    
    os.makedirs(pdf_dir, exist_ok=True)
    os.makedirs(md_dir, exist_ok=True)
    os.makedirs(json_dir, exist_ok=True)
    
    # 1. Handle stub files if dry run or if no direct Medicaid PDF link
    is_external = not pdf_url or not pdf_url.lower().endswith(".pdf") or "federalregister" in pdf_url.lower()
    if dry_run or is_external:
        status_note = "Dry run active - skipped download" if dry_run else "External link - no direct Medicaid PDF available"
        write_stub_files(policy, md_dir, json_dir, status_note)
        print(f"  [Stub] Processed metadata stub for: {policy_id}")
        return
        
    filename = pdf_url.split("/")[-1]
    filename_clean = sanitize_filename(filename)
    local_pdf_path = os.path.join(pdf_dir, filename_clean)
    relative_pdf_path = os.path.join("output", "pdfs", filename_clean)
    
    # 2. PDF Download (with incremental check)
    if os.path.exists(local_pdf_path) and os.path.getsize(local_pdf_path) > 1024:
        print(f"  [PDF] Already exists, skipping download: {filename_clean}")
    else:
        print(f"  [PDF] Downloading: {filename_clean}...")
        sys.stdout.flush()
        try:
            r = requests.get(pdf_url, impersonate="chrome110", timeout=40)
            if r.status_code == 200:
                with open(local_pdf_path, "wb") as f:
                    f.write(r.content)
            else:
                raise Exception(f"HTTP Status {r.status_code}")
        except Exception as e:
            print(f"  [Error] Failed to download PDF for {policy_id}: {e}")
            write_stub_files(policy, md_dir, json_dir, f"Download failed: {e}")
            return
            
    # 3. Conversion using opendataloader-pdf
    temp_dir = tempfile.mkdtemp(dir=output_dir)
    try:
        print(f"  [Parsing] Converting PDF with opendataloader-pdf...")
        sys.stdout.flush()
        
        # Execute opendataloader conversion
        opendataloader_pdf.convert(
            input_path=local_pdf_path,
            output_dir=temp_dir,
            format="markdown,json"
        )
        
        # Read the generated outputs
        converted_md = ""
        converted_json_file = None
        
        for file in os.listdir(temp_dir):
            if file.lower().endswith(".md"):
                with open(os.path.join(temp_dir, file), "r", encoding="utf-8") as f:
                    converted_md = f.read()
            elif file.lower().endswith(".json"):
                converted_json_file = os.path.join(temp_dir, file)
                
        # Parse JSON elements
        elements = []
        page_count = 0
        word_count = 0
        
        if converted_json_file and os.path.exists(converted_json_file):
            try:
                with open(converted_json_file, "r", encoding="utf-8") as f:
                    parsed_data = json.load(f)
                
                raw_elements = []
                if isinstance(parsed_data, list):
                    raw_elements = parsed_data
                elif isinstance(parsed_data, dict):
                    # OpenDataLoader PDF SDK uses the key 'kids' for its parsed layout elements
                    raw_elements = parsed_data.get("kids", []) or parsed_data.get("elements", [])
                    page_count = parsed_data.get("number of pages", 0) or parsed_data.get("page_count", 0)
                    
                # Map raw OpenDataLoader elements to the required custom schema
                for el in raw_elements:
                    mapped_el = {
                        "id": el.get("id"),
                        "type": el.get("type"),
                        "text": el.get("content") or el.get("text") or "",
                        "page": el.get("page number") or el.get("page"),
                        "bbox": el.get("bounding box") or el.get("bbox") or el.get("bounding_box")
                    }
                    # Proactively keep any extra rich properties (font, font size, etc.)
                    for k, v in el.items():
                        if k not in ["id", "type", "content", "text", "page number", "page", "bounding box", "bbox"]:
                            mapped_el[k] = v
                    elements.append(mapped_el)
                        
                if page_count == 0 and elements:
                    pages = set()
                    for el in elements:
                        p = el.get("page")
                        if p is not None:
                            pages.add(int(p))
                    page_count = len(pages) if pages else 1
                    
                # Calculate word count and build full markdown text from elements if MD file is empty
                text_blocks = []
                for el in elements:
                    t = el.get("text")
                    if t:
                        text_blocks.append(str(t))
                all_text = " ".join(text_blocks)
                word_count = len(all_text.split())
                
                if not converted_md:
                    converted_md = "\n\n".join(text_blocks)
            except Exception as je:
                print(f"  [Warning] Failed to parse JSON elements for {policy_id}: {je}")

                
        if word_count == 0 and converted_md:
            word_count = len(converted_md.split())
        if page_count == 0:
            page_count = 1
            
        # 4. Save Final Outputs according to schemas
        # A. Markdown file with frontmatter
        md_filename = f"{policy_id}.md"
        md_filepath = os.path.join(md_dir, md_filename)
        md_relative = os.path.join("output", "markdown", md_filename)
        
        frontmatter = (
            "---\n"
            f"id: \"{policy_id}\"\n"
            f"title: {json.dumps(title)}\n"
            f"document_type: \"{doc_type}\"\n"
            f"date: \"{date_str}\"\n"
            f"pdf_url: \"{pdf_url}\"\n"
            f"page_count: {page_count}\n"
            "---\n\n"
        )
        
        with open(md_filepath, "w", encoding="utf-8") as f:
            f.write(frontmatter + converted_md)
            
        # B. _meta.json
        meta_json = {
            "id": policy_id,
            "title": title,
            "document_type": doc_type,
            "date": date_str,
            "pdf_url": pdf_url,
            "source_page_url": source_url,
            "local_pdf_path": relative_pdf_path,
            "local_md_path": md_relative,
            "scraped_at": scraped_at,
            "page_count": page_count,
            "word_count": word_count,
            "content_markdown": converted_md
        }
        
        meta_filename = f"{policy_id}_meta.json"
        meta_filepath = os.path.join(json_dir, meta_filename)
        with open(meta_filepath, "w", encoding="utf-8") as f:
            json.dump(meta_json, f, indent=2, ensure_ascii=False)
            
        # C. _elements.json
        elements_json = {
            "id": policy_id,
            "elements": elements
        }
        
        elements_filename = f"{policy_id}_elements.json"
        elements_filepath = os.path.join(json_dir, elements_filename)
        with open(elements_filepath, "w", encoding="utf-8") as f:
            json.dump(elements_json, f, indent=2, ensure_ascii=False)
            
        print(f"  [Done] Parsed successfully: {page_count} pages, {word_count} words.")
        
    except Exception as e:
        print(f"  [Error] Conversion failure for {policy_id}: {e}")
        write_stub_files(policy, md_dir, json_dir, f"Parsing failure: {e}", relative_pdf_path)
    finally:
        # Clean up temp directory
        try:
            shutil.rmtree(temp_dir)
        except Exception:
            pass

def write_stub_files(policy, md_dir, json_dir, status_note, relative_pdf_path=None):
    """Generate stub Markdown and JSON metadata when PDF download or parsing is unavailable or dry run is active."""
    policy_id = policy["id"]
    title = policy["title"]
    doc_type = policy["document_type"]
    date_str = policy["date"]
    pdf_url = policy["pdf_url"]
    source_url = policy["source_page_url"]
    scraped_at = policy["scraped_at"]
    
    # 1. Markdown stub
    md_filename = f"{policy_id}.md"
    md_filepath = os.path.join(md_dir, md_filename)
    md_relative = os.path.join("output", "markdown", md_filename)
    
    frontmatter = (
        "---\n"
        f"id: \"{policy_id}\"\n"
        f"title: {json.dumps(title)}\n"
        f"document_type: \"{doc_type}\"\n"
        f"date: \"{date_str}\"\n"
        f"pdf_url: \"{pdf_url}\"\n"
        f"page_count: 0\n"
        "---\n\n"
        f"# {title}\n\n"
        f"> [!NOTE]\n"
        f"> Status: {status_note}\n\n"
        f"This document could not be natively converted. Please refer to the source URL or direct link.\n"
        f"- **Source URL:** {source_url}\n"
        f"- **Direct Link:** {pdf_url if pdf_url else 'None'}\n"
    )
    
    with open(md_filepath, "w", encoding="utf-8") as f:
        f.write(frontmatter)
        
    # 2. JSON stub meta
    meta_json = {
        "id": policy_id,
        "title": title,
        "document_type": doc_type,
        "date": date_str,
        "pdf_url": pdf_url,
        "source_page_url": source_url,
        "local_pdf_path": relative_pdf_path,
        "local_md_path": md_relative,
        "scraped_at": scraped_at,
        "page_count": 0,
        "word_count": 0,
        "content_markdown": f"{status_note}. Please refer to the source URL: {source_url}"
    }
    
    meta_filename = f"{policy_id}_meta.json"
    meta_filepath = os.path.join(json_dir, meta_filename)
    with open(meta_filepath, "w", encoding="utf-8") as f:
        json.dump(meta_json, f, indent=2, ensure_ascii=False)
        
    # 3. JSON stub elements
    elements_json = {
        "id": policy_id,
        "elements": [],
        "note": status_note
    }
    
    elements_filename = f"{policy_id}_elements.json"
    elements_filepath = os.path.join(json_dir, elements_filename)
    with open(elements_filepath, "w", encoding="utf-8") as f:
        json.dump(elements_json, f, indent=2, ensure_ascii=False)

def main():
    parser = argparse.ArgumentParser(description="Medicaid Federal Policy Guidance Parser & Converter")
    parser.add_argument(
        "--limit", "-l",
        type=int,
        help="Limit the number of policies processed (useful for testing, e.g., --limit 5)"
    )
    parser.add_argument(
        "--dry-run", "-d",
        action="store_true",
        help="Scrape listing metadata only, do not download PDFs or parse them"
    )
    parser.add_argument(
        "--output-dir", "-o",
        default="output",
        help="Output directory base path (default: output)"
    )
    
    args = parser.parse_args()
    
    start_time = datetime.now()
    print(f"=== Medicaid Policy Scraper & Converter starting at {start_time.strftime('%Y-%m-%d %H:%M:%S')} ===")
    
    try:
        # Step 1: Fetch and parse search result list page
        policies = fetch_and_parse_listing(limit=args.limit)
        print(f"[Listing] Extracted {len(policies)} policies successfully.")
        
        # Step 2: Download and process each policy entry
        for idx, policy in enumerate(policies):
            print(f"\n[{idx+1}/{len(policies)}] Processing policy {policy['id']}...")
            process_policy(policy, args.output_dir, dry_run=args.dry_run)
            
        duration = datetime.now() - start_time
        print(f"\n=== Scrape completed successfully in {duration.total_seconds():.1f} seconds ===")
        print(f"Output files saved to: {os.path.abspath(args.output_dir)}")
        
    except Exception as e:
        print(f"\n[Fatal Error] Scraper run crashed: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
