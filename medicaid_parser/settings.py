BOT_NAME = "medicaid_parser"

SPIDER_MODULES = ["medicaid_parser.spiders"]
NEWSPIDER_MODULE = "medicaid_parser.spiders"

# Obey robots.txt rules
ROBOTSTXT_OBEY = False


# Configure maximum concurrent requests performed by Scrapy
CONCURRENT_REQUESTS = 4

# Configure a delay for requests for the same website
DOWNLOAD_DELAY = 1.5
RANDOMIZE_DOWNLOAD_DELAY = True

# The download delay setting will honor only one of:
CONCURRENT_REQUESTS_PER_DOMAIN = 4


# Disable cookies
COOKIES_ENABLED = False

# Enable and configure AutoThrottle
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 2.0
AUTOTHROTTLE_MAX_DELAY = 15.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 1.0
AUTOTHROTTLE_DEBUG = False

# Downloader Handlers for scrapy-impersonate
DOWNLOAD_HANDLERS = {
    "http": "scrapy_impersonate.ImpersonateDownloadHandler",
    "https": "scrapy_impersonate.ImpersonateDownloadHandler",
}

# Downloader Middlewares
DOWNLOADER_MIDDLEWARES = {
    "medicaid_parser.middlewares.RotatingUserAgentMiddleware": 400,
    "medicaid_parser.middlewares.CustomRetryMiddleware": 500,
}


# Pipelines
ITEM_PIPELINES = {
    "medicaid_parser.pipelines.PDFParsingPipeline": 400,
}


# Output directories config
OUTPUT_DIR = "output"

# Timeout and retries
DOWNLOAD_TIMEOUT = 180
RETRY_TIMES = 4
RETRY_HTTP_CODES = [429, 500, 502, 503, 504]

# Log level
LOG_LEVEL = "INFO"

# Feed export encoding
FEED_EXPORT_ENCODING = "utf-8"
