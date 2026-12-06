"""X / Twitter link parser (xsummary) configuration."""
from pathlib import Path

MODULE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = MODULE_DIR / "templates"
TEMP_DIR = MODULE_DIR / "temp"

# Network & Proxy (explicit Mihomo mixed port is ~1s faster than TUN; set None to fallback to TUN)
PROXY_URL = "http://127.0.0.1:7891"
API_TIMEOUT = 10.0
MEDIA_TIMEOUT = 12.0
VIDEO_DOWNLOAD_TIMEOUT = 60.0

# Group chat behavior
DEDUP_TTL_SECONDS = 120          # (group_id, tweet_id) dedup window
MULTI_PHOTO_CACHE_TTL = 600      # 10 min cache for "展开原图" command
MAX_TWEETS_PER_MSG = 1           # Max tweets parsed per single chat message
FAIL_SILENTLY = True             # Do not spam group on 404 / private / timeout

# Video / GIF settings
SEND_VIDEO = True
VIDEO_MAX_DURATION = 180         # Seconds; longer videos only show thumbnail + notice on card
VIDEO_MAX_DOWNLOAD_MB = 30.0     # Abort download if raw MP4 exceeds this size
VIDEO_TARGET_MB = 10.0           # Compress via ffmpeg if MP4 exceeds this size

# Rendering
CARD_THEME = "light"
CARD_VIEWPORT_WIDTH = 720
CARD_WIDE_VIEWPORT_WIDTH = 1040  # Wide landscape canvas for panoramic multi-photo strips
CARD_SCALE_FACTOR = 2
CARD_JPEG_QUALITY = 90           # JPEG 90 is 5-8x smaller than PNG -> much faster QQ upload
