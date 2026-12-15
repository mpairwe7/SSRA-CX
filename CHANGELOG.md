# Changelog

## 2026-12-15

- Set the supplied Sunflower Q4_K_M GGUF as the primary local/reference TTT artifact, pinned to an immutable Hugging Face commit and SHA-256.
- Replaced the CPU Transformers/Torch/bitsandbytes model server with a multi-stage llama.cpp b12464 runtime. The TTT images no longer carry CUDA, cuDNN, NCCL, Triton, Transformers, bitsandbytes, torchvision, or Pillow model dependencies.
- Added an explicit Space image target that can embed the model for local/reference use. The default Space image excludes it and leaves inference disabled; production Compose does not start this model until OQ-018/OQ-020 and evaluation gates are resolved.
- Recorded that the GGUF's source lineage, license, redistribution rights, and model-specific evaluation are unverified. The prior bnb checkpoint's license resolution does not cover this file.
