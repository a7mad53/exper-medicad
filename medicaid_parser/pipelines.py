import os
import json
import logging
import re
import shutil
import tempfile
import urllib.request
from datetime import datetime
import opendataloader_pdf
from scrapy.exceptions import DropItem

logger = logging.getLogger(__name__)

def sanitize_filename(filename):
    """Remove invalid filesystem characters from filename."""
    return re.sub(r'[\\/*?:"<>|]', "_", filename)

# Policy item processing pipeline.



class PDFParsingPipeline:
    """Pipeline that parses PDF documents to MD and JSON schemas using opendataloader-pdf."""

    def open_spider(self, spider):
        self.output_dir = spider.settings.get("OUTPUT_DIR", "output")
        self.md_dir = os.path.join(self.output_dir, "markdown")
        self.json_dir = os.path.join(self.output_dir, "json")
        
        os.makedirs(self.md_dir, exist_ok=True)
        os.makedirs(self.json_dir, exist_ok=True)

    def process_item(self, item, spider):
        policy_id = item.get("id")
        title = item.get("title", "")
        doc_type = item.get("document_type", "Other")
        date_str = item.get("date", "")
        pdf_url = item.get("pdf_url", "")
        source_url = item.get("source_page_url", "")
        scraped_at = item.get("scraped_at")
        
        # If no PDF, create dummy outputs representing external pages
        if not item.get("has_pdf") or not item.get("local_pdf_path"):
            spider.logger.info(f"Policy {policy_id} has no PDF, generating metadata stub files.")
            self._write_stub_files(item, policy_id, title, doc_type, date_str, pdf_url, source_url, scraped_at)
            return item

        # Resolve full path to local PDF
        # We need the absolute path or path relative to execution directory
        local_pdf_relative = item["local_pdf_path"]
        # If relative is 'output/pdfs/filename.pdf', let's join it with spider workspace path
        # In settings we configure output inside the workspace, so relative works directly.
        local_pdf_full = os.path.abspath(local_pdf_relative)

        # Temporary folder to hold direct outputs of opendataloader-pdf
        temp_dir = tempfile.mkdtemp(dir=self.output_dir)
        
        try:
            spider.logger.info(f"Running opendataloader-pdf convert on {local_pdf_full}")
            opendataloader_pdf.convert(
                input_path=local_pdf_full,
                output_dir=temp_dir,
                format="markdown,json"
            )
            
            # Find the converted files
            converted_md_file = None
            converted_json_file = None
            
            for file in os.listdir(temp_dir):
                if file.lower().endswith(".md"):
                    converted_md_file = os.path.join(temp_dir, file)
                elif file.lower().endswith(".json"):
                    converted_json_file = os.path.join(temp_dir, file)
            
            # Read converted markdown
            content_markdown = ""
            if converted_md_file and os.path.exists(converted_md_file):
                with open(converted_md_file, "r", encoding="utf-8") as f:
                    content_markdown = f.read()
            else:
                spider.logger.warning(f"Opendataloader did not produce a markdown file for {policy_id}")
            
            # Read converted json elements
            elements = []
            page_count = 0
            word_count = 0
            
            if converted_json_file and os.path.exists(converted_json_file):
                try:
                    with open(converted_json_file, "r", encoding="utf-8") as f:
                        parsed_data = json.load(f)
                    
                    # OpenDataLoader usually returns either a list of elements or a dict with "elements" key.
                    if isinstance(parsed_data, list):
                        elements = parsed_data
                    elif isinstance(parsed_data, dict):
                        elements = parsed_data.get("elements", [])
                        page_count = parsed_data.get("page_count", 0)
                        
                    # Calculate page_count if not present in schema
                    if page_count == 0 and elements:
                        pages = set()
                        for el in elements:
                            p = el.get("page") or el.get("page_number")
                            if p is not None:
                                pages.add(int(p))
                        page_count = len(pages) if pages else 1
                        
                    # Calculate words
                    text_blocks = []
                    for el in elements:
                        t = el.get("text") or el.get("content") or ""
                        if t:
                            text_blocks.append(str(t))
                    all_text = " ".join(text_blocks)
                    word_count = len(all_text.split())
                    
                    # If content_markdown is empty, we can build it from text_blocks
                    if not content_markdown:
                        content_markdown = "\n\n".join(text_blocks)
                        
                except Exception as ex:
                    spider.logger.error(f"Error parsing opendataloader JSON output for {policy_id}: {ex}")
            else:
                spider.logger.warning(f"Opendataloader did not produce a JSON file for {policy_id}")
                
            # If word_count is still 0 and we have markdown text, count from markdown
            if word_count == 0 and content_markdown:
                word_count = len(content_markdown.split())
            if page_count == 0:
                page_count = 1  # Default fallback

            # 1. Save Markdown file with frontmatter
            md_filename = f"{policy_id}.md"
            md_filepath = os.path.join(self.md_dir, md_filename)
            md_relative_path = os.path.join("output", "markdown", md_filename)
            
            # Extract yaml frontmatter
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
                f.write(frontmatter + content_markdown)
                
            # 2. Save custom JSON Meta schema
            meta_json = {
                "id": policy_id,
                "title": title,
                "document_type": doc_type,
                "date": date_str,
                "pdf_url": pdf_url,
                "source_page_url": source_url,
                "local_pdf_path": item["local_pdf_path"],
                "local_md_path": md_relative_path,
                "scraped_at": scraped_at,
                "page_count": page_count,
                "word_count": word_count,
                "content_markdown": content_markdown
            }
            
            meta_filename = f"{policy_id}_meta.json"
            meta_filepath = os.path.join(self.json_dir, meta_filename)
            meta_relative_path = os.path.join("output", "json", meta_filename)
            
            with open(meta_filepath, "w", encoding="utf-8") as f:
                json.dump(meta_json, f, indent=2, ensure_ascii=False)
                
            # 3. Save custom JSON Elements schema
            elements_json = {
                "id": policy_id,
                "elements": elements
            }
            
            elements_filename = f"{policy_id}_elements.json"
            elements_filepath = os.path.join(self.json_dir, elements_filename)
            elements_relative_path = os.path.join("output", "json", elements_filename)
            
            with open(elements_filepath, "w", encoding="utf-8") as f:
                json.dump(elements_json, f, indent=2, ensure_ascii=False)
                
            # Update item
            item["local_md_path"] = md_relative_path
            item["local_json_meta_path"] = meta_relative_path
            item["local_json_elements_path"] = elements_relative_path
            item["page_count"] = page_count
            item["word_count"] = word_count
            
            spider.logger.info(f"Successfully processed and generated files for policy {policy_id}")
            
        except Exception as e:
            spider.logger.error(f"Failed to convert or extract PDF content for {policy_id}: {e}")
            # Fallback to stub writing so we don't discard the item completely
            self._write_stub_files(item, policy_id, title, doc_type, date_str, pdf_url, source_url, scraped_at, error_msg=str(e))
            
        finally:
            # Clean up intermediate opendataloader files
            try:
                shutil.rmtree(temp_dir)
            except Exception as e:
                spider.logger.warning(f"Failed to remove temp directory {temp_dir}: {e}")
                
        return item

    def _write_stub_files(self, item, policy_id, title, doc_type, date_str, pdf_url, source_url, scraped_at, error_msg=None):
        """Helper to create minimal stub JSON and Markdown files when PDF is missing or fails to parse."""
        md_filename = f"{policy_id}.md"
        md_filepath = os.path.join(self.md_dir, md_filename)
        md_relative_path = os.path.join("output", "markdown", md_filename)
        
        status_note = f"Parsing Error: {error_msg}" if error_msg else "External policy - no Medicaid PDF available"
        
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
            f"> {status_note}\n\n"
            f"This policy document is hosted externally or could not be processed. Please refer to the source URL or direct link.\n"
            f"- **Source URL:** {source_url}\n"
            f"- **Direct Link:** {pdf_url if pdf_url else 'None'}\n"
        )
        
        with open(md_filepath, "w", encoding="utf-8") as f:
            f.write(frontmatter)
            
        # JSON Meta
        meta_json = {
            "id": policy_id,
            "title": title,
            "document_type": doc_type,
            "date": date_str,
            "pdf_url": pdf_url,
            "source_page_url": source_url,
            "local_pdf_path": item.get("local_pdf_path"),
            "local_md_path": md_relative_path,
            "scraped_at": scraped_at,
            "page_count": 0,
            "word_count": 0,
            "content_markdown": f"{status_note}. Please refer to the source URL: {source_url}"
        }
        
        meta_filename = f"{policy_id}_meta.json"
        meta_filepath = os.path.join(self.json_dir, meta_filename)
        meta_relative_path = os.path.join("output", "json", meta_filename)
        
        with open(meta_filepath, "w", encoding="utf-8") as f:
            json.dump(meta_json, f, indent=2, ensure_ascii=False)
            
        # JSON Elements (Empty)
        elements_json = {
            "id": policy_id,
            "elements": [],
            "note": status_note
        }
        
        elements_filename = f"{policy_id}_elements.json"
        elements_filepath = os.path.join(self.json_dir, elements_filename)
        elements_relative_path = os.path.join("output", "json", elements_filename)
        
        with open(elements_filepath, "w", encoding="utf-8") as f:
            json.dump(elements_json, f, indent=2, ensure_ascii=False)
            
        item["local_md_path"] = md_relative_path
        item["local_json_meta_path"] = meta_relative_path
        item["local_json_elements_path"] = elements_relative_path
        item["page_count"] = 0
        item["word_count"] = 0
        if error_msg:
            item["notes"] = f"Failed to parse PDF: {error_msg}"
