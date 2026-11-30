"""Step 1 of semantic search: what an embedding actually is. No database involved.

Usage:
    python scripts/embed_demo.py
    python scripts/embed_demo.py "your own query here"
"""
import sys

import numpy as np
from sentence_transformers import SentenceTransformer

# The model: turns text into 384 numbers. Small (~90 MB) and fast enough on a laptop CPU.
# Pinned to one exact revision so articles and queries are always embedded by the SAME model:
# vectors from two different models are not comparable at all.
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"

# Short stand-ins for article openings. Note the words: only the "Animator" text
# shares the stem "anim" with the query, and nothing says "make their own light".
DOCUMENTS = {
    "Bioluminescence": "Bioluminescence is the production of light by living things such as fireflies, "
                       "some fungi and many deep-sea fish.",
    "Firefly":         "Fireflies are beetles that glow at night to attract a mate.",
    "Animator":        "An animator is an artist who makes animations for films, cartoons and games.",
    "Light pollution": "Light pollution is too much artificial light at night from street lamps and buildings.",
    "Volcano":         "A volcano is an opening in the Earth's crust where lava, ash and gases escape.",
    "Louis Armstrong": "Louis Armstrong was a jazz trumpeter and singer from New Orleans.",
}


def main():
    query = sys.argv[1] if len(sys.argv) > 1 else "animals that make their own light"

    print(f"Loading {MODEL_NAME} (first run downloads it)...")
    model = SentenceTransformer(MODEL_NAME, revision=MODEL_REVISION, device="cpu")

    # ---- 1. One text in, one vector out -------------------------------------------------
    one = model.encode("A volcano is a mountain that erupts.")
    print("\n== 1. One text -> one vector ==")
    print(f"shape: {one.shape}   (one row of {one.shape[0]} numbers)")
    print(f"first 8 numbers: {np.round(one[:8], 3)}")
    # Already 1.000: this model ends with a Normalize layer, so its vectors come out unit-length.
    # We still pass normalize_embeddings=True below, so the code stays correct with any model.
    print(f"length (norm): {np.linalg.norm(one):.3f}")

    # ---- 2. Many texts in, a matrix out ------------------------------------------------
    # normalize_embeddings=True scales every vector to length 1.
    # Then cosine similarity is just the dot product: one multiply-and-add per number.
    titles = list(DOCUMENTS)
    doc_vecs = model.encode(list(DOCUMENTS.values()), normalize_embeddings=True)
    print("\n== 2. Many texts -> matrix ==")
    print(f"shape: {doc_vecs.shape}   ({doc_vecs.shape[0]} texts x {doc_vecs.shape[1]} numbers)")
    print(f"lengths after normalizing: {np.round(np.linalg.norm(doc_vecs, axis=1), 3)}")

    # ---- 3. The query goes through the SAME model -------------------------------------
    q_vec = model.encode(query, normalize_embeddings=True)
    sims = doc_vecs @ q_vec            # cosine similarity with every document at once
    print(f'\n== 3. Query: "{query}" ==')
    print("cosine similarity (1 = same meaning, ~0 = unrelated), best first:")
    for i in np.argsort(-sims):
        print(f"  {sims[i]:6.3f}  {titles[i]}")

    # ---- 4. Similarity vs distance ------------------------------------------------------
    # pgvector's <=> operator returns cosine DISTANCE = 1 - similarity, so smaller = closer.
    # For unit-length vectors, Euclidean distance gives the SAME ranking: |a-b|^2 = 2 - 2*cos.
    best = int(np.argmax(sims))
    cos_dist = 1 - sims[best]
    euclid = np.linalg.norm(doc_vecs[best] - q_vec)
    print("\n== 4. Similarity vs distance (best match) ==")
    print(f"cosine similarity {sims[best]:.3f} | cosine distance {cos_dist:.3f} | "
          f"euclidean {euclid:.3f} (= sqrt(2 * {cos_dist:.3f}) = {np.sqrt(2 * cos_dist):.3f})")


if __name__ == "__main__":
    main()
