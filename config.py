"""Central configuration for bedmin. All constants and default values live here."""

from pathlib import Path

# --- Paths ---
CONFIG_DIR = Path.home() / ".config" / "bedmin"
REGISTRY_FILE = CONFIG_DIR / "servers.json"
DEFAULT_SERVERS_DIR = Path.home() / "mc-servers"
CACHE_DIR = CONFIG_DIR / "cache"
LOG_DIR = CONFIG_DIR / "logs"
MANAGER_LOG_FILE = LOG_DIR / "bedmin.log"
DAEMON_SOCKET = CONFIG_DIR / "daemon.sock"

# --- Mojang Download ---
# Official download-links API — the endpoint minecraft.net's own download page
# calls. Both hosts serve identical payloads; they are tried in order.
BEDROCK_LINKS_API_URLS = (
    "https://net.web.minecraft-services.net/api/v1.0/download/links",
    "https://net-secondary.web.minecraft-services.net/api/v1.0/download/links",
)
BEDROCK_LINUX_DOWNLOAD_TYPE = "serverBedrockLinux"
# Download URLs from any source must start with this prefix; anything else is
# rejected rather than fetched.
BEDROCK_LINUX_URL_PREFIX = "https://www.minecraft.net/bedrockdedicatedserver/bin-linux/"
DOWNLOAD_TIMEOUT = 120  # seconds
DOWNLOAD_CHUNK_SIZE = 8192
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
# Plain identifying UA for API/wiki calls (the wiki 403s on browser-spoofed UAs)
API_USER_AGENT = "bedmin/1.0 (Linux)"

# --- Per-Server Filenames ---
# Config/state files that must survive server updates (never overwritten on re-extract)
PRESERVED_SERVER_FILES = ("server.properties", "allowlist.json", "permissions.json")
PID_FILENAME = "server.pid"
STDIN_FIFO_NAME = "manager.stdin.fifo"
SERVER_LOG_NAME = "logs/server.log"
VERSION_FILE_NAME = "version.txt"
BACKUP_DIR_NAME = "backups"
BACKUP_METADATA_NAME = "backup_metadata.json"
BACKUP_TIMESTAMP_FORMAT = "%Y%m%d_%H%M%S"

# --- Process Management ---
STARTUP_TIMEOUT = 30    # seconds to wait for "Server started" in logs
SHUTDOWN_TIMEOUT = 15   # seconds to wait for clean stop before SIGKILL
STARTUP_POLL_INTERVAL = 0.5  # seconds between log checks during startup

# --- Defaults ---
DEFAULT_PORT = 19132
LOG_TAIL_LINES = 50

# --- Network / Retry ---
MAX_RETRIES = 3
RETRY_BACKOFF = 5  # seconds (doubles each retry)
REQUEST_TIMEOUT = 60  # seconds for non-download requests

# --- Logging ---
LOG_LEVEL = "INFO"
