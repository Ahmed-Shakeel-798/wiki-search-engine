"""Settings shared by the scripts (and later the FastAPI app).

Keeping the model name in ONE place is not just tidiness: articles and queries must be
embedded by exactly the same model, or their vectors can't be compared.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/wiki")

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"


def load_model():
    """Load the embedding model (downloaded once, then read from the local cache)."""
    # Imported here, not at the top, so scripts that don't need the model start faster.
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(MODEL_NAME, revision=MODEL_REVISION, device="cpu")


# The reranker: a cross-encoder that reads the query and an article TOGETHER and
# outputs one relevance score. Much more accurate than comparing two separate vectors,
# but far slower, so it only ever looks at the top few dozen results of hybrid search.
# Trained on MS MARCO (real Bing search queries + human-marked relevant passages).
RERANK_MODEL_NAME = "cross-encoder/ms-marco-MiniLM-L6-v2"
RERANK_MODEL_REVISION = "233902d25c440f23af6f7d6e94d2946bac0bee0a"


def load_reranker():
    """Load the cross-encoder reranker (downloaded once, then read from the local cache)."""
    from sentence_transformers import CrossEncoder
    return CrossEncoder(RERANK_MODEL_NAME, revision=RERANK_MODEL_REVISION, device="cpu")
