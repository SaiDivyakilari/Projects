from functools import lru_cache

from pinecone import Pinecone, ServerlessSpec

from app.config import get_settings
from app.observability import trace

# All vectors in this app live in one namespace. Saving and searching must use the same one.
NAMESPACE = "northwind"

# Roles as numbers, lowest to highest access. Pinecone filters can compare numbers,
# so "can this user see this chunk?" becomes: chunk's min_role_rank <= user's rank.
ROLE_RANK = {"teller": 1, "ops_officer": 2, "compliance": 3}


@lru_cache  # connect once, then reuse the same index object everywhere
def get_index():
    s = get_settings()
    if not s.pinecone_api_key:
        raise RuntimeError("PINECONE_API_KEY is not set in .env")
    pc = Pinecone(api_key=s.pinecone_api_key)
    if not s.pinecone_index:
        raise RuntimeError("PINECONE_INDEX is not set in .env")

    # First run: the index does not exist yet, so create it
    if not pc.has_index(s.pinecone_index):
        pc.create_index(
            name=s.pinecone_index,
            dimension=s.EMBED_DIMENSION,   # must match Titan (1024)
            metric="cosine",
            spec=ServerlessSpec(cloud=s.pinecone_cloud, region=s.pinecone_region),
            timeout=s.pinecone_ready_timeout,  # wait until the index is ready (max 180 s)
        )

    return pc.Index(s.pinecone_index)


# Not traced on purpose: the input is every vector (hundreds x 1024 numbers),
# which would make huge, slow traces.
def upsert_vectors(vectors):
    """Add or update vectors in Pinecone.

    Each vector is a dict:
        {"id": "NB-POL-001#0007",
         "values": [...1024 floats...],
         "metadata": {"doc_id": "NB-POL-001", "section": "3.2", "page": 2,
                      "text": "...", "min_role_rank": 1, "superseded": False}}
    """
    # batch_size splits the upload into requests of 100, so we stay under Pinecone's size limit
    get_index().upsert(vectors=vectors, namespace=NAMESPACE, batch_size=100)
    return len(vectors)


@trace("pinecone.query_vectors", "retriever")
def query_vectors(vector, user_role, top_k=5):
    """Find the chunks most similar to `vector` that this user_role is allowed to see.

    Returns a plain list, best match first:
        [{"id", "score", "text", "doc_id", "section", "page"}, ...]
    """
    # Fail closed: an unknown role must never fall back to searching without a filter
    if user_role not in ROLE_RANK:
        raise ValueError(f"Unknown role {user_role!r}; expected one of {list(ROLE_RANK)}")

    result = get_index().query(
        vector=vector,
        top_k=top_k,
        namespace=NAMESPACE,
        # The security rule: applied INSIDE Pinecone, so restricted chunks are never returned
        filter={
            "min_role_rank": {"$lte": ROLE_RANK[user_role]},  # only chunks at or below this role
            "superseded": {"$ne": True},                       # skip sections replaced by a newer document
        },
        include_values=False,   # we don't need the vectors back
        include_metadata=True,  # we need the text, doc_id, section, page
    )

    min_score = get_settings().min_relevance  # drop weak matches (0.25)
    matches = []
    for m in result.matches:
        if m.score < min_score:
            continue
        md = m.metadata or {}
        matches.append({
            "id": m.id,
            "score": round(m.score, 4),
            "text": md.get("text", ""),
            "doc_id": md.get("doc_id"),
            "section": md.get("section"),
            "page": md.get("page"),
        })
    return matches


@trace("pinecone.delete_vectors")
def delete_vectors(ids):
    """Delete vectors from Pinecone by their IDs."""
    if ids:
        get_index().delete(ids=ids, namespace=NAMESPACE)


def delete_document(doc_id):
    """Delete every chunk of one document, e.g. before re-ingesting it.

    Chunk IDs start with the doc ID ("NB-POL-001#0007"), so we find them by prefix.
    (Serverless indexes can't reliably delete by metadata.)
    """
    deleted = 0
    for id_batch in get_index().list(prefix=f"{doc_id}#", namespace=NAMESPACE):
        delete_vectors(list(id_batch))
        deleted += len(id_batch)
    return deleted
