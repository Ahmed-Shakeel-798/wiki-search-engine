"""What model.encode() does inside, done step by step with transformers + PyTorch.

Usage:
    python scripts/embed_by_hand.py
    python scripts/embed_by_hand.py "your own text"
"""
import sys

import numpy as np
import torch
from sentence_transformers import SentenceTransformer
from transformers import AutoModel, AutoTokenizer

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"


def main():
    text = sys.argv[1] if len(sys.argv) > 1 else "Fireflies glow at night."

    # The tokenizer and the network come from the SAME model files.
    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME, revision=MODEL_REVISION)
    network = AutoModel.from_pretrained(MODEL_NAME, revision=MODEL_REVISION)
    network.eval()  # inference mode (turns off training-only behaviour)

    # ---- Step 1: text -> tokens -> token IDs ---------------------------------------
    batch = tokenizer(text, return_tensors="pt", truncation=True, max_length=256)
    ids = batch["input_ids"][0]
    print("== Step 1: tokenize ==")
    print("tokens:", tokenizer.convert_ids_to_tokens(ids))
    print("ids:   ", ids.tolist())
    # [CLS] and [SEP] are special start/end markers. '##' means "continues the previous piece".

    # ---- Step 2: run the network -> one vector PER TOKEN ----------------------------
    with torch.no_grad():  # we're not training, so don't track gradients
        out = network(**batch)
    per_token = out.last_hidden_state[0]  # shape: (number of tokens, 384)
    print("\n== Step 2: network output ==")
    print("shape:", tuple(per_token.shape), "(one 384-number vector for each token)")

    # ---- Step 3: pooling -> ONE vector for the whole text ---------------------------
    # This model uses mean pooling: average the token vectors.
    # (The attention mask marks real tokens vs padding; with one text there's no padding.)
    mask = batch["attention_mask"][0].unsqueeze(-1).float()
    pooled = (per_token * mask).sum(dim=0) / mask.sum()
    print("\n== Step 3: mean pooling ==")
    print("shape:", tuple(pooled.shape))

    # ---- Step 4: normalize to length 1 ----------------------------------------------
    by_hand = torch.nn.functional.normalize(pooled, dim=0).numpy()
    print("\n== Step 4: normalize ==")
    print(f"length: {np.linalg.norm(by_hand):.3f}")

    # ---- Check: same as model.encode()? ---------------------------------------------
    official = SentenceTransformer(MODEL_NAME, revision=MODEL_REVISION, device="cpu").encode(text)
    print("\n== Check against model.encode() ==")
    print("first 5 by hand:  ", np.round(by_hand[:5], 4))
    print("first 5 official: ", np.round(official[:5], 4))
    print(f"cosine similarity between them: {float(by_hand @ official):.6f}  (1.0 = identical)")


if __name__ == "__main__":
    main()
