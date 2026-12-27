"""Find the knowledge base chunks most relevant to a customer's message."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import exists, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Chunk, Document
from app.models.document import SOURCE_FOLDER
from app.services.ai import AIServiceError, embed_texts

logger = logging.getLogger(__name__)


@dataclass
class RetrievedChunk:
    source: str
    content: str
    # Cosine similarity to the search text; None for always included chunks
    similarity: float | None
    # The document's title and where it came from ("folder" or "upload"),
    # shown to the AI around the chunk
    title: str = ""
    source_type: str = SOURCE_FOLDER
    chunk_id: int | None = None
    # The document the chunk belongs to, for recording a reply's sources
    document_id: int | None = None

    @property
    def label(self) -> str:
        """The chunk's first line, e.g. "Returns and Exchanges > Sale items"."""
        return self.content.split("\n", 1)[0]


def build_search_text(user_messages: list[str]) -> str:
    """The latest customer message, plus the one before it if there is one.

    Including the previous message keeps follow ups like "And to Abuja?"
    on topic. user_messages is oldest first.
    """
    return "\n".join(user_messages[-2:])


def search_by_vector(db: Session, vector: Sequence[float], limit: int | None) -> list[RetrievedChunk]:
    """Chunks ordered from most to least similar to vector (no threshold)."""
    distance = Chunk.embedding.cosine_distance(vector)
    query = (
        select(
            Document.source, Chunk.content, (1 - distance).label("similarity"),
            Document.title, Document.source_type, Chunk.id, Document.id,
        )
        .join(Document)
        # Chunks embedded by another model can't be compared with this query
        .where(Chunk.embedding_model == settings.embedding_model)
        .order_by(distance)
    )
    if limit is not None:
        query = query.limit(limit)
    return [
        RetrievedChunk(source, content, float(sim), title, source_type, chunk_id, document_id)
        for source, content, sim, title, source_type, chunk_id, document_id in db.execute(query)
    ]


def relevant_chunks(db: Session, vector: Sequence[float]) -> list[RetrievedChunk]:
    """At most RAG_TOP_K chunks, each at least RAG_MIN_SIMILARITY."""
    closest = search_by_vector(db, vector, settings.rag_top_k)
    chunks = [c for c in closest if c.similarity >= settings.rag_min_similarity]
    # Labels and scores only, never the customer's text
    if chunks:
        logger.info(
            "Retrieved %d chunk(s): %s",
            len(chunks), "; ".join(f"{c.label} ({c.similarity:.3f})" for c in chunks),
        )
    else:
        best = f"{closest[0].similarity:.3f}" if closest else "none"
        logger.info("No chunks above RAG_MIN_SIMILARITY=%.2f (best %s)", settings.rag_min_similarity, best)
    return chunks


def retrieve(db: Session, search_text: str, embed=embed_texts) -> list[RetrievedChunk]:
    """Embed search_text as a query and return the relevant chunks.

    Raises AIServiceError if embedding fails.
    """
    [vector] = embed([search_text], "query")
    return relevant_chunks(db, vector)


def always_included_chunks(db: Session, exclude: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """Every chunk of the documents named in RAG_ALWAYS_INCLUDE, minus any in exclude.

    Lets every reply include e.g. the store's contact details, whatever the
    question was.
    """
    sources = [f"{name}.md" for name in settings.rag_always_include_list]
    if not sources:
        return []
    already = {c.chunk_id for c in exclude}
    rows = db.execute(
        select(Document.source, Chunk.content, Document.title, Chunk.id, Document.id)
        .join(Document)
        .where(
            Document.source.in_(sources),
            # Folder documents only: an upload named contact.md is never always included
            Document.source_type == SOURCE_FOLDER,
            Chunk.embedding_model == settings.embedding_model,
        )
        .order_by(Document.source, Chunk.chunk_index)
    ).all()
    chunks = [
        RetrievedChunk(source, content, None, title, SOURCE_FOLDER, chunk_id, document_id)
        for source, content, title, chunk_id, document_id in rows
        if chunk_id not in already
    ]
    if chunks:
        logger.info("Always included %d chunk(s): %s", len(chunks), "; ".join(c.label for c in chunks))
    return chunks


@dataclass
class StoreInformation:
    """What goes in the prompt's store information section."""
    chunks: list[RetrievedChunk]
    # The search itself failed, so chunks are at most the always included
    # ones. Not the same as a search that worked and found nothing relevant.
    search_failed: bool = False


def _only_other_models(db: Session) -> bool:
    """Whether there are chunks, but none made by EMBEDDING_MODEL: ingestion
    hasn't managed to re-embed them, so no search can find anything."""
    current = exists().where(Chunk.embedding_model == settings.embedding_model)
    any_chunk, any_current = db.execute(select(exists().where(Chunk.id.is_not(None)), current)).one()
    return any_chunk and not any_current


def find_store_information(db: Session, search_text: str, embed=embed_texts) -> StoreInformation:
    """The relevant chunks first, then the always included ones.

    If the search fails, logs an error and returns only the always included
    chunks, so the customer still gets a reply (and the support contact
    details), marked as failed so the reply is recorded that way.
    """
    chunks: list[RetrievedChunk] = []
    failed = False
    try:
        chunks = retrieve(db, search_text, embed)
        if not chunks and _only_other_models(db):
            failed = True
            logger.error(
                "Knowledge base search failed: no chunks were made by model=%s. Ingestion needs to re-embed them.",
                settings.embedding_model,
            )
    except AIServiceError:
        failed = True
        logger.error("Knowledge base search failed: embedding failed, model=%s", settings.embedding_model)
    except SQLAlchemyError as exc:
        db.rollback()
        failed = True
        logger.error("Knowledge base search failed: database error (%s)", type(exc).__name__)
    try:
        chunks = chunks + always_included_chunks(db, exclude=chunks)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Always included documents skipped: database error (%s)", type(exc).__name__)
    return StoreInformation(chunks, failed)
