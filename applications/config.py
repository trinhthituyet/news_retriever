"""Configuration and constants for the News Retriever service.

Centralizes environment variables, filesystem paths, and tunable constants so
the rest of the package doesn't read ``os.environ`` directly.
"""

import os

from dotenv import load_dotenv

load_dotenv(override=True)

# --- Paths ---
APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(APP_DIR)
STATIC_DIR = os.path.join(APP_DIR, "static")
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.txt")

# --- Elasticsearch / NewsAPI ---
ES_URL = os.environ.get("ES_URL", "http://localhost:9200")
NEWS_API_KEY = os.environ.get("NEWS_API_KEY", "")

# NewsAPI source IDs to collect from.
SOURCE_IDS = ["bloomberg"]
# Sentinel cursor value meaning "no lower bound yet".
NO_LOWER_BOUND = "0000-00-00"

# --- Claude / LLM ---
ANSWER_MODEL = "anthropic.claude-sonnet-5"
# Cap how many recent articles are fed to the model for a digest.
MAX_DIGEST_ARTICLES = 40

# Semantic clustering: cosine similarity at/above this groups two articles into
# the same "story"; embeddings are unit-normalized so dot product == cosine.
CLUSTER_THRESHOLD = 0.85
# Max recent articles pulled (with embeddings) for clustering.
CLUSTER_RECENT_SIZE = 200

# Claude is reached through Apple's internal gateway, authenticated with a
# short-lived appleconnect OAuth token rather than an API key.
ANTHROPIC_BASE_URL = os.environ.get(
    "ANTHROPIC_BASE_URL", "https://floodgate.g.apple.com/api/anthropic"
)
APPLECONNECT_TOKEN_CMD = (
    "/usr/local/bin/appleconnect getToken "
    "-C hvys3fcwcteqrvw3qzkvtk86viuoqv --token-type=oauth "
    "--interactivity-type=none -E prod -G pkce "
    "-o openid,dsid,accountname,profile,groups"
)
