import scrapy

class PolicyItem(scrapy.Item):
    id = scrapy.Field()
    title = scrapy.Field()
    document_type = scrapy.Field()  # e.g., CIB, SHO, SMD, Regulation, Other
    date = scrapy.Field()  # YYYY-MM-DD
    pdf_url = scrapy.Field()
    source_page_url = scrapy.Field()
    local_pdf_path = scrapy.Field()
    local_md_path = scrapy.Field()
    local_json_meta_path = scrapy.Field()
    local_json_elements_path = scrapy.Field()
    scraped_at = scrapy.Field()
    page_count = scrapy.Field()
    word_count = scrapy.Field()
    has_pdf = scrapy.Field()  # True if PDF was downloaded and parsed, False otherwise
    notes = scrapy.Field()  # Extra logging notes (e.g. skipped download, errors)
