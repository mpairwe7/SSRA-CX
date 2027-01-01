"""Makes the 8-bit decoder of the second voice from the uncompressed one (ADR-056).

Usage: quantize_decoder.py <uncompressed decoder> <result>

Runs while the image is built, never in it. The Dockerfile checks the hash of both files.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import onnx
from onnxruntime.quantization.matmul_nbits_quantizer import MatMulNBitsQuantizer

# The first and the last layers are small, and compressing them caused nine tenths of the error.
UNCOMPRESSED_LAYERS = ("/prenet/", "/feat_out/", "/prob_out/")


def main(source: Path, result: Path) -> None:
    logging.disable(logging.INFO)  # one line per layer otherwise
    model = onnx.load(str(source))
    # The model is one `If`: one branch for the first step, the other one for all steps after it.
    branches = [attribute.g for attribute in model.graph.node[0].attribute]
    uncompressed = [
        node.name
        for branch in branches
        for node in branch.node
        if node.op_type == "MatMul" and node.name.startswith(UNCOMPRESSED_LAYERS)
    ]
    quantizer = MatMulNBitsQuantizer(
        model,
        bits=8,
        block_size=32,
        is_symmetric=False,
        # Without level 4 the CPU turns the weights back into floats, which takes at least five times as long.
        accuracy_level=4,
        nodes_to_exclude=uncompressed,
    )
    quantizer.process()
    result.write_bytes(quantizer.model.model.SerializeToString(deterministic=True))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
