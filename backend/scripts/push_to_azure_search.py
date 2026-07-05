"""
Legal Corpus Ingestion → Azure AI Search
Run: python backend/scripts/push_to_azure_search.py
"""

import os
import sys
import time
import numpy as np
from pathlib import Path

# Add backend to python path
sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(dotenv_path=str(Path(__file__).parent.parent.parent / ".env"))

# Import corpus builder from ingest_corpus
from scripts.ingest_corpus import build_chunks, EMBEDDING_MODEL

# Azure Search SDK imports
from azure.core.credentials import AzureKeyCredential
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents import SearchClient
from azure.search.documents.indexes.models import (
    SearchIndex,
    SimpleField,
    SearchableField,
    SearchField,
    SearchFieldDataType,
    VectorSearch,
    HnswAlgorithmConfiguration,
    VectorSearchProfile,
)

AZURE_SEARCH_ENDPOINT = os.getenv("AZURE_SEARCH_ENDPOINT", "")
AZURE_SEARCH_KEY = os.getenv("AZURE_SEARCH_KEY", "")
AZURE_INDEX_NAME = os.getenv("AZURE_INDEX_NAME", "legal-chunks")


def create_search_index(dimensions: int):
    """Define index schema and create/update it on Azure AI Search."""
    if not AZURE_SEARCH_ENDPOINT or not AZURE_SEARCH_KEY:
        print("[AZURE] Missing AZURE_SEARCH_ENDPOINT or AZURE_SEARCH_KEY in .env. Skipping index creation.")
        sys.exit(1)

    print(f"[AZURE] Initializing SearchIndexClient for {AZURE_SEARCH_ENDPOINT}...")
    index_client = SearchIndexClient(AZURE_SEARCH_ENDPOINT, AzureKeyCredential(AZURE_SEARCH_KEY))

    # 1. Define Vector Search Configurations
    vector_search = VectorSearch(
        algorithms=[
            HnswAlgorithmConfiguration(
                name="legal-hnsw-algorithm"
            )
        ],
        profiles=[
            VectorSearchProfile(
                name="legal-vector-profile",
                algorithm_configuration_name="legal-hnsw-algorithm"
            )
        ]
    )

    # 2. Define Schema Fields
    fields = [
        SimpleField(name="id", type=SearchFieldDataType.String, key=True),
        SearchableField(name="section_ref", type=SearchFieldDataType.String, filterable=True, facetable=True),
        SearchableField(name="title", type=SearchFieldDataType.String),
        SearchableField(name="content", type=SearchFieldDataType.String),
        SearchableField(name="parent_content", type=SearchFieldDataType.String),
        SearchableField(name="act", type=SearchFieldDataType.String, filterable=True, facetable=True),
        SearchField(
            name="embedding",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=dimensions,
            vector_search_profile_name="legal-vector-profile"
        )
    ]

    index = SearchIndex(
        name=AZURE_INDEX_NAME,
        fields=fields,
        vector_search=vector_search
    )

    print(f"[AZURE] Creating/Updating search index '{AZURE_INDEX_NAME}'...")
    try:
        index_client.create_or_update_index(index)
        print(f"[AZURE] Search index '{AZURE_INDEX_NAME}' ready.")
    except Exception as e:
        print(f"[AZURE] Error creating index: {e}")
        sys.exit(1)


def embed_chunks(chunks):
    """Embed the chunks using the localized SentenceTransformer model."""
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(EMBEDDING_MODEL)
    texts = [f"{c['title']}\n{c['text']}" for c in chunks]
    print(f"[EMBED] Encoding {len(texts)} chunks with {EMBEDDING_MODEL}...")
    t = time.time()
    embs = model.encode(texts, show_progress_bar=True, batch_size=8)
    print(f"[EMBED] Done {time.time()-t:.1f}s | shape={embs.shape}")
    return embs, embs.shape[1]


def upload_documents(chunks, embeddings):
    """Upload embedded chunks to the Azure AI Search index."""
    print(f"[AZURE] Initializing SearchClient for index '{AZURE_INDEX_NAME}'...")
    search_client = SearchClient(
        endpoint=AZURE_SEARCH_ENDPOINT,
        index_name=AZURE_INDEX_NAME,
        credential=AzureKeyCredential(AZURE_SEARCH_KEY)
    )

    documents = []
    for chunk, emb in zip(chunks, embeddings):
        # Format the document dictionary according to Azure AI Search schema
        # Note: Replace invalid characters in key if needed. Azure keys only support letters, digits, dashes, underscores.
        doc_id = chunk["id"].replace("§", "").replace(" ", "_").replace(".", "_")
        documents.append({
            "id": doc_id,
            "section_ref": chunk["section_ref"],
            "title": chunk["title"],
            "content": chunk["text"],
            "parent_content": chunk["parent_content"],
            "act": chunk["act"],
            "embedding": emb.tolist()
        })

    print(f"[AZURE] Uploading {len(documents)} documents to search index...")
    try:
        results = search_client.upload_documents(documents=documents)
        success_count = sum(1 for r in results if r.succeeded)
        print(f"[AZURE] Successfully uploaded {success_count}/{len(documents)} documents.")
    except Exception as e:
        print(f"[AZURE] Error uploading documents: {e}")


def main():
    print("=" * 60)
    print("LegalSarthi -- Azure AI Search Indexing Script")
    print("=" * 60)

    chunks = build_chunks()
    print(f"[CORPUS] Built {len(chunks)} legal chunks.")

    embeddings, dims = embed_chunks(chunks)

    # 1. Create the index schema
    create_search_index(dims)

    # 2. Upload the documents
    upload_documents(chunks, embeddings)

    print("\n✅ Azure AI Search migration script finished.")


if __name__ == "__main__":
    main()
