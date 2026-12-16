"""Load the knowledge base files into the database.

Usage:
    python -m app.cli.ingest                 # embed new and changed files only
    python -m app.cli.ingest --reembed-all   # re-embed everything (e.g. after EMBEDDING_MODEL changes)
"""

import argparse
import logging
import sys
import time
from pathlib import Path

from app.db.session import SessionLocal
from app.services.ai import AIServiceError, EmbeddingMode, embed_texts
from app.services.ingestion import ingest_knowledge

logger = logging.getLogger(__name__)

# Seconds to wait before each retry of a failed embedding request. This runs
# when the API starts: without a retry, one dropped connection would leave the
# assistant with no usable knowledge base until the next start.
RETRY_WAITS = (2, 5, 10)


def embed_with_retries(texts: list[str], mode: EmbeddingMode) -> list[list[float]]:
    """embed_texts, tried again after a temporary failure (no connection, a
    timeout, HTTP 5xx). Any other failure, such as HTTP 404, is raised at once."""
    for attempt, wait in enumerate(RETRY_WAITS, 1):
        try:
            return embed_texts(texts, mode)
        except AIServiceError as exc:
            if not exc.temporary:
                raise
            logger.warning("Embedding failed for now; retry %d of %d in %d seconds", attempt, len(RETRY_WAITS), wait)
            time.sleep(wait)
    return embed_texts(texts, mode)


def main() -> int:
    parser = argparse.ArgumentParser(description="Load knowledge/*.md into the database.")
    parser.add_argument("--knowledge-dir", type=Path, default=Path("knowledge"))
    parser.add_argument(
        "--reembed-all", action="store_true",
        help="Re-embed every file, even unchanged ones (use after changing EMBEDDING_MODEL)",
    )
    args = parser.parse_args()
    # Shows how many embedding requests were made (never the texts or the key)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if not args.knowledge_dir.is_dir():
        print(f"Knowledge folder not found: {args.knowledge_dir}", file=sys.stderr)
        return 1

    with SessionLocal() as db:
        try:
            summary = ingest_knowledge(args.knowledge_dir, db, embed=embed_with_retries, reembed_all=args.reembed_all)
        except AIServiceError:
            print("Ingestion failed: the embedding request did not succeed. "
                  "Nothing was changed; run it again later.", file=sys.stderr)
            return 1

    print(
        f"Ingestion complete: {len(summary.added)} added, {len(summary.updated)} updated, "
        f"{len(summary.unchanged)} unchanged, {len(summary.removed)} removed "
        f"({summary.texts_embedded} chunks embedded)"
    )
    for source, count in sorted(summary.chunks_per_file.items()):
        print(f"  {source}: {count} chunks")
    for source in summary.removed:
        print(f"  {source}: removed")
    if summary.reembedded_uploads:
        print(f"Re-embedded {len(summary.reembedded_uploads)} uploaded document(s): "
              + ", ".join(summary.reembedded_uploads))
    if summary.content_stored:
        print(f"Stored the text of {len(summary.content_stored)} unchanged document(s); "
              "nothing was re-embedded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
